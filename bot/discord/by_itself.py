"""When work that nobody just asked for may start: a queue, a wake, a chain.

Such work waits for Discord, as it always did, because its cards and its answer go
there. But not for ever: after two minutes without Discord it goes ahead, as long as
Claude can be reached. In doubt it waits, and nothing is dropped. Which waiter uses
this and which waits for Discord itself is in docs/design/discord-away.md.
"""

from __future__ import annotations

import asyncio
import logging

from bot.claude import road
from bot.discord import reach

log = logging.getLogger(__name__)

AFTER_SECS = 120.0
_LOOK_SECS = 1.0
# The road was closed: not asked again every second.
_ROAD_SECS = 30.0


def time_is_up(bot) -> bool:
    """Ready, or without Discord for long enough. The road is not asked here."""
    if not bot._forums.forum_projects:
        return False      # no thread can be found yet
    if getattr(bot, "_cleanup_task", None) is not None and bot.cleaning_up():
        return False
    if reach.there():
        return bot._ready_event.is_set()
    return reach.away_secs() >= AFTER_SECS


async def may_start(bot) -> bool:
    """Ask this right before the release: what is let go now can't be taken back."""
    return time_is_up(bot) and (reach.there() or await road.is_open())


async def wait(bot, label: str) -> None:
    """``_wait_for_ready`` for work that can also do without Discord."""
    if reach.current() is None:
        await bot._wait_for_ready(label)
        return
    waited = False
    while not await may_start(bot):
        if not waited:
            waited = True
            log.info("%s: waits for Discord, or for %d s without it", label, AFTER_SECS)
        await asyncio.sleep(_ROAD_SECS if time_is_up(bot) else _LOOK_SECS)
    if not reach.there():
        log.warning("%s: goes ahead without Discord", label)
