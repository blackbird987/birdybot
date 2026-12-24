"""What the server needs from whoever takes a message in.

The real one is bot/discord/app_inbox.py, handed over in ``service.for_bot`` so
that nothing in this package imports Discord code. The invented bot of the tests
has its own (scripts/_app_world.py).
"""

from __future__ import annotations

from typing import Literal, Protocol

SENT = "sent"  # it is in the session's hands, and a repeat starts nothing
HELD = "held"  # it may hold a secret: the owner settles that in Discord
State = Literal["sent", "held"]


class NotSent(Exception):
    """Nothing was sent and nothing was started, so the same id may be used
    again. ``code`` is an ``ErrorCode`` of app/contract/api.ts."""

    def __init__(self, code: Literal["not_found", "unavailable", "stale", "bad_request"],
                 message: str = "") -> None:
        super().__init__(code)
        self.code = code
        self.message = message


class Inbox(Protocol):
    async def say(self, thread_id: str, client_id: str, text: str) -> State:
        """Send ``text`` to a session as the owner's words. Raises ``NotSent``."""

    async def pick(self, thread_id: str, client_id: str, button: str) -> State:
        """Tap a choice; ``button`` is its callback. Raises ``NotSent``."""

    async def stop(self) -> None:
        """Take nothing new, and finish what is half way."""
