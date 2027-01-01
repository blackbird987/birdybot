"""What was said in a thread before the event log was there.

Out of the bot's own copy (``docs/design/older-copy.md``). What that does not have
is read from Discord when somebody asks for it. Neither is in the event log: that
one only grows at its end, so an old message put in there would come after
everything that is newer than it.

Only what is older than the thread's first event is given, so the app never
shows a message twice.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable
from functools import partial

from bot.app_server.events import Begin
from bot.app_server.inbox import Inbox, NotSent, OldMessage, OldPage, OldPlace
from bot.app_server.model import DISCORD_EPOCH_MS
from bot.app_server.source import Source
from bot.store import older_store

log = logging.getLogger(__name__)

READ_AT_ONCE = 2
READ_SECS = 20.0
MAX_ID = 2**63 - 1


def _id(message: int | None) -> str | None:
    return None if message is None else str(message)


def _answer(found: OldPage, begin: Begin) -> dict:
    return {"messages": [public_message(m) for m in found.messages if m.id not in begin.message_ids],
            "cursor": _id(found.cursor)}


class Unreachable(Exception):
    """Discord could not be asked. Later it may work."""


def id_at(ts: float) -> int:
    """The lowest id a message from this moment can have."""
    return max(0, int(ts * 1000) - DISCORD_EPOCH_MS) << 22


def log_begins(begin: Begin) -> int:
    """Every id below this one is from before the log."""
    return MAX_ID if begin.ts is None else id_at(begin.ts)


def public_message(message: OldMessage) -> dict:
    """``OlderMessage`` in app/contract/api.ts."""
    return {
        "id": message.id, "at": message.at, "from": message.who, "text": message.text,
        "pictures": [
            {"at": p.at} | ({"width": p.width, "height": p.height} if p.width and p.height else {})
            for p in message.pictures
        ],
    }


class NotThere(Exception):
    """Nothing stands at that place, or not any more."""


class Older:
    """Used on the event loop only."""

    def __init__(self, source: Source, inbox: Inbox) -> None:
        self._source = source
        self._inbox = inbox
        self._few = asyncio.Semaphore(READ_AT_ONCE)

    async def _begin(self, thread_id: str) -> Begin:
        return await self._source.run(self._source.events.begin, thread_id)

    def here(self, thread_id: str) -> bool:
        """Whether the first page comes out of the copy. In a worker."""
        begin = self._source.events.begin(thread_id)
        return older_store.covers(int(thread_id), None if begin.ts is None else log_begins(begin), begin.since)

    async def page(self, thread_id: str, before: int | None) -> dict:
        """``OlderResponse``: the messages right before this one, or before the log."""
        begin = await self._begin(thread_id)
        limit = log_begins(begin)
        until = min(before or MAX_ID, limit)
        found = await self._from_copy(thread_id, until, None if begin.ts is None else until, begin.since)
        if found is None:
            found = await self._from_discord(thread_id, partial(self._inbox.older, thread_id, until))
        return _answer(found, begin)

    async def around(self, thread_id: str, message: int) -> dict:
        """The messages around this one, with both ways to go on."""
        begin = await self._begin(thread_id)
        limit = None if begin.ts is None else log_begins(begin)
        if message >= log_begins(begin):
            raise NotThere
        place = OldPlace(message)
        found = await self._from_copy_at(thread_id, place, limit, begin.since)
        if found is None:
            found = await self._from_discord(thread_id, partial(self._inbox.older_at, thread_id, place, limit))
        answer = _answer(found, begin)
        if not any(m["id"] == str(message) for m in answer["messages"]):
            raise NotThere
        return answer | {"around": str(message), "after": _id(found.after)}

    async def after(self, thread_id: str, message: int) -> dict:
        """The messages right after this one, up to where the log begins."""
        begin = await self._begin(thread_id)
        limit = None if begin.ts is None else log_begins(begin)
        place = OldPlace(message, after=True)
        copy = found = await self._from_copy_at(thread_id, place, limit, begin.since)
        hole = False
        if found is None or found.unsure:
            try:
                found = await self._from_discord(thread_id, partial(self._inbox.older_at, thread_id, place, limit))
            except Unreachable:
                # What the copy has, and that something can be missing after it.
                found, hole = copy or OldPage(), True
        return _answer(found, begin) | {"after": _id(found.after)} | ({"hole": True} if hole else {})

    async def _from_copy_at(self, thread_id: str, place: OldPlace, limit: int | None, since: float | None) -> OldPage | None:
        try:
            return await asyncio.wait_for(self._inbox.older_copy_at(thread_id, place, limit, since), READ_SECS)
        except Exception as exc:
            log.warning("App: the copy of an old conversation could not be read (%s)", type(exc).__name__)
            return None

    async def _from_copy(self, thread_id: str, until: int, limit: int | None, since: float | None) -> OldPage | None:
        """Not one of the few at a time: this one is fast, and Discord can be slow."""
        try:
            return await asyncio.wait_for(self._inbox.older_copy(thread_id, until, limit, since), READ_SECS)
        except Exception as exc:
            log.warning("App: the copy of an old conversation could not be read (%s)", type(exc).__name__)
            return None

    async def _from_discord(self, thread_id: str, ask: Callable[[], Awaitable[OldPage]]) -> OldPage:
        async with self._few:
            try:
                return await asyncio.wait_for(ask(), READ_SECS)
            except NotSent:     # it knows why, in words for the owner
                raise
            except Exception as exc:
                log.warning("App: an old conversation could not be read (%s)", type(exc).__name__)
                raise Unreachable from None

    async def has(self, thread_id: str, message_id: int) -> bool:
        """Whether a message with this id is one of before the log, and not taken out."""
        begin = await self._begin(thread_id)
        return (message_id < log_begins(begin) and str(message_id) not in begin.message_ids
                and message_id not in await self._source.run(older_store.purged, int(thread_id)))
