"""The one loop that keeps this bot's Discord client connected.

discord.py comes back by itself once it has been connected. It does not when
Discord is away at the login or at the very first connection: then its client is
spent, and until this build only a restart helped. Here the same client is made
ready again and tried for as long as it takes. What is this bot's own fault (a wrong
token, a closing code it can't go on from) ends the loop as before.

How a spent client is made ready again was measured on discord.py 2.7.1: see the
finding named in docs/design/discord-away.md.
"""

from __future__ import annotations

import asyncio
import logging
import time

import aiohttp
import discord
from discord.backoff import ExponentialBackoff

from bot import way_back
from bot.discord import reach

log = logging.getLogger(__name__)

FIRST_PAUSE_SECS = 5.0
LONGEST_PAUSE_SECS = 180.0
# discord.py tries a server fault five times itself, which takes 25 seconds.
LOGIN_SECS = 60.0
# Connected for this long, then the next trouble starts with a short pause again.
_STEADY_SECS = 600.0


class _Backoff(ExponentialBackoff):
    """discord.py's own, which can wait 17 minutes before it tries to come back."""

    def delay(self) -> float:
        return min(super().delay(), LONGEST_PAUSE_SECS)


def is_outside(exc: BaseException | None) -> bool:
    """No line or Discord itself in trouble, so the same client is tried again.

    Narrower than ``way_back.is_outside``: a closing code ends a client for good.
    """
    if isinstance(exc, discord.HTTPException):
        return exc.status >= 500
    if isinstance(exc, (discord.GatewayNotFound, *reach.LINE_FAULTS)):
        return True
    if isinstance(exc, AttributeError):
        # The first connection failed: discord.py then trips over the socket it
        # never had, and what really happened is what it was handling.
        return is_outside(exc.__cause__ or exc.__context__)
    return False


async def _make_ready_again(bot: discord.Client) -> None:
    """A client that failed, as good as new. Without the last step it logs in and is
    deaf, without the connector its session stays closed."""
    await discord.Client.close(bot)
    bot.clear()
    bot.ws = None  # type: ignore[assignment]  # or it would resume a session it has forgotten
    bot.http.connector = discord.utils.MISSING
    await bot._async_setup_hook()


async def run(bot: discord.Client, token: str) -> None:
    """Connect, and stay. Returns or raises only when trying again can't help."""
    discord.client.ExponentialBackoff = _Backoff  # type: ignore[misc]
    pause = FIRST_PAUSE_SECS
    while True:
        began = time.monotonic()
        try:
            with reach.past_the_gate():
                async with asyncio.timeout(LOGIN_SECS):
                    await bot.login(token)
            await bot.connect(reconnect=True)
            return
        except Exception as exc:
            if getattr(bot, "_closing_down", False):
                return
            if not is_outside(exc):
                raise
            # Before anything else: a closed client counts as gone for good.
            bot._trying = True  # type: ignore[attr-defined]
            log.warning("No connection to Discord (%s), trying again",
                        type(exc.__context__ or exc).__name__)
        if not bot._ready_event.is_set():  # type: ignore[attr-defined]
            way_back.outside("Discord cannot be reached")
        reach.logged_in(False)
        try:
            await _make_ready_again(bot)
            if time.monotonic() - began > _STEADY_SECS:
                pause = FIRST_PAUSE_SECS
            await _pause(pause)
        finally:
            bot._trying = False  # type: ignore[attr-defined]
        pause = min(pause * 2, LONGEST_PAUSE_SECS)


async def _pause(secs: float) -> None:
    """Shorter when Discord did not answer a moment ago and now does."""
    gate = reach.current()
    if gate is None or await gate.ask():
        await asyncio.sleep(secs)
        return
    try:
        await asyncio.wait_for(gate.wait_answer(), secs)
    except TimeoutError:
        pass
