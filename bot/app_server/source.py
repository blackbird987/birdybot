"""Hands out one shared ``World``, and runs the work for it off the event loop.

Making a world takes git and disk reads, and a phone asks every few seconds, so
one is used for a few seconds by everybody and only one is made at a time. The
bot's state is copied on the loop (``capture.take``), everything after that
happens in two threads of the server's own. They are not the loop's shared pool:
a slow disk here must not hold up the bot.
"""

from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import Awaitable, Callable, Iterable
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, TypeVar

from bot.app_server.branches import Git
from bot.app_server.capture import Capture
from bot.app_server.events import EventReader, LogIndex, LogUnavailable
from bot.app_server.history import History, HistoryReader
from bot.app_server.live_page import LivePages
from bot.app_server.model import INBOX_FOR, World, public_usage
from bot.app_server.resting import sort_out
from bot.engine import waiting
from bot.store.file_store import FileStore
from bot.store.picture_store import PictureStore

log = logging.getLogger(__name__)
T = TypeVar("T")

WORLD_SECS = 4.0
USAGE_WAIT_SECS = 0.5


class Source:
    def __init__(
        self, *, capture: Callable[[], Capture], store: Any, history_file: Path, events_file: Path,
        pictures: PictureStore, files: FileStore,
        usage: Callable[[], Awaitable[Iterable[Any]]], world_secs: float = WORLD_SECS,
    ) -> None:
        self._capture = capture
        self._store = store
        self._history_reader = HistoryReader(history_file)
        self._history = History()
        self._read_usage = usage
        self._world_secs = world_secs
        self._pool = ThreadPoolExecutor(2, thread_name_prefix="app-server")
        self._git = Git()
        self._world: World | None = None
        self._made_at = 0.0
        self._making: asyncio.Task[World] | None = None
        self._has_usage = self._gets_usage = False      # the world, and the one being made
        self._usage: list[Any] = []
        self._usage_task: asyncio.Task | None = None
        self.events = EventReader(events_file)
        self.pictures = pictures
        self.files = files
        self.live_pages = LivePages()

    def run(self, fn: Callable[..., T], *args: Any) -> asyncio.Future[T]:
        return asyncio.get_running_loop().run_in_executor(self._pool, fn, *args)

    async def ask(self, question: Callable[[World], T], *, usage: bool = True) -> T:
        """Run ``question`` in a worker, on a world of a few seconds old at most.
        ``usage``: with figures of now. The pings ask day and night without a page
        that is open, and must not fetch those from outside all the time."""
        world = await self._current(usage)
        return await self.run(question, world)

    def drop(self) -> None:
        """Something just changed: the next question gets a new world, and not
        one that was already being made. Whoever waits for that one gets it."""
        self._world = self._making = None

    def stop(self) -> None:
        self._git.stop()
        for task in (self._making, self._usage_task):
            if task is not None:
                task.cancel()
        self._pool.shutdown(wait=False, cancel_futures=True)

    async def _current(self, usage: bool) -> World:
        if (self._world is not None and time.monotonic() - self._made_at < self._world_secs
                and (self._has_usage or not usage)):
            return self._world
        if self._making is None or self._making.done() or (usage and not self._gets_usage):
            self._making, self._gets_usage = asyncio.create_task(self._make(usage)), usage
        # Shielded: one phone that goes away must not end it for the other.
        return await asyncio.shield(self._making)

    async def _make(self, usage: bool) -> World:
        if usage:
            await self._refresh_usage()
        cap = self._capture()
        world = await self.run(self._build, cap, self._usage)
        if self._making is asyncio.current_task():
            self._world, self._made_at, self._has_usage = world, time.monotonic(), usage
        return world

    async def _refresh_usage(self) -> None:
        """The bot caches these figures. When it has to fetch them, the pages do
        not wait for that and show the last ones."""
        if self._usage_task is None or self._usage_task.done():
            self._usage_task = asyncio.create_task(self._fetch_usage())
        await asyncio.wait({self._usage_task}, timeout=USAGE_WAIT_SECS)

    async def _fetch_usage(self) -> None:
        try:
            self._usage = list(await self._read_usage())
        except Exception as exc:
            log.warning("App: no usage figures (%s)", type(exc).__name__)

    def _build(self, cap: Capture, usage: list[Any]) -> World:
        try:
            self._history = self._history_reader.read()
        except OSError as exc:
            log.warning("App: the history could not be read (%s)", type(exc).__name__)
        said = LogIndex()
        if cap.log_on:
            try:
                said = self.events.index()
            except LogUnavailable as exc:
                log.warning("App: the event log could not be read (%s)", exc)
        snoozed: list[waiting.WaitingItem] = []
        every: list[waiting.WaitingItem] = []
        rests = sort_out(cap)
        items = waiting.collect(self._store, cap.threads, now=cap.now, git=self._git, snoozed=snoozed,
                                every=every, also=rests.asks, inbox_for=INBOX_FOR)
        return World(cap, history=self._history, log=said, items=items, snoozed=snoozed, every=every, rests=rests,
                     git=self._git, bodies=self._read_bodies,
                     usage=public_usage(usage, datetime.fromtimestamp(cap.now, timezone.utc)))

    def _read_bodies(self, ids: list[int]) -> dict[int, str]:
        try:
            return self.events.bodies(ids)
        except LogUnavailable:
            return {}
