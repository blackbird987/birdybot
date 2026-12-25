"""What the server needs from whoever takes a message in.

The real one is bot/discord/app_inbox.py, handed over in ``service.for_bot`` so
that nothing in this package imports Discord code. The invented bot of the tests
has its own (scripts/_app_world.py).
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Literal, Protocol, get_args

SENT = "sent"  # it is in the session's hands, and a repeat starts nothing
HELD = "held"  # it may hold a secret: the owner settles that in Discord
State = Literal["sent", "held"]

# Everything a device can have done to a session, and nothing gets added by
# accident: there is no way to ask for any other button of the bot's.
Action = Literal["merge", "discard", "stop"]
ACTIONS: tuple[Action, ...] = get_args(Action)


@dataclass(frozen=True)
class Start:
    """The first message of a new session, from a project's Live page."""

    text: str   # the owner's words
    note: str   # what the session is told besides, never as the owner's words
    about: str  # what it is about, in a few words for whoever reads the thread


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

    async def act(self, thread_id: str, client_id: str, action: Action, instance_id: str) -> State:
        """Merge or discard the branch of a session, or stop its run.
        ``instance_id`` is the one the app was offered, and ``stale`` is raised
        when that is no longer what this would act on. Raises ``NotSent``."""

    async def snooze(self, thread_id: str, client_id: str, until: float | None) -> State:
        """Put a session off until then, or back in the inbox without a time.
        Nothing is posted and no turn starts. Raises ``NotSent``."""

    async def start(self, repo: str, client_id: str,
                    find: Callable[[], Awaitable[Start]]) -> tuple[State, str]:
        """Open a session in a project and send it what ``find`` gives. That is
        asked for a new id only: by the time an app asks again, the result it is
        about can be gone. Gives the thread too. Raises ``NotSent``, as ``find``
        may, and then there is no thread either."""

    def sent_at(self, client_id: str) -> float | None:
        """When what has this id went to its session. None while it is held."""

    def thread_of(self, client_id: str) -> str | None:
        """The session that what has this id went to, or will go to. Empty while
        that is being opened, None when nothing with this id is known."""

    async def stop(self) -> None:
        """Take nothing new, and finish what is half way."""
