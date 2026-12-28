"""Finds the bytes of a picture in a conversation.

The bot's own copy when there is one. A picture from before it kept copies is
still in Discord: that one is asked for once, by the id of the message the log
knows, and kept from then on.
"""

from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import Awaitable, Callable

from bot.app_server.events import PictureRef
from bot.app_server.source import Source
from bot.pictures import Kind, kind_of
from bot.store.picture_store import fetched_id

log = logging.getLogger(__name__)

# A page full of old pictures asks for all of them at once.
FETCH_AT_ONCE = 3
FETCH_SECS = 30.0
# Asking again changes nothing about a message that was deleted.
GONE_SECS = 3600.0
MAX_GONE = 2000


class Gone(Exception):
    """There is no copy, and Discord does not have it either."""


class NotNow(Exception):
    """Discord could not be asked. Later it may be there."""


class Pictures:
    """Used on the event loop only."""

    def __init__(self, source: Source, fetch: Callable[[str, PictureRef], Awaitable[bytes | None]]) -> None:
        self._source = source
        self._fetch = fetch
        self._busy: dict[tuple[int, int], asyncio.Task[tuple[bytes, Kind]]] = {}
        self._few = asyncio.Semaphore(FETCH_AT_ONCE)
        self._gone: dict[tuple[int, int], float] = {}

    async def get(self, thread_id: str, event_id: int, at: int) -> tuple[bytes, Kind] | None:
        """None when this thread has no such picture."""
        ref = await self._source.run(self._source.events.picture, thread_id, event_id, at)
        if ref is None:
            return None
        if found := await self._source.run(self._read, ref):
            return found
        place = (event_id, at)
        if self._gone.get(place, 0.0) > time.monotonic():
            raise Gone
        task = self._busy.get(place)
        if task is None:
            task = self._busy[place] = asyncio.create_task(self._from_discord(thread_id, ref))
            # Looks at how it ended, also when nobody is waiting any more.
            task.add_done_callback(lambda done: (self._busy.pop(place, None), done.cancelled() or done.exception()))
        # Shielded: whoever else is waiting for it still gets it when this one leaves.
        return await asyncio.shield(task)

    def _read(self, ref: PictureRef) -> tuple[bytes, Kind] | None:
        return next(filter(None, map(self._source.pictures.read, ref.ids)), None)

    async def _from_discord(self, thread_id: str, ref: PictureRef) -> tuple[bytes, Kind]:
        async with self._few:
            # Somebody else may have fetched it and gone between this one's look for a
            # copy and now. From here on it is the only one that asks for this place.
            if found := await self._source.run(self._read, ref):
                return found
            try:
                data = await asyncio.wait_for(self._fetch(thread_id, ref), FETCH_SECS)
            except Exception as exc:
                # Never what was asked for, only what went wrong.
                log.warning("App: an old picture could not be fetched (%s)", type(exc).__name__)
                raise NotNow from None
            kind = kind_of(data) if data else None
            if data is None or kind is None:
                if len(self._gone) >= MAX_GONE:
                    self._gone.clear()
                self._gone[ref.event_id, ref.at] = time.monotonic() + GONE_SECS
                raise Gone
            try:
                await self._source.run(self._keep, ref, data)
            except (OSError, RuntimeError) as exc:
                log.warning("App: an old picture was not kept (%s)", type(exc).__name__)
            return data, kind

    def _keep(self, ref: PictureRef, data: bytes) -> None:
        # As old as its message, so it is made small when the others of then are.
        self._source.pictures.keep(data, id_=fetched_id(ref.event_id, ref.at), ts=ref.ts)

    def stop(self) -> None:
        for task in self._busy.values():
            task.cancel()
