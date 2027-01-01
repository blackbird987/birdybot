"""What the owner says, picks and does in the own app, brought into the bot.

The HTTP side (bot/app_server/web.py) has checked the device and the request.
From here a message goes the same way as one typed in Discord:

1. The secret door, before a word of it is posted or logged. Voice clips are
   written out before that. The audio is never kept, and one clip that cannot be
   written out stops the whole message.
2. A copy in the Discord thread, posted by the bot. Discord stays complete, and
   whoever reads the thread for what the owner asked counts the copy as theirs
   by its stored id (bot/discord/mirror.py). Pictures are in that copy as real
   attachments, and wait for the session where an upload in Discord does.
3. The id the app made for it is stored, together with the ids of the copy,
   before the turn starts. An app that lost the answer asks again with the same
   id and gets the same answer. That is what keeps one message from starting two
   turns, so nothing may be awaited between the last post and the store.
4. The turn, through bot/discord/inbound.py. Never through a copy of it.

A new session (``start``) is an empty thread and then the same four steps in it.
Its clips are written out before that thread is made, and its mode, effort and
model are on the thread before the first turn reads them.

What the owner taps instead of says is in app_actions.py, app_later.py,
app_closing.py and app_accounts.py, on which this is built.

Up to step 3 a failure leaves nothing behind: posts are taken back, a thread that
was made for it is removed, and the id is free again. Text is never written to
the bot's log here, not even with an error.
"""

from __future__ import annotations

import asyncio
import io
import logging
import time
from collections.abc import Awaitable, Callable, Collection, Mapping, Sequence
from dataclasses import dataclass, field, replace
from functools import partial
from typing import TYPE_CHECKING, Any
from urllib.parse import urlsplit

import discord

from bot import config
from bot.app_server.events import FileRef
from bot.app_server.inbox import (
    HEAR_SECS, HELD, NO_VOICE, SENT, Clip, File, FileKind, HoldChoice, NotSent, OldMessage, OldPage, OldPlace, Picture,
    Question, Remarks, Settings, Start, State,
)
from bot.discord import app_files, attachments, copies, inbound, mirror, older, older_form, secret_door
from bot.discord.app_actions import OWNER, _seen, _Send
from bot.discord.app_projects import AppProjects
from bot.discord.reach import DiscordAway
from bot.engine import pending, quiet, steering
from bot.engine.directives import choices, suggest
from bot.engine.images import pack_messages
from bot.peer_confine import neutralise
from bot.platform.recording import goes_later, note_owed, person, send_line
from bot.services import audio
from bot.store import event_log, older_store, picture_store

if TYPE_CHECKING:
    from bot.discord.bot import ClaudeBot

log = logging.getLogger(__name__)

# How long ``stop`` waits for a turn that was just started to reach the restart
# queue. One that is really running is the drain's business.
_SETTLE_SECS = 2.0
# A message with pictures or files is given longer to go up. Cut off half way it can be in
# Discord all the same with nothing here that says so, and then the next try from
# the phone posts it a second time.
_UPLOAD_SECS = 12.0
# What a server without boosts takes, for when Discord did not say.
_DISCORD_FILE_BYTES = discord.utils.DEFAULT_FILE_SIZE_LIMIT_BYTES
_JUST_STARTED_SECS = 15.0
# Answers to a held message, remembered for an app that lost the reply.
_ANSWERS_KEPT = 50
MOVED_ON = "The conversation moved on since you wrote this. Send it now?"
_ANSWERED = "That question is answered already, or it waited too long."

# How many clips of one message are written out at the same time.
_HEAR_AT_ONCE = 3
# The speech service goes by the ending of the name. Made here and not by the phone.
_ENDINGS = {"audio/webm": "webm", "audio/ogg": "ogg", "audio/mp4": "m4a"}

# Of an old conversation: how many messages are read at once (the most Discord
# gives), and how often to look further when all of them were status cards.
_OLDER_READ = 100
_OLDER_ROUNDS = 4

# Where Discord keeps files. An address out of a message goes nowhere else.
_FILE_HOSTS = frozenset({"cdn.discordapp.com", "media.discordapp.net"})


# Above remarks on parts of an answer, for the session.
_REMARKS = ("[From the bot: the user marked parts of an answer you gave in this conversation and made a remark "
            "on each. The lines that begin with > are quoted from that answer, only to show what a remark is "
            "about. The user's remark stands under each quote.]")


_KEPT = "Your words are kept."
# What a message that Discord gets later may wait for the log (``event_log.on_disk``).
_ON_DISK_SECS = 1.0
_FAR_BACK = "Reading this far back"


class _NoCopy(Exception):
    """The copy of the older conversations does not cover this one."""


@dataclass(frozen=True)
class _Read:
    """Older messages as they came, the newest first, and what tells who wrote them."""

    messages: list[Any]
    me: int
    from_app: Mapping[str, str]
    purged: Collection[int]


@dataclass(frozen=True)
class _Remark:
    """What the owner said about one piece of an answer."""

    piece: str = field(repr=False)
    words: str = field(repr=False)
    spoken: bool = False

    @property
    def marked(self) -> str:
        return f"[Voice message] {self.words}" if self.spoken else self.words

    @property
    def quoted(self) -> str:
        """The piece for the session. An order to the bot in it is not given again."""
        return "\n".join(f"> {line}".rstrip() for line in neutralise(self.piece).splitlines())


@dataclass(frozen=True)
class _Words:
    """What the owner wrote and said, after the secret door."""

    typed: str = field(repr=False)
    spoken: list[str] = field(default_factory=list, repr=False)
    # Of the files: the bot's line about a .env, the words the door cleaned, and
    # what it took whole.
    env_summary: str = ""
    sanitized: dict[int, str] = field(default_factory=dict, repr=False)
    consumed: set[int] = field(default_factory=set)
    remarks: tuple[_Remark, ...] = ()

    @property
    def _own(self) -> tuple[str, ...]:
        return tuple(filter(None, (self.typed, *(f"[Voice message] {w}" for w in self.spoken))))

    @property
    def text(self) -> str:
        """For Discord, the way a voice note there reads."""
        return "\n\n".join((*self._own, *(f"{mirror.piece(r.piece)}\n{r.marked}" for r in self.remarks)))

    @property
    def prompt(self) -> str:
        """For the session. The files come after this."""
        remarks = (_REMARKS, *(f"{r.quoted}\n\n{r.marked}" for r in self.remarks)) if self.remarks else ()
        return "\n\n".join(filter(None, (*self._own, *remarks, self.env_summary)))


@dataclass(frozen=True)
class _Upload:
    """What goes up to Discord under a name."""

    name: str
    data: bytes = field(repr=False)

    @property
    def size(self) -> int:
        return len(self.data)


class AppInbox(AppProjects):
    """What the app says, on top of what it taps."""

    def __init__(self, bot: ClaudeBot) -> None:
        super().__init__(bot)
        self._order: dict[str, asyncio.Lock] = {}
        self._hearing: set[asyncio.Task] = set()
        # By the id of the answer, so one that is sent twice answers once.
        self._answers: dict[str, asyncio.Task] = {}

    # --- what the server calls ---

    @property
    def hears(self) -> bool:
        return bool(config.OPENAI_API_KEY)

    @property
    def file_kinds(self) -> tuple[FileKind, ...]:
        return app_files.KINDS

    async def earlier(self, thread_id: str, client_id: str) -> State | None:
        self._check(thread_id)
        if (earlier := self._earlier(thread_id, client_id)) is not None:
            return earlier
        send = self._open.get(client_id)
        return await asyncio.shield(send.task) if send else None

    async def say(self, thread_id: str, client_id: str, text: str, clips: Sequence[Clip] = (),
                  pictures: Sequence[Picture] = (), files: Sequence[File] = (), *,
                  interrupt: bool = False, suggested: str | None = None,
                  remarks: Remarks | None = None) -> State:
        # No suspension when that is None, so nobody else can take the id.
        if (earlier := await self.earlier(thread_id, client_id)) is not None:
            return earlier
        if not event_log.active():
            # Nobody would know later what Discord still has to get.
            self._needs_discord("A message", _KEPT)
        quiet.note_owner_seen(self._bot._store)
        if suggested is not None:
            standing = suggest.current(self._bot._store, thread_id)
            if standing is None or standing["id"] != suggested:
                raise NotSent("stale", MOVED_ON)
        send = self._open[client_id] = _Send(
            thread_id, pictures=pictures, interrupt=interrupt, suggested=suggested, remarks=remarks)
        send.task = asyncio.create_task(self._say(send, client_id, text, clips, files))
        send.task.add_done_callback(_seen)
        # Shielded: a phone that hangs up must not stop a message half way.
        return await asyncio.shield(send.task)

    async def started(self, repo: str, client_id: str) -> tuple[State, str] | None:
        self._check_ready()
        store = self._bot._store
        if repo not in store.list_repos():
            raise NotSent("not_found", "The bot does not know this project.")
        if record := store.get_app_send(client_id):
            lookup = self._bot._forums.thread_to_project(record["thread_id"])
            if lookup and lookup[0].repo_name != repo:
                raise NotSent("bad_request", "That id belongs to another session.")
            return SENT, record["thread_id"]
        send = self._open.get(client_id)
        if send is None:
            return None
        if send.repo != repo:
            raise NotSent("bad_request", "That id belongs to another session.")
        if send.held:
            return HELD, send.thread_id
        return await asyncio.shield(send.task), send.thread_id

    async def start(self, repo: str, client_id: str,
                    find: Callable[[], Awaitable[Start]]) -> tuple[State, str]:
        """A new session, with ``find()`` as the owner's first message."""
        if (known := await self.started(repo, client_id)) is not None:
            return known
        self._needs_discord("A new session", _KEPT)
        quiet.note_owner_seen(self._bot._store)
        send = self._open[client_id] = _Send("", repo)
        send.task = asyncio.create_task(self._begin(send, client_id, find))
        send.task.add_done_callback(_seen)
        return await asyncio.shield(send.task), send.thread_id

    async def pick(self, thread_id: str, client_id: str, button: str) -> State:
        """No await up to the store, so of a tap here and one in Discord only
        one can win (``claim_for_tap``)."""
        self._check(thread_id)
        if (earlier := self._earlier(thread_id, client_id)) is not None:
            return earlier
        if client_id in self._open:  # a message still on its way has this id
            raise NotSent("bad_request", "That id is taken.")
        prefix, _, rest = button.partition(":")
        instance_id, _, idx_raw = rest.rpartition(":")
        if f"{prefix}:" != choices.CHOICE_PREFIX or not instance_id or not idx_raw.isdecimal():
            raise NotSent("bad_request", "That is not a choice.")
        idx = int(idx_raw)
        quiet.note_owner_seen(self._bot._store)
        offer, label = choices.claim_for_tap(self._bot._store, thread_id, instance_id, idx)
        if offer is None or label is None:
            self._log_tap(thread_id, button, stale=True)
            raise NotSent("stale", choices.STALE_TAP_TEXT)
        self._bot._store.put_app_send(client_id, thread_id, [])
        self._start_turn(self._pick(thread_id, button, instance_id, offer, idx, label))
        return SENT

    async def change_settings(self, thread_id: str, client_id: str, chosen: Settings) -> State:
        """Like for Later: nothing is posted. The mode shows in the thread's tag."""
        self._check(thread_id)
        if (earlier := self._earlier(thread_id, client_id)) is not None:
            return earlier
        if client_id in self._open:
            raise NotSent("bad_request", "That id is taken.")
        store = self._bot._store
        quiet.note_owner_seen(store)
        self._bot.set_thread_settings(thread_id, chosen)
        store.put_app_send(client_id, thread_id, [])
        return SENT

    def sent_at(self, client_id: str) -> float | None:
        record = self._bot._store.get_app_send(client_id)
        return record["at"] if record else None

    def thread_of(self, client_id: str) -> str | None:
        if record := self._bot._store.get_app_send(client_id):
            # The key of an item is no thread (``AppActions.item``).
            return "" if ":" in record["thread_id"] else record["thread_id"]
        if send := self._open.get(client_id):
            return send.thread_id
        # "Never heard of it" makes the app send it, and the answer to that would be a no.
        self._check_ready()
        return None

    def question(self, client_id: str) -> Question | None:
        return secret_door.app_question(client_id)

    async def answer(self, client_id: str, answer_id: str, hold: str, choice: HoldChoice) -> State:
        if (earlier := self._answers.get(answer_id)) is not None:
            if earlier.get_name() != hold:
                raise NotSent("bad_request", "That id is taken.")
        else:
            self._check_ready()
            question = self.question(client_id)
            if question is None or question.hold != hold or choice not in question.choices:
                raise NotSent("stale", _ANSWERED)
            quiet.note_owner_seen(self._bot._store)
            # A task, so an app that gives up on the reply does not break it off.
            earlier = self._answers[answer_id] = asyncio.create_task(
                secret_door.answer_from_app(self._bot, hold, choice), name=hold)
            earlier.add_done_callback(_seen)
            while len(self._answers) > _ANSWERS_KEPT:
                self._answers.pop(next(iter(self._answers)))
        if not await asyncio.shield(earlier):
            raise NotSent("stale", _ANSWERED)
        if self.sent_at(client_id) is not None:
            return SENT
        if self.question(client_id) is not None:
            return HELD
        raise NotSent("unavailable", "That message could not be sent. Send it again.")

    async def stop(self) -> None:
        """Take nothing new. A message that is posted gets stored, and a turn
        that was just started gets the time to reach the restart queue."""
        await super().stop()
        # Nothing of these is posted yet, and one can take minutes.
        for task in self._hearing:
            task.cancel()
        if going := [s for s in self._open.values() if s.task and not s.task.done()]:
            await asyncio.wait(
                [s.task for s in going],
                timeout=_UPLOAD_SECS if any(s.pictures or s.files for s in going) else _SETTLE_SECS)
        now = asyncio.get_running_loop().time()
        fresh = [t for t, at in self._turns.items() if now - at < _JUST_STARTED_SECS]
        if fresh:
            await asyncio.wait(fresh, timeout=_SETTLE_SECS)

    # --- a new session ---

    async def _begin(self, send: _Send, client_id: str, find: Callable[[], Awaitable[Start]]) -> State:
        async def open_and_say() -> State:
            start = await find()
            send.note, send.pictures = start.note, start.pictures
            send.files = await _checked(start.files)
            heard = await self._hear(start.clips)
            # Not named after what they wrote: that has not been screened yet.
            # The first turn gives the thread its title.
            thread = await self._bot._forums.get_or_create_session_thread(
                send.repo, None, "new-session", settings=start.settings)
            if thread is None:
                raise NotSent("unavailable")
            send.thread_id = str(thread.id)
            self._check(send.thread_id)
            if start.about:
                await self._post_about(thread, start.about)
            return await self._screen(send, client_id, [start.text], heard)

        try:
            return await self._freeing(client_id, open_and_say())
        except BaseException:
            if send.thread_id:
                await self._bot._forums.discard_session_thread(send.thread_id)
            raise

    async def _post_about(self, thread: Any, about: str) -> None:
        """One small line for whoever reads the thread in Discord."""
        shown = discord.utils.escape_mentions(discord.utils.escape_markdown(about))
        try:
            await send_line(thread, f"{mirror.ABOUT}{shown}", silent=True, suppress_embeds=True,
                            allowed_mentions=discord.AllowedMentions.none())
        except Exception as exc:
            log.warning("App: could not say what a session is about (%s)", type(exc).__name__)

    # --- a picture or file from before the bot kept its own ---

    async def attachment(self, thread_id: str, ref: FileRef) -> bytes | None:
        """See ``Inbox``. Only a message the log knows in that thread gets here."""
        channel: Any = self._bot.get_partial_messageable(int(thread_id))
        # The place counts through all messages the event went out as.
        place = ref.at
        for message_id in ref.message_ids:
            try:
                message = await channel.fetch_message(int(message_id))
                if ref.on_a_card:
                    return await self._from_card(next((e for e in message.embeds if e.image and e.image.url), None))
                files = older.files(message)
                if place < len(files):
                    return await self._from_file(files[place])
                place -= len(files)
            except (discord.NotFound, discord.Forbidden):
                return None
        return None

    async def older(self, thread_id: str, before: int) -> OldPage:
        """See ``Inbox``. Reading wakes no archived thread."""
        self._needs_discord(_FAR_BACK)
        channel: Any = self._bot.get_partial_messageable(int(thread_id))
        from_app = mirror.sent_from_app(self._bot._store, thread_id)
        purged = await asyncio.to_thread(older_store.purged, int(thread_id))

        async def read(before: int) -> _Read:
            found = [m async for m in channel.history(limit=_OLDER_READ, before=discord.Object(id=before))]
            return _Read(found, self._bot.user.id, from_app, purged)

        try:
            return await self._look_back(read, before)
        except discord.NotFound:
            return await self._from_copy(thread_id, before, whatever=True) or OldPage()

    async def older_copy(self, thread_id: str, before: int, limit: int | None, since: float | None) -> OldPage | None:
        """See ``Inbox``."""
        return await self._from_copy(thread_id, before, limit, since)

    def sent_from_app(self) -> dict[int, dict[str, str]]:
        """See ``Inbox``."""
        return mirror.all_sent_from_app(self._bot._store)

    def old_said(self, kept: Sequence[older_store.Stored], me: int, sent: Mapping[str, str],
                 go_on: Callable[[], None], *, as_kept: bool = False) -> list[OldMessage]:
        """See ``Inbox``. Nothing in here waits for the loop, or a stop would hang."""
        messages = [older_form.message(m) for m in kept if not m.purged]
        return older.read(messages, me=me, is_owner=self._bot._is_owner, go_on=go_on, as_kept=as_kept,
                          from_app={**sent, **{str(m.id): m.sent for m in messages if m.sent}})

    def old_whole(self, kept: older_store.Along, first: int, last: int,
                  sent: Mapping[str, str]) -> Sequence[older_store.Stored] | None:
        """See ``Inbox``. Nothing in here waits for the loop either."""
        messages = [older_form.message(m) for m in kept.messages]
        part = older.whole(messages, first, last, above=kept.above, below=kept.below, me=kept.me,
                           from_app={**sent, **{str(m.id): m.sent for m in messages if m.sent}})
        return None if part is None else kept.messages[part]

    async def _from_copy(self, thread_id: str, before: int, limit: int | None = None,
                         since: float | None = None, *, whatever: bool = False) -> OldPage | None:
        sent = mirror.sent_from_app(self._bot._store, thread_id)

        def look(before: int) -> _Read:
            batch = older_store.batch(int(thread_id), before, _OLDER_READ, limit=limit, since=since, whatever=whatever)
            if batch is None:
                raise _NoCopy
            messages = [older_form.message(m) for m in batch.messages]
            return _Read(messages, batch.me, sent | {str(m.id): m.sent for m in messages if m.sent},
                         frozenset(m.id for m in batch.messages if m.purged))

        async def read(before: int) -> _Read:
            return await asyncio.to_thread(look, before)

        try:
            return await self._look_back(read, before)
        except _NoCopy:
            return None

    async def older_copy_at(self, thread_id: str, place: OldPlace, limit: int | None,
                            since: float | None) -> OldPage | None:
        """See ``Inbox``."""
        sent = mirror.sent_from_app(self._bot._store, thread_id)

        def look(at: int) -> OldPage | None:
            span = older_store.span(int(thread_id), at, 0 if place.after else _OLDER_READ, _OLDER_READ,
                                    limit=limit, since=since)
            if span is None:
                return None
            messages = [older_form.message(m) for m in span.messages]
            page = older.piece(
                messages, at=None if place.after else at, above=span.above,
                below=span.below or not (place.after or span.whole), me=span.me, is_owner=self._bot._is_owner,
                from_app=sent | {str(m.id): m.sent for m in messages if m.sent},
                purged=frozenset(m.id for m in span.messages if m.purged))
            return replace(page, unsure=page.after is None and not span.whole)

        return await self._look_on(partial(asyncio.to_thread, look), place)

    async def older_at(self, thread_id: str, place: OldPlace, limit: int | None) -> OldPage:
        """See ``Inbox``. Reading wakes no archived thread."""
        self._needs_discord(_FAR_BACK)
        channel: Any = self._bot.get_partial_messageable(int(thread_id))
        from_app = mirror.sent_from_app(self._bot._store, thread_id)
        purged = await asyncio.to_thread(older_store.purged, int(thread_id))
        end = 2**63 - 1 if limit is None else limit

        async def look(at: int) -> OldPage:
            here = discord.Object(id=at)
            asked = channel.history(limit=_OLDER_READ, **({"after": here, "oldest_first": True} if place.after else {"around": here}))
            got = sorted([m async for m in asked], key=lambda m: m.id)
            found = [m for m in got if m.id < end]
            return await asyncio.to_thread(
                older.piece, found, at=None if place.after else at, above=True,
                below=len(found) == len(got) and (not place.after or len(got) == _OLDER_READ),
                me=self._bot.user.id, is_owner=self._bot._is_owner, from_app=from_app, purged=purged)

        page = await self._look_on(look, place)
        assert page is not None
        return page

    async def _look_on(self, look: Callable[[int], Awaitable[OldPage | None]], place: OldPlace) -> OldPage | None:
        """Further down as long as there is nothing but status cards."""
        page = await look(place.id)
        for _ in range(_OLDER_ROUNDS - 1):
            if not place.after or page is None or page.messages or page.after is None:
                break
            page = await look(page.after)
        return page

    async def _look_back(self, read: Callable[[int], Awaitable[_Read]], before: int) -> OldPage:
        """The page before this id, for Discord and for the copy. ``read`` gives up to
        ``_OLDER_READ`` messages before an id, newest first."""
        page = OldPage((), before)
        for _ in range(_OLDER_ROUNDS):
            got = await read(before)
            # The filter goes over every text, so not on the loop.
            page = await asyncio.to_thread(
                older.page, got.messages[::-1], more=len(got.messages) == _OLDER_READ, me=got.me,
                is_owner=self._bot._is_owner, from_app=got.from_app, purged=got.purged)
            if page.messages or page.cursor is None:
                break
            before = page.cursor    # nothing but status cards: look further
        return page

    async def older_picture(self, thread_id: str, message_id: str, at: int) -> bytes | None:
        """See ``Inbox``. Only a message from before the log gets here."""
        if int(message_id) in await asyncio.to_thread(older_store.purged, int(thread_id)):
            return None
        channel: Any = self._bot.get_partial_messageable(int(thread_id))
        try:
            message = await channel.fetch_message(int(message_id))
            files = older.files(message)
            if at < len(files):
                return await self._from_file(files[at])
            cards = older.cards(message) if message.author.id == self._bot.user.id else []
            return await self._from_card(next(iter(cards[at - len(files):]), None))
        except (discord.NotFound, discord.Forbidden):
            return None

    async def _from_file(self, file: Any) -> bytes | None:
        return await file.read() if file.size <= picture_store.MAX_BYTES else None

    async def _from_card(self, card: Any) -> bytes | None:
        url = card.image.url if card and card.image else None
        if not url or urlsplit(url).hostname not in _FILE_HOSTS or urlsplit(url).scheme != "https":
            return None
        return await self._bot.http.get_from_cdn(url)

    # --- voice ---

    async def _hear(self, clips: Sequence[Clip]) -> list[str]:
        """The words of every clip, or ``NotSent`` with what is wrong and where."""
        if not clips:
            return []
        if not self.hears:
            raise NotSent("unavailable", NO_VOICE)
        gate = asyncio.Semaphore(_HEAR_AT_ONCE)

        def name(place: int) -> str:
            return secret_door.clip_name(place, len(clips)).capitalize()

        async def one(place: int, clip: Clip) -> str:
            async with gate:
                try:
                    words = await audio.transcribe(
                        clip.audio, f"clip.{_ENDINGS[clip.kind]}",
                        content_type=clip.kind, timeout=HEAR_SECS)
                except Exception as exc:
                    log.warning("App: a voice clip could not be written out (%s)", type(exc).__name__)
                    raise NotSent("unavailable", f"{name(place)} could not be written out, so nothing was sent.") from None
            if not (words := (words or "").strip()):
                raise NotSent("bad_request", f"{name(place)} has no words in it, so nothing was sent.")
            return words

        tasks = [asyncio.create_task(one(place, clip)) for place, clip in enumerate(clips)]
        self._hearing.update(tasks)
        try:
            done, late = await asyncio.wait(
                tasks, timeout=HEAR_SECS, return_when=asyncio.FIRST_EXCEPTION)
            if self._stopping:
                raise NotSent("unavailable")
            for task in tasks:
                if task in done:
                    task.result()
            if late:
                first = name(min(tasks.index(task) for task in late))
                raise NotSent("unavailable", f"{first} took too long to write out, so nothing was sent.")
            return [task.result() for task in tasks]
        finally:
            for task in tasks:
                task.cancel()
                task.add_done_callback(_seen)
            self._hearing.difference_update(tasks)

    # --- a message ---

    async def _say(self, send: _Send, client_id: str, text: str, clips: Sequence[Clip],
                   files: Sequence[File]) -> State:
        async def hear_and_say() -> State:
            send.files = await _checked(files)
            # Not in the thread's turn yet: a long clip holds up nothing else.
            remarks = send.remarks.items if send.remarks else ()
            return await self._screen(send, client_id, [text, *(r.text for r in remarks if r.clip is None)],
                                      await self._hear(clips))

        return await self._freeing(client_id, hear_and_say())

    async def _screen(self, send: _Send, client_id: str, typed: list[str], heard: list[str]) -> State:
        """Everything from the secret door up to the started turn."""

        async def resume(door: secret_door.DoorResult) -> None:
            """The owner settled the hold. Runs in the task of their tap."""
            send.held, send.resumed = False, True
            send.task = asyncio.create_task(self._freeing(
                client_id, self._resumed(send, client_id, _after(door, send.remarks))))
            await asyncio.wait({send.task})
            if send.task.cancelled() or send.task.exception():
                await self._say_it_failed(send.thread_id)

        async with self._in_order(send.thread_id):
            channel = await self._channel(send.thread_id)
            try:
                door = await secret_door.screen_app(
                    self._bot, channel, OWNER, typed, heard, send.files, resume=resume,
                    on_drop=lambda: self._open.pop(client_id, None), app_id=client_id)
            except attachments.Unreadable as problem:
                raise NotSent("bad_request", f"{problem} Nothing was sent.".replace("**", "")) from None
            if door is None:
                # Settled before this line? Then the id is with ``resume``.
                send.held = not send.resumed
                return HELD
            return await self._send(send, client_id, channel, _after(door, send.remarks))

    async def _resumed(self, send: _Send, client_id: str, words: _Words) -> State:
        async with self._in_order(send.thread_id):
            return await self._send(send, client_id, await self._channel(send.thread_id), words)

    def _in_order(self, thread_id: str) -> asyncio.Lock:
        """One message at a time per thread: they arrive in Discord in the order
        they were sent, and the pieces of two long ones do not mix."""
        return self._order.setdefault(thread_id, asyncio.Lock())

    async def _send(self, send: _Send, client_id: str, channel: Any, words: _Words) -> State:
        """Copy it into Discord, store the id, start the turn. While Discord is away
        the log says what it still has to get (``late_copies``), and the turn starts."""
        if self._stopping:
            raise NotSent("unavailable")
        thread_id = send.thread_id
        names = [f"picture-{n}.{p.kind}" for n, p in enumerate(send.pictures, 1)]
        # Parked first: a full disk must stop the message and not only its pictures.
        prompt, paths = await _parked(words, names, send)
        uploads = [_Upload(name, p.data) for name, p in zip(names, send.pictures, strict=True)]
        not_here = []
        most = getattr(getattr(channel, "guild", None), "filesize_limit", None) or _DISCORD_FILE_BYTES
        for file in send.files:
            copy = app_files.for_discord(file, words.sanitized, words.consumed, most)
            if isinstance(copy, bytes):
                uploads.append(_Upload(file.filename, copy))
            else:
                not_here.append(f"{mirror.NOT_HERE}{file.filename}, {copy}.")
        names += [file.filename for file in send.files]
        kept = await picture_store.copies([(at, p.data) for at, p in enumerate(send.pictures)])
        try:
            if self._stopping:  # since the copies, which can take seconds
                raise NotSent("unavailable")
            message_ids, owed = await self._post(channel, words.text, uploads, not_here)
        except BaseException:
            attachments.unlink_image_paths(paths, site="app")
            await picture_store.forget(kept)
            raise
        # No await from the last post to the started turn.
        store = self._bot._store
        store.put_app_send(client_id, thread_id, message_ids)
        # The bot compares and does not take the app's word for it. Only a message of
        # nothing but words can be the suggested one.
        only_words = not (words.spoken or words.remarks or words.env_summary or send.note or names)
        how = suggest.answered(suggest.current(store, thread_id), words.typed if only_words else "",
                               began=send.suggested)
        source = suggest.SOURCE if how == "as_it_was" else "user_message"
        suggest.retire(store, thread_id)
        # Their own words only, like ``inbound.log_said`` has them.
        own = "\n\n".join(filter(None, (words.typed, *words.spoken)))
        event_log.record(
            "inbound", thread_id, "\n\n".join(filter(None, (own, *(r.words for r in words.remarks)))),
            actor=person(OWNER.is_owner), source=source,
            message_id=message_ids[0] if message_ids else None,
            data={"client_id": client_id, "message_ids": message_ids}
            | ({"late": True, "owed": owed, "not_here": not_here} if owed else {})
            | ({"voice": True} if words.spoken else {})
            | ({"attachments": names} if names else {})
            | ({"pictures": kept} if kept else {})
            | ({"env_summary": words.env_summary} if words.env_summary else {})
            | ({"suggested": how} if how else {})
            | ({"remarks": {"answer": send.remarks.answer, "text": own, "items": [
                {"piece": r.piece, "text": r.words} | ({"voice": True} if r.spoken else {})
                for r in words.remarks]}} if words.remarks else {}),
        )
        if owed:
            # It stands nowhere else yet, so a power cut must not take it either.
            event_log.on_disk(_ON_DISK_SECS)
            note_owed(thread_id)
        self._start_turn(self._run(send, client_id, channel, words, message_ids, not_here, prompt, paths, names, source))
        return SENT

    async def _post(self, channel: Any, text: str, uploads: Sequence[_Upload],
                    not_here: Sequence[str]) -> tuple[list[str], list[dict]]:
        """The Discord copy: all of it or none of it. What was added comes with the
        last words, and only a message without any words starts with it. The lines
        in ``not_here`` are about files that are not in it.

        Gives the ids, and the pieces that Discord gets later because it can't be
        reached. Half a copy stays there then, and the rest goes under it."""
        texts = mirror.copy_of(text, list(not_here), files=bool(uploads))
        packs = [[discord.File(io.BytesIO(u.data), u.name) for u in pack] for pack in pack_messages(uploads)]
        posts: list[tuple[str, list[discord.File]]] = [(piece, []) for piece in texts]
        if packs:
            posts[-1:] = [(texts[-1], packs[0]), *(("", pack) for pack in packs[1:])]
        posted: list[Any] = []
        owed: list[dict] = []
        # No waiting for its turn here: the session should start on it.
        later = event_log.active() and goes_later(str(channel.id))
        try:
            # The caller logs what they said once, as theirs.
            with event_log.covered():
                for piece, files in posts:
                    if not later:
                        try:
                            posted.append(await channel.send(
                                piece, silent=True,
                                allowed_mentions=discord.AllowedMentions.none(),
                                **({"files": files} if files else {}),
                            ))
                            continue
                        except DiscordAway:
                            if not event_log.active():
                                raise
                            later = True
                    owed.append({"content": piece}
                                | ({"not_here": [file.filename for file in files]} if files else {}))
            if not (posted or owed):
                raise ValueError("nothing to post")
        except BaseException:
            for message in posted:
                try:
                    await message.delete()
                except Exception as exc:
                    log.warning("App: half a message stayed in Discord (%s)", type(exc).__name__)
            raise
        return [str(message.id) for message in posted], owed

    async def _run(self, send: _Send, client_id: str, channel: Any, words: _Words,
                   message_ids: list[str], not_here: list[str], prompt: str, paths: list[str],
                   names: Sequence[str], source: str) -> None:
        lookup = self._bot._forums.thread_to_project(send.thread_id)
        if lookup is None:  # deleted while this was on its way
            raise LookupError("the thread is gone")
        try:
            await inbound.run_typed(self._bot, inbound.Said(
                channel=channel, user_id=self._bot._discord_user_id, user_name=self._owner_name(channel),
                access=OWNER, text=prompt, note=send.note, image_paths=paths,
                typed=words.typed, spoken=words.spoken, remarks=[r.words for r in words.remarks], message_id=next(iter(message_ids), None), logged=True,
                client_id=client_id, post_ids=message_ids, not_here=not_here, interrupt=send.interrupt, source=source,
                env_summary=words.env_summary,
                files=[{"name": name, "size": len(p.data), "kind": "picture"}
                       for name, p in zip(names, send.pictures)] + [f.said for f in send.files],
            ), *lookup)
        finally:
            # Not deleted here: a steered or later turn may still read them.
            if paths:
                self._bot._schedule_pending_image_sweep()

    # --- new words for one that waits ---

    async def change(self, thread_id: str, client_id: str, message: str, revision: int, text: str) -> State:
        """The message is kept back in the same step in which it is looked at, so it
        can't start with the old words while the door reads the new ones."""
        if (earlier := await self.earlier(thread_id, client_id)) is not None:
            return earlier
        quiet.note_owner_seen(self._bot._store)
        self._message(thread_id, "change", message)
        self._steered(thread_id, "change", message, steering.hold(message, revision))
        send = self._open[client_id] = _Send(thread_id)
        send.task = asyncio.create_task(self._change(send, client_id, message, text))
        send.task.add_done_callback(_seen)
        return await asyncio.shield(send.task)

    async def _change(self, send: _Send, client_id: str, message: str, text: str) -> State:
        async def resume(door: secret_door.DoorResult) -> None:
            send.held, send.resumed = False, True
            send.task = asyncio.create_task(self._freeing(
                client_id, self._change_to(send, client_id, message, _after(door).typed)))
            await asyncio.wait({send.task})
            if send.task.cancelled() or send.task.exception():
                await self._tell(send.thread_id, "The new words did not get in: that message was "
                                 "not waiting any more. Look at the session before you send it again.")

        def dropped() -> None:
            # Nobody said whether the new words may go, and the old ones are not what
            # they wanted any more. Neither goes.
            self._open.pop(client_id, None)
            answer = steering.take_back(message)
            if answer.done and answer.entry is not None:
                self._start_turn(self._never_changed(answer.entry))

        async def screen() -> State:
            try:
                door = await secret_door.screen_app(
                    self._bot, await self._channel(send.thread_id), OWNER, [text], [],
                    resume=resume, on_drop=dropped, app_id=client_id)
                if door is None:
                    send.held = not send.resumed
                    return HELD
                return await self._change_to(send, client_id, message, _after(door).typed)
            except Exception:
                steering.change(message, None)  # as it was, when it still waits for this
                raise

        return await self._freeing(client_id, screen())

    async def _change_to(self, send: _Send, client_id: str, message: str, words: str) -> State:
        plain = await inbound.with_tweets(words)
        tweets = plain.removesuffix(words)
        if self._stopping:
            raise NotSent("unavailable")
        with self._stored(client_id, send.thread_id):
            entry = self._steered(send.thread_id, "change", message, steering.change(message, words, tweets))
        self._start_turn(copies.changed(self._bot, entry, words, client_id))
        return SENT

    async def _never_changed(self, entry: pending.PendingPrompt) -> None:
        await self._cancelled(entry)
        await self._tell(entry.channel_id, "Nobody answered the question about the new words, "
                         "so that message is cancelled. Neither the old words nor the new ones were sent.")

    async def _say_it_failed(self, thread_id: str) -> None:
        await self._tell(
            thread_id, "I could not send that message to the session. Send it again from the app.")

    # --- a choice ---

    async def _pick(self, thread_id: str, button: str, instance_id: str,
                    offer: dict, idx: int, label: str) -> None:
        channel = await self._woken(thread_id)
        await choices._strip(self._bot.messenger, thread_id, offer.get("msg_id"))
        await inbound.run_choice(self._bot, inbound.Picked(
            channel=channel, channel_id=thread_id, user_id=self._bot._discord_user_id,
            user_name=self._owner_name(channel), access=OWNER, instance_id=instance_id,
            offer=offer, idx=idx, label=label,
            log_tap=lambda: self._log_tap(
                thread_id, button, label=label, message_id=offer.get("msg_id")),
        ))


def _after(door: secret_door.DoorResult, remarks: Remarks | None = None) -> _Words:
    """What the door let through, each part back in the place it came from."""
    typed, spoken = iter(door.typed), dict(door.transcripts)
    own = next(typed).strip()
    about = tuple(_Remark(r.piece, next(typed) if r.clip is None else spoken.pop(r.clip), r.clip is not None)
                  for r in (remarks.items if remarks else ()))
    return _Words(own, [spoken[k] for k in sorted(spoken)], door.env_summary, door.sanitized, door.consumed, about)


async def _checked(files: Sequence[File]) -> list[app_files.AppFile]:
    """Before anything is made or posted. Unpacking a Word file is not for the loop."""
    if not files:
        return []
    try:
        return await asyncio.to_thread(app_files.taken, files)
    except attachments.Unreadable as problem:
        raise NotSent("bad_request", f"{problem} Nothing was sent.") from None


async def _parked(words: _Words, names: Sequence[str], send: _Send) -> tuple[str, list[str]]:
    """The prompt with everything that was added, and where the session finds what
    it reads itself. All or nothing."""
    prompt, paths = await asyncio.to_thread(_park, words.prompt, names, send.pictures)
    try:
        for file in send.files:
            if file.id not in words.consumed:
                prompt, path = await attachments.take_in(
                    file, prompt, prefetched={}, sanitized=words.sanitized)
                paths += [path] if path else []
    except BaseException as exc:
        attachments.unlink_image_paths(paths, site="app")
        if isinstance(exc, attachments.Unreadable):
            raise NotSent("unavailable", f"{exc}".replace("**", "")) from None
        raise
    return prompt, paths


def _park(text: str, names: Sequence[str], pictures: Sequence[Picture]) -> tuple[str, list[str]]:
    """The prompt with where each picture is, and those paths. All or nothing."""
    paths: list[str] = []
    try:
        for name, picture in zip(names, pictures, strict=True):
            text, path = attachments.park_image(text, name, picture.data, f".{picture.kind}")
            paths.append(path)
    except BaseException:
        attachments.unlink_image_paths(paths, site="app")
        raise
    return text, paths
