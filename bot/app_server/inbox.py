"""What the server needs from whoever takes a message in.

The real one is bot/discord/app_inbox.py, handed over in ``service.for_bot`` so
that nothing in this package imports Discord code. The invented bot of the tests
has its own (scripts/_app_world.py).
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Collection, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Literal, Protocol, get_args

from bot.app_server.bot_settings import BotSettings, NewSchedule, ScheduleAction, Times
from bot.app_server.capture import Desk
from bot.app_server.events import FileRef
from bot.app_server.offers import ItemAction
from bot.pictures import Kind
from bot.store.older_store import Along, Stored

SENT = "sent"  # it is in the session's hands, and a repeat starts nothing
HELD = "held"  # it may hold a secret: the owner settles that, here or in Discord
State = Literal["sent", "held"]

# Everything a device can have done to a session, and nothing gets added by
# accident: there is no way to ask for any other button of the bot's.
Action = Literal["merge", "discard", "stop", "start_now", "stop_waiting", "queue", "retry", "continue",
                 "resume", "resolve", "close", "branch", "send_now", "cancel_waiting",
                 "build_and_ship", "tldr", "where", "fresh_start", "fresh_back", "continue_anyway",
                 "missed", "missed_meaning", "missed_narrow", "missed_bug"]
ACTIONS: tuple[Action, ...] = get_args(Action)

# The answers to a message on hold. The last one only where it can be one.
HoldChoice = Literal["secret", "not_secret", "private_key"]
HOLD_CHOICES: tuple[HoldChoice, ...] = get_args(HoldChoice)

# What a session can have of its own, by name. None is back to the default.
Settings = Mapping[str, str | None]

# How long writing out all clips of one message may take. The app waits longer
# than this and the upload together (UPLOAD_TIMEOUT in app/src/lib/client.ts), so
# that it always hears from the bot what went wrong.
HEAR_SECS = 180.0
# What the owner reads when ``Inbox.hears`` is false.
NO_VOICE = "The bot can't write out voice: it has no OpenAI key."


# Who said something in a thread before the log was there. "bot" is a note of the
# bot's own, "session" an answer, "guest" anybody else.
Who = Literal["owner", "guest", "session", "bot"]


@dataclass(frozen=True)
class OldPicture:
    """A picture of an old message, by its place in there."""

    at: int
    width: int | None = None
    height: int | None = None


@dataclass(frozen=True)
class OldMessage:
    """One message from before the log. Its text has been through the filter."""

    id: str
    at: float
    who: Who
    text: str
    pictures: tuple[OldPicture, ...] = ()


@dataclass(frozen=True)
class OldPage:
    """Some old messages, oldest first, and where to go on: ask for what is
    before ``cursor``. None when there is nothing before them."""

    messages: tuple[OldMessage, ...] = ()
    cursor: int | None = None
    # Of a page around a place or after one: ask for what is after this one. None
    # when nothing follows before the log.
    after: int | None = None
    # The copy ends here, and nobody knows whether something was said after it.
    unsure: bool = False


@dataclass(frozen=True)
class OldPlace:
    """A message from before the log, to read what is around it or right after it."""

    id: int
    after: bool = False


@dataclass(frozen=True)
class Clip:
    """Something the owner said, as the phone recorded it."""

    audio: bytes = field(repr=False)
    kind: str  # one of the types web.py takes, without its parameters


@dataclass(frozen=True)
class Picture:
    """A picture the owner adds to a message."""

    data: bytes = field(repr=False)
    kind: Kind  # by its bytes, never by what the phone says it is

    @property
    def size(self) -> int:
        return len(self.data)


@dataclass(frozen=True)
class File:
    """Any other file the owner adds, with the name the phone gives it."""

    data: bytes = field(repr=False)
    name: str


@dataclass(frozen=True)
class Remark:
    """What the owner says about one piece of an answer: typed, or in one of the
    message's clips."""

    piece: str
    text: str = ""
    clip: int | None = None   # its place among the clips


@dataclass(frozen=True)
class Remarks:
    """Remarks on one answer. Every piece stands in there: web.py has looked."""

    answer: int   # its event in the log
    items: tuple[Remark, ...]


@dataclass(frozen=True)
class FileKind:
    """Files a session can use: the endings of their names, and how many bytes one
    can have at the most. The app looks before it sends, the bot looks again."""

    name: str
    endings: tuple[str, ...]
    most: int


@dataclass(frozen=True)
class Start:
    """The first message of a new session, and what that session is set to."""

    text: str        # what the owner typed
    note: str = ""   # what the session is told besides, never as the owner's words
    about: str = ""  # what it is about, in a few words for whoever reads the thread
    clips: Sequence[Clip] = ()
    pictures: Sequence[Picture] = ()
    files: Sequence[File] = ()
    settings: Settings = field(default_factory=dict)


@dataclass(frozen=True)
class Question:
    """What a message on hold waits for. Never with any part of what is in it."""

    hold: str
    text: str
    choices: tuple[HoldChoice, ...]


@dataclass(frozen=True)
class ToClose:
    """One session of a request to close, and the run its Close was offered for."""

    thread_id: str
    target: str
    confirmed: bool = False   # they were told what it leaves undone


@dataclass(frozen=True)
class Stayed:
    """One that was not closed or put off, and why, in words for the owner."""

    thread_id: str
    title: str
    why: str


@dataclass(frozen=True)
class Closed:
    """What came of a request to close some sessions."""

    closed: tuple[str, ...]
    stayed: tuple[Stayed, ...] = ()
    undo_until: float | None = None   # None: there is nothing to take back any more


@dataclass(frozen=True)
class PutOff:
    """What came of a request to put some sessions off, or to have them back."""

    put: tuple[str, ...]
    stayed: tuple[Stayed, ...] = ()
    until: float | None = None


AccountAction = Literal["check", "retry", "wait", "sign_in"]


@dataclass(frozen=True)
class ClaudeAccount:
    """``ClaudeAccount`` of the contract."""
    id: str
    label: str
    state: Literal["works", "limit", "out"]
    text: str | None
    since: float | None
    until: float | None
    ends: float | None
    waits_until: float | None
    can: tuple[AccountAction, ...]


@dataclass(frozen=True)
class SignIn:
    """``SignIn`` of the contract. The link is a secret."""
    id: str
    account: str
    step: str
    link: str | None = field(repr=False)
    text: str
    until: float


@dataclass(frozen=True)
class Accounts:
    accounts: tuple[ClaudeAccount, ...]
    sign_in: SignIn | None
    why_not: str | None


@dataclass(frozen=True)
class PickRoot:
    """``PickRoot`` of the contract."""
    id: str
    name: str


@dataclass(frozen=True)
class PickFolder:
    """``PickFolder`` of the contract."""
    id: str
    name: str
    root: str
    project: str | None
    changed_at: float


@dataclass(frozen=True)
class Folders:
    """``ProjectFolders`` of the contract."""
    roots: tuple[PickRoot, ...]
    folders: tuple[PickFolder, ...]
    github: bool


@dataclass(frozen=True)
class NewProject:
    """A project of a folder that is there, or of a new one with its own name in a root.
    Both by the id the app was shown."""

    name: str
    folder: str | None = None
    root: str | None = None
    github: bool = False       # a private repo there too, for a new one only
    similar_ok: bool = False   # they saw that it looks like another one


class NotSent(Exception):
    """Nothing was sent and nothing was started, so the same id may be used
    again. ``code`` is an ``ErrorCode`` of app/contract/api.ts."""

    def __init__(self, code: Literal["not_found", "unavailable", "stale", "similar", "bad_request"],
                 message: str = "") -> None:
        super().__init__(code)
        self.code = code
        self.message = message


class Inbox(Protocol):
    @property
    def hears(self) -> bool:
        """Whether the bot can write out what somebody says."""

    @property
    def file_kinds(self) -> tuple[FileKind, ...]:
        """The files it takes."""

    async def say(self, thread_id: str, client_id: str, text: str, clips: Sequence[Clip] = (),
                  pictures: Sequence[Picture] = (), files: Sequence[File] = (), *,
                  interrupt: bool = False, suggested: str | None = None,
                  remarks: Remarks | None = None) -> State:
        """Send ``text`` and then what is said in ``clips`` to a session as the
        owner's words, with ``pictures`` and ``files``, all of it or nothing. Raises ``NotSent``.
        ``remarks`` come after their other words. A clip that belongs to one is said there.
        ``interrupt``: stop what the session does now, instead of waiting for it.
        ``suggested``: the suggested reply it was made from, by id. When that one does not
        stand any more the message is ``stale``: they have not seen what came after it."""

    async def change(self, thread_id: str, client_id: str, message: str, revision: int, text: str) -> State:
        """New words for a ``message`` that waits. ``revision`` is of the words the
        owner had in front of them. Raises ``NotSent``."""

    async def earlier(self, thread_id: str, client_id: str) -> State | None:
        """What came of a message with this id that is here already. Waits for one
        that is still being written out or posted. None: send it. Raises ``NotSent``."""

    async def pick(self, thread_id: str, client_id: str, button: str) -> State:
        """Tap a choice; ``button`` is its callback. Raises ``NotSent``."""

    async def act(self, thread_id: str, client_id: str, action: Action, target: str,
                  message_id: str | None = None) -> tuple[State, str]:
        """Do what the app offers for a session. ``target`` is what it was offered
        for (a run, a wake, an entry of the queue), and ``stale`` is raised when that
        is no longer what this would act on. ``message_id`` is the answer to branch
        from. Gives the thread too, a new one for a branch. Raises ``NotSent``."""

    async def close(self, client_id: str, asked: Sequence[ToClose]) -> Closed:
        """Close these sessions, all in one go. They leave the lists at once, and
        until ``undo_until`` it can be taken back. One that can't be closed stays,
        with the reason. The same id gets the same answer. Raises ``NotSent``."""

    async def undo_close(self, client_id: str) -> tuple[str, ...]:
        """Take the close with this id back, as if it never was. Gives its sessions.
        ``stale`` when it is too late. Raises ``NotSent``."""

    async def item(self, client_id: str, key: str, action: ItemAction, stamp: str | None = None,
                   device: str = "") -> State:
        """The same for what waits for the owner next to the sessions, by the key of
        its ``WaitingItem`` and the ``stamp`` it was shown with. ``device``: the id of
        the one that asks. Raises ``NotSent``."""

    def desk(self) -> Desk:
        """What of that is going on, and how it ended."""

    def question(self, client_id: str) -> Question | None:
        """What the message with this id waits for, while it is on hold."""

    async def answer(self, client_id: str, answer_id: str, hold: str, choice: HoldChoice) -> State:
        """Answer that question. ``HELD`` again when there is a next one. Raises
        ``NotSent``, ``stale`` when it was answered in Discord."""

    async def snooze(self, thread_id: str, client_id: str, until: float | None) -> State:
        """Put a session off until then, or back in the inbox without a time.
        Nothing is posted and no turn starts. Raises ``NotSent``."""

    async def put_off(self, client_id: str, thread_ids: Sequence[str], until: float | None, *,
                      when_short: bool = False) -> PutOff:
        """``snooze`` for some sessions, all in one go. With ``when_short`` they come
        back one at a time as the inbox gets short, and ``until`` is not looked at.
        One that can't be put off stays, with the reason. Raises ``NotSent``."""

    async def change_settings(self, thread_id: str, client_id: str, chosen: Settings) -> State:
        """Set the mode, effort or model of a session, from its next turn on.
        Nothing is posted and no turn starts. Raises ``NotSent``."""

    async def pin(self, thread_id: str, client_id: str, pinned: bool) -> State:
        """Keep a session at hand, or not any more. Only the app shows it, nothing
        is posted and no turn starts. Raises ``NotSent``."""

    async def rename(self, thread_id: str, client_id: str, name: str) -> State:
        """Give a session a name of the owner's. Discord follows later, nothing
        is posted and no turn starts. Raises ``NotSent``."""

    async def start(self, repo: str, client_id: str,
                    find: Callable[[], Awaitable[Start]]) -> tuple[State, str]:
        """Open a session in a project and send it what ``find`` gives. That is
        asked for a new id only: by the time an app asks again, the result it is
        about can be gone. Gives the thread too. Raises ``NotSent``, as ``find``
        may, and then there is no thread either."""

    async def started(self, repo: str, client_id: str) -> tuple[State, str] | None:
        """What ``start`` already made of this id, like ``earlier``. None: start it."""

    def sent_at(self, client_id: str) -> float | None:
        """When what has this id went to its session. None while it is held."""

    def thread_of(self, client_id: str) -> str | None:
        """The session that what has this id went to, or will go to. Empty while
        that is being opened and for what is about no session, None when nothing
        with this id is known. Raises ``NotSent`` instead of that None while
        nothing could be sent either."""

    async def attachment(self, thread_id: str, ref: FileRef) -> bytes | None:
        """A picture or a file out of a message in Discord, or None when it is not there
        any more. Raises when Discord could not be asked."""

    async def older(self, thread_id: str, before: int) -> OldPage:
        """What was said in this thread before the message with this id. Raises
        when Discord could not be asked."""

    async def older_copy(self, thread_id: str, before: int, limit: int | None, since: float | None) -> OldPage | None:
        """The same out of the bot's own copy, without Discord. None: the copy does not
        have all of this thread up to ``limit`` (None: the thread is not in the log).
        ``since``: when the log itself began."""

    async def older_copy_at(self, thread_id: str, place: OldPlace, limit: int | None,
                            since: float | None) -> OldPage | None:
        """What the copy has around a place or after it, below ``limit``. None when it
        does not have that place, or can have a hole next to it."""

    async def older_at(self, thread_id: str, place: OldPlace, limit: int | None) -> OldPage:
        """The same out of Discord. Raises when that could not be asked."""

    def sent_from_app(self) -> Mapping[int, Mapping[str, str]]:
        """Per thread, the messages in Discord that hold what the owner sent from the
        app. A copy, taken on the loop, for ``old_said``."""

    def old_said(self, kept: Sequence[Stored], me: int, sent: Mapping[str, str],
                 go_on: Callable[[], None], *, as_kept: bool = False) -> list[OldMessage]:
        """What these messages of the bot's own copy (of one thread, oldest first) say,
        like ``older_copy``. In any thread, and never waits for the loop. ``go_on`` is
        called at every message and ends the work by raising. ``as_kept`` leaves out
        the filter as it is today: only to look whether the filtered text is worth
        making, and never to show or to say anything about."""

    def old_whole(self, kept: Along, first: int, last: int, sent: Mapping[str, str]) -> Sequence[Stored] | None:
        """The part of these that says what the messages from ``first`` to ``last`` are,
        for ``old_said``: an old answer is only known as one by what stands before it.
        None when that takes more of them. In any thread, like ``old_said``."""

    async def older_picture(self, thread_id: str, message_id: str, at: int) -> bytes | None:
        """The picture in this place of an old message, like ``picture``."""

    async def bot_settings(self) -> BotSettings:
        """Of what the bot knows already: a page that opens fetches nothing."""
        ...

    async def restart(self, client_id: str) -> None:
        """Start the bot again once nothing works, or join a restart that waits for
        that. The same id asks for one restart, also after it. Raises ``NotSent``."""

    async def set_quiet(self, to: Literal["on", "off", "usual"] | Times) -> None:
        """Quiet hours: off, on with the last times, as configured, or at these. Raises
        ``NotSent``."""

    async def set_brake(self, to: Literal["on", "off"] | int) -> None:
        """How much of the week is kept, or not at all until it starts again. Raises
        ``NotSent``."""

    async def add_schedule(self, client_id: str, wanted: NewSchedule, device: str) -> None:
        """``device``: the id of the one that asks. The same id adds one. Raises
        ``NotSent``, and keeps nothing of a text with a key in it."""

    async def on_schedule(self, client_id: str, sid: str, action: ScheduleAction, once: str | None = None) -> None:
        """``once``: a new moment for one that was paused past its only one. A second
        ``run_now`` while it runs starts nothing. Raises ``NotSent``."""

    def schedules_of(self, devices: Collection[str]) -> tuple[str, ...]:
        """The names of the schedules that these devices made and that go on. By id."""
        ...

    async def project_folders(self) -> Folders:
        """What a project can be made of. Raises ``NotSent``."""
        ...

    async def add_project(self, client_id: str, wanted: NewProject) -> str:
        """Gives its name, once it is registered. The rest follows. ``similar`` when it
        looks like one that is there. The same id adds one. Raises ``NotSent``."""
        ...

    async def hide_project(self, name: str, hidden: bool) -> None:
        """Out of sight until work starts in it, or back. Raises ``NotSent``."""
        ...

    async def describe_project(self, name: str, text: str) -> None:
        """Its line of description. Empty: the one it says of itself. Raises ``NotSent``."""
        ...

    async def accounts(self) -> Accounts:
        ...

    async def on_account(self, account: str, action: AccountAction) -> None:
        """``stale`` when that can't be done about it any more."""
        ...

    async def sign_in_code(self, sign_in: str, code: str) -> None:
        """The code goes to the CLI and nowhere else."""
        ...

    async def stop_sign_in(self, sign_in: str) -> None:
        """Nothing to stop is fine too."""
        ...

    async def stop(self) -> None:
        """Take nothing new, and finish what is half way."""
