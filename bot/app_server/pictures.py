"""Finds the bytes of a picture or a file in a conversation.

The bot's own copy when there is one. A picture from before it kept copies is
still in Discord: that one is asked for once, by the id of the message the log
knows, and kept from then on. A file the bot sent (a log, a diff) goes the same way.

A picture from before the log itself is in no event. It is fetched the same way
and not kept: see ``bot/app_server/older.py``.
"""

from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import Awaitable, Callable, Coroutine
from typing import Any, Generic, TypeVar

from bot.app_server.events import FileRef
from bot.app_server.inbox import Inbox
from bot.app_server.source import Source
from bot.pictures import Kind, kind_of
from bot.store import file_store
from bot.store.event_copies import fetched_id

log = logging.getLogger(__name__)
K = TypeVar("K", bound=str)

# A page full of old pictures asks for all of them at once.
FETCH_AT_ONCE = 3
FETCH_SECS = 30.0
# Asking again changes nothing about a message that was deleted.
GONE_SECS = 3600.0
MAX_GONE = 2000

# Where a picture is: an event of the log, or an old message, and its place there.
_Place = tuple[str, int, int]


class Gone(Exception):
    """There is no copy, and Discord does not have it either."""


class NotNow(Exception):
    """Discord could not be asked. Later it may be there."""


class _Kept(Generic[K]):
    """Used on the event loop only. ``find`` knows where one is, ``store`` has the
    bot's own copies, and ``look`` says of bytes from Discord what may be shown of
    them, or None when that is not what was asked for."""

    def __init__(self, source: Source, inbox: Inbox, find: Callable[[str, int, int], FileRef | None],
                 store: Any, look: Callable[[bytes], tuple[bytes, K] | None]) -> None:
        self._source = source
        self._inbox = inbox
        self._find, self._store, self._look = find, store, look
        self._busy: dict[_Place, asyncio.Task[tuple[bytes, K]]] = {}
        self._few = asyncio.Semaphore(FETCH_AT_ONCE)
        self._gone: dict[_Place, float] = {}

    async def get(self, thread_id: str, event_id: int, at: int) -> tuple[bytes, K] | None:
        """None when this thread has no such one."""
        ref = await self._source.run(self._find, thread_id, event_id, at)
        if ref is None:
            return None
        if found := await self._source.run(self._read, ref):
            return found
        return await self._once(("event", event_id, at), lambda: self._of_event(thread_id, ref))

    async def _once(self, place: _Place, fetch: Callable[[], Coroutine[Any, Any, tuple[bytes, K]]]) -> tuple[bytes, K]:
        """Fetched one time, however many ask for it meanwhile."""
        if self._gone.get(place, 0.0) > time.monotonic():
            raise Gone
        task = self._busy.get(place)
        if task is None:
            task = self._busy[place] = asyncio.create_task(fetch())
            # Looks at how it ended, also when nobody is waiting any more.
            task.add_done_callback(lambda done: (self._busy.pop(place, None), done.cancelled() or done.exception()))
        # Shielded: whoever else is waiting for it still gets it when this one leaves.
        return await asyncio.shield(task)

    def _read(self, ref: FileRef) -> tuple[bytes, K] | None:
        return next(filter(None, map(self._store.read, ref.ids)), None)

    async def _of_event(self, thread_id: str, ref: FileRef) -> tuple[bytes, K]:
        async with self._few:
            # Somebody else may have fetched it and gone between this one's look for a
            # copy and now. From here on it is the only one that asks for this place.
            if found := await self._source.run(self._read, ref):
                return found
            found = await self._from_discord(
                ("event", ref.event_id, ref.at), self._inbox.attachment(thread_id, ref))
            try:
                await self._source.run(self._keep, ref, found[0])
            except (OSError, RuntimeError) as exc:
                log.warning("App: an old file was not kept (%s)", type(exc).__name__)
            return found

    async def _from_discord(self, place: _Place, asked: Awaitable[bytes | None]) -> tuple[bytes, K]:
        try:
            data = await asyncio.wait_for(asked, FETCH_SECS)
        except Exception as exc:
            # Never what was asked for, only what went wrong.
            log.warning("App: an old file could not be fetched (%s)", type(exc).__name__)
            raise NotNow from None
        found = None if data is None else await self._source.run(self._look, data)
        if found is None:
            if len(self._gone) >= MAX_GONE:
                self._gone.clear()
            self._gone[place] = time.monotonic() + GONE_SECS
            raise Gone
        return found

    def _keep(self, ref: FileRef, data: bytes) -> None:
        # As old as its message, so it is tidied up when the others of then are.
        self._store.keep(data, id_=fetched_id(ref.event_id, ref.at), ts=ref.ts)

    def stop(self) -> None:
        for task in self._busy.values():
            task.cancel()


class Pictures(_Kept[Kind]):
    def __init__(self, source: Source, inbox: Inbox) -> None:
        super().__init__(source, inbox, source.events.picture, source.pictures, _as_picture)

    async def older(self, thread_id: str, message_id: int, at: int) -> tuple[bytes, Kind]:
        """One of a message from before the log. The caller made sure it is that."""
        place = ("message", message_id, at)

        async def fetch() -> tuple[bytes, Kind]:
            async with self._few:
                return await self._from_discord(place, self._inbox.older_picture(thread_id, str(message_id), at))

        return await self._once(place, fetch)


class SentFiles(_Kept[file_store.Kind]):
    """The files the bot sent that are no picture."""

    def __init__(self, source: Source, inbox: Inbox) -> None:
        super().__init__(source, inbox, source.events.file, source.files, _as_file)


def _as_picture(data: bytes) -> tuple[bytes, Kind] | None:
    kind = kind_of(data)
    return (data, kind) if kind else None


def _as_file(data: bytes) -> tuple[bytes, file_store.Kind]:
    kind = file_store.kind_of_file(data)
    return file_store.to_show(data, kind), kind
