"""Is the road to Claude open? Asked before work starts by itself without Discord.

Discord away can mean Discord, or this machine's whole line. In the second case a
run would fail at once and take its place in the queue with it. See
docs/design/discord-away.md.
"""

from __future__ import annotations

import logging

import aiohttp

log = logging.getLogger(__name__)

URL = "https://api.anthropic.com/"
_SECS = 10.0


async def is_open() -> bool:
    """One small request without a key. Any answer at all is a yes, and nothing of
    this machine's owner is in it."""
    try:
        # trust_env: the CLI goes through the same proxy when there is one.
        async with aiohttp.ClientSession(
                timeout=aiohttp.ClientTimeout(total=_SECS), trust_env=True) as session:
            async with session.head(URL, allow_redirects=False):
                return True
    except (OSError, aiohttp.ClientError, TimeoutError) as exc:
        log.info("The road to Claude is closed (%s)", type(exc).__name__)
        return False
