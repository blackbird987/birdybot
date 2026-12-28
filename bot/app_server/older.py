"""What was said in a thread before the event log was there.

Read from Discord when somebody asks for it, and kept nowhere. The log only
grows at its end, so an old message put in there would come after everything
that is newer than it (finding
``2026-12-28-older-conversations-are-read-from-discord-and``).

Only what is older than the thread's first event is given, so the app never
shows a message twice.
"""

from __future__ import annotations

import asyncio
import logging

from bot.app_server.events import Begin
from bot.app_server.inbox import Inbox, OldMessage
from bot.app_server.source import Source

log = logging.getLogger(__name__)

READ_AT_ONCE = 2
READ_SECS = 20.0
MAX_ID = 2**63 - 1
# Discord's ids start with the milliseconds since the start of 2015.
_EPOCH_MS = 1420070400000


class Unreachable(Exception):
    """Discord could not be asked. Later it may work."""


def id_at(ts: float) -> int:
    """The lowest id a message from this moment can have."""
    return max(0, int(ts * 1000) - _EPOCH_MS) << 22


def _limit(begin: Begin) -> int:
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


class Older:
    """Used on the event loop only."""

    def __init__(self, source: Source, inbox: Inbox) -> None:
        self._source = source
        self._inbox = inbox
        self._few = asyncio.Semaphore(READ_AT_ONCE)

    async def _begin(self, thread_id: str) -> Begin:
        return await self._source.run(self._source.events.begin, thread_id)

    async def page(self, thread_id: str, before: int | None) -> dict:
        """``OlderResponse``: the messages right before this one, or before the log."""
        begin = await self._begin(thread_id)
        async with self._few:
            try:
                found = await asyncio.wait_for(
                    self._inbox.older(thread_id, min(before or MAX_ID, _limit(begin))), READ_SECS)
            except Exception as exc:
                log.warning("App: an old conversation could not be read (%s)", type(exc).__name__)
                raise Unreachable from None
        return {
            "messages": [public_message(m) for m in found.messages if m.id not in begin.message_ids],
            "cursor": str(found.cursor) if found.cursor is not None else None,
        }

    async def has(self, thread_id: str, message_id: int) -> bool:
        """Whether a message with this id is one of before the log."""
        begin = await self._begin(thread_id)
        return message_id < _limit(begin) and str(message_id) not in begin.message_ids
