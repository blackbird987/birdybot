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

A merge, a discard and a stop (``act``) are what the buttons in Discord do, through
``inbound.run_action``. Which instance they are for is worked out again here, on
the loop: what the app showed can be a minute old.

Up to step 3 a failure leaves nothing behind: posts are taken back, a thread that
was made for it is removed, and the id is free again. Text is never written to
the bot's log here, not even with an error.
"""

from __future__ import annotations

import asyncio
import io
import logging
import time
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any
from urllib.parse import urlsplit

import discord

from bot import config
from bot.app_server import capture, resting
from bot.app_server.events import PictureRef
from bot.app_server.inbox import (
    ACTIONS, HEAR_SECS, HELD, NO_VOICE, SENT, Action, Clip, NotSent, Picture, Settings, Start, State,
)
from bot.app_server.model import INBOX_FOR
from bot.discord import attachments, inbound, mirror, secret_door
from bot.discord.access import AccessResult
from bot.engine import live_state, quiet, recap, snooze, waiting
from bot.engine.branch_actions import announce_branch_action, branches_in_flight
from bot.engine.chain_git import BranchOffer, branch_offer
from bot.engine.directives import choices
from bot.engine.images import pack_messages
from bot.platform.recording import person, send_line
from bot.services import audio
from bot.store import event_log, picture_store

if TYPE_CHECKING:
    from bot.discord.bot import ClaudeBot

log = logging.getLogger(__name__)

# How long ``stop`` waits for a turn that was just started to reach the restart
# queue. One that is really running is the drain's business.
_SETTLE_SECS = 2.0
# A message with pictures is given longer to go up. Cut off half way it can be in
# Discord all the same with nothing here that says so, and then the next try from
# the phone posts it a second time.
_UPLOAD_SECS = 12.0
_JUST_STARTED_SECS = 15.0

# How many clips of one message are written out at the same time.
_HEAR_AT_ONCE = 3
# The speech service goes by the ending of the name. Made here and not by the phone.
_ENDINGS = {"audio/webm": "webm", "audio/ogg": "ogg", "audio/mp4": "m4a"}

# Where Discord keeps files. An address out of a message goes nowhere else.
_FILE_HOSTS = frozenset({"cdn.discordapp.com", "media.discordapp.net"})

OWNER = AccessResult(allowed=True, is_owner=True)


class _AnyBranch(waiting.GitReader):
    """Git may not run on the loop. A branch that might ask counts as asking."""

    def branch_exists(self, *_: str) -> bool:
        return True

    def is_ancestor(self, *_: str) -> bool:
        return False

    def ahead(self, *_: str) -> int:
        return 1


_ANY_BRANCH = _AnyBranch()

# What each one is called on a button in Discord.
_BUTTONS: dict[Action, str] = {"merge": "merge", "discard": "discard", "stop": "kill"}
_STALE_BRANCH = "This branch can't be merged or discarded right now. Nothing was done."
_STALE_RUN = "That run is already over. Nothing was stopped."


@dataclass(frozen=True)
class _Words:
    """What the owner wrote and said, after the secret door."""

    typed: str = field(repr=False)
    spoken: list[str] = field(default_factory=list, repr=False)

    @property
    def text(self) -> str:
        """For the session and for Discord, the way a voice note there reads."""
        return "\n\n".join(filter(None, (self.typed, *(f"[Voice message] {w}" for w in self.spoken))))


@dataclass
class _Send:
    """One id between its first request and the store."""

    thread_id: str   # empty while the thread of a new session is being made
    repo: str | None = None   # only for a new session
    note: str = ""
    # Here and not on disk: a message on hold that is dropped takes them along.
    pictures: Sequence[Picture] = field(default=(), repr=False)
    task: asyncio.Task | None = None
    held: bool = False
    # The owner answered the hold, maybe before ``say`` heard it was opened.
    resumed: bool = False


class AppInbox:
    """Lives on the bot's event loop, like everything it touches."""

    def __init__(self, bot: ClaudeBot) -> None:
        self._bot = bot
        self._open: dict[str, _Send] = {}
        self._order: dict[str, asyncio.Lock] = {}
        self._turns: dict[asyncio.Task, float] = {}
        self._hearing: set[asyncio.Task] = set()
        self._stopping = False

    # --- what the server calls ---

    @property
    def hears(self) -> bool:
        return bool(config.OPENAI_API_KEY)

    async def earlier(self, thread_id: str, client_id: str) -> State | None:
        self._check(thread_id)
        if (earlier := self._earlier(thread_id, client_id)) is not None:
            return earlier
        send = self._open.get(client_id)
        return await asyncio.shield(send.task) if send else None

    async def say(self, thread_id: str, client_id: str, text: str, clips: Sequence[Clip] = (),
                  pictures: Sequence[Picture] = ()) -> State:
        # No suspension when that is None, so nobody else can take the id.
        if (earlier := await self.earlier(thread_id, client_id)) is not None:
            return earlier
        quiet.note_owner_seen(self._bot._store)
        send = self._open[client_id] = _Send(thread_id, pictures=pictures)
        send.task = asyncio.create_task(self._say(send, client_id, text, clips))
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

    async def act(self, thread_id: str, client_id: str, action: Action, instance_id: str) -> State:
        """No await up to the store, for the same reason as in ``pick``."""
        self._check(thread_id)
        if (earlier := self._earlier(thread_id, client_id)) is not None:
            return earlier
        if client_id in self._open:
            raise NotSent("bad_request", "That id is taken.")
        if action not in ACTIONS:
            raise NotSent("bad_request", "That is not something this session takes.")
        store = self._bot._store
        quiet.note_owner_seen(store)
        message_id, target = None, None
        if action == "stop":
            fits = self._runs_here(thread_id, instance_id)
        else:
            offer = self._branch_offer(thread_id)
            fits = offer is not None and not offer.busy and offer.inst.id == instance_id
            if fits:
                target = offer.inst
                message_id = recap.branch_message_id(
                    store, thread_id, target, self._bot.messenger.platform_name)
        if not fits:
            self._log_tap(thread_id, f"{_BUTTONS[action]}:{instance_id}", stale=True)
            raise NotSent("stale", _STALE_RUN if action == "stop" else _STALE_BRANCH)
        store.put_app_send(client_id, thread_id, [])
        task = self._start_turn(self._act(thread_id, action, instance_id, message_id))
        if target:
            # Only now: a claim with no task to end it would hold the branch
            # until a restart.
            over = announce_branch_action(target)
            task.add_done_callback(lambda _: over())
        return SENT

    async def snooze(self, thread_id: str, client_id: str, until: float | None) -> State:
        """Not a message: nothing is posted, and it does not count as a word of
        the owner in the thread, which would end the snooze it sets."""
        self._check(thread_id)
        if (earlier := self._earlier(thread_id, client_id)) is not None:
            return earlier
        if client_id in self._open:
            raise NotSent("bad_request", "That id is taken.")
        now = time.time()
        if until is not None:
            if not now < until <= now + snooze.MAX_DAYS * 86_400:
                raise NotSent("bad_request", f"Pick a time that is still to come, at most {snooze.MAX_DAYS} days away.")
            if any(self._runs_here(thread_id, i) for i in self._bot._runner.tracked_ids):
                raise NotSent("stale", "This session is working, so there is nothing to put off yet.")
            if self._only_rests(thread_id, now):
                raise NotSent("stale", "This session goes on by itself, so there is nothing to put off.")
        store = self._bot._store
        quiet.note_owner_seen(store)
        if until is None:
            snooze.take_back(store, thread_id, now=now)
        else:
            snooze.put_off(store, thread_id, until, now=now)
        store.put_app_send(client_id, thread_id, [])
        waiting.notify_changed()
        return SENT

    async def change_settings(self, thread_id: str, client_id: str, chosen: Settings) -> State:
        """Like ``snooze``: nothing is posted. The mode shows in the thread's tag."""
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
            return record["thread_id"]
        send = self._open.get(client_id)
        return send.thread_id if send else None

    async def stop(self) -> None:
        """Take nothing new. A message that is posted gets stored, and a turn
        that was just started gets the time to reach the restart queue."""
        self._stopping = True
        # Nothing of these is posted yet, and one can take minutes.
        for task in self._hearing:
            task.cancel()
        if going := [s for s in self._open.values() if s.task and not s.task.done()]:
            await asyncio.wait(
                [s.task for s in going],
                timeout=_UPLOAD_SECS if any(s.pictures for s in going) else _SETTLE_SECS)
        now = asyncio.get_running_loop().time()
        fresh = [t for t, at in self._turns.items() if now - at < _JUST_STARTED_SECS]
        if fresh:
            await asyncio.wait(fresh, timeout=_SETTLE_SECS)

    # --- the checks both share ---

    def _check_ready(self) -> None:
        # No owner id means the bot cannot tell whose words these would be.
        if self._stopping or not self._bot.is_ready() or self._bot._discord_user_id is None:
            raise NotSent("unavailable")

    def _check(self, thread_id: str) -> None:
        self._check_ready()
        bot = self._bot
        forums = bot._forums
        lookup = forums.thread_to_project(thread_id)
        # Only a thread with a session behind it. A known one, so a number.
        if (
            lookup is None
            or thread_id in lookup[0].post_ids
            or thread_id in forums.user_control_thread_ids
            or int(thread_id) in forums.archive_channel_ids
            or int(thread_id) == bot._lobby_channel_id
        ):
            raise NotSent("not_found")

    def _earlier(self, thread_id: str, client_id: str) -> State | None:
        """The answer this id already got, if it got one."""
        record = self._bot._store.get_app_send(client_id)
        send = self._open.get(client_id)
        theirs = record["thread_id"] if record else send.thread_id if send else thread_id
        if theirs != thread_id:
            raise NotSent("bad_request", "That id belongs to another session.")
        if record:
            return SENT
        return HELD if send and send.held else None

    def _look(self, now: float) -> capture.Capture:
        """What the app is shown, as it is this moment."""
        bot = self._bot
        return capture.take(store=bot._store, runner=bot._runner,
                            forum_projects=bot._forums.forum_projects, now=now)

    def _only_rests(self, thread_id: str, now: float) -> bool:
        """It starts by itself later, and nothing in it asks for the owner."""
        cap = self._look(now)
        rests = resting.sort_out(cap)
        if thread_id in rests.starts:
            return True
        return thread_id in rests.waits and not any(
            item.thread_id == thread_id for item in waiting.collect(
                self._bot._store, cap.threads, now=now, git=_ANY_BRANCH, also=rests.asks, inbox_for=INBOX_FOR))

    # --- a new session ---

    async def _begin(self, send: _Send, client_id: str, find: Callable[[], Awaitable[Start]]) -> State:
        async def open_and_say() -> State:
            start = await find()
            send.note, send.pictures = start.note, start.pictures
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
            return await self._screen(send, client_id, start.text, heard)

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

    # --- a picture from before the bot kept its own ---

    async def picture(self, thread_id: str, ref: PictureRef) -> bytes | None:
        """See ``Inbox``. Only a message the log knows in that thread gets here."""
        channel: Any = self._bot.get_partial_messageable(int(thread_id))
        # The place counts through all messages the event went out as.
        place = ref.at
        for message_id in ref.message_ids:
            try:
                message = await channel.fetch_message(int(message_id))
                if ref.on_a_card:
                    return await self._from_card(message)
                files = [a for a in message.attachments if a.filename]
                if place < len(files):
                    file = files[place]
                    return await file.read() if file.size <= picture_store.MAX_BYTES else None
                place -= len(files)
            except (discord.NotFound, discord.Forbidden):
                return None
        return None

    async def _from_card(self, message: Any) -> bytes | None:
        url = next((e.image.url for e in message.embeds if e.image and e.image.url), None)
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

    async def _say(self, send: _Send, client_id: str, text: str, clips: Sequence[Clip]) -> State:
        async def hear_and_say() -> State:
            # Not in the thread's turn yet: a long clip holds up nothing else.
            return await self._screen(send, client_id, text, await self._hear(clips))

        return await self._freeing(client_id, hear_and_say())

    async def _screen(self, send: _Send, client_id: str, text: str, heard: list[str]) -> State:
        """Everything from the secret door up to the started turn."""

        async def resume(door: secret_door.DoorResult) -> None:
            """The owner settled the hold. Runs in the task of their tap."""
            send.held, send.resumed = False, True
            send.task = asyncio.create_task(self._freeing(
                client_id, self._resumed(send, client_id, _after(door))))
            await asyncio.wait({send.task})
            if send.task.cancelled() or send.task.exception():
                await self._say_it_failed(send.thread_id)

        async with self._in_order(send.thread_id):
            channel = await self._channel(send.thread_id)
            door = await secret_door.screen_app(
                self._bot, channel, OWNER, text, heard, resume=resume,
                on_drop=lambda: self._open.pop(client_id, None))
            if door is None:
                # Settled before this line? Then the id is with ``resume``.
                send.held = not send.resumed
                return HELD
            return await self._send(send, client_id, channel, _after(door))

    async def _resumed(self, send: _Send, client_id: str, words: _Words) -> State:
        async with self._in_order(send.thread_id):
            return await self._send(send, client_id, await self._channel(send.thread_id), words)

    async def _freeing(self, client_id: str, work: Awaitable[State]) -> State:
        """Do ``work`` and let go of the id, unless it is now on hold. Whatever
        went wrong becomes a ``NotSent``."""
        state: State | None = None
        try:
            state = await work
            return state
        except NotSent:
            raise
        except Exception as exc:
            # The type and not the traceback: that could quote the message.
            log.warning("App: a message could not be sent (%s)", type(exc).__name__)
            raise NotSent("unavailable") from None
        finally:
            if state != HELD:
                self._open.pop(client_id, None)

    def _in_order(self, thread_id: str) -> asyncio.Lock:
        """One message at a time per thread: they arrive in Discord in the order
        they were sent, and the pieces of two long ones do not mix."""
        return self._order.setdefault(thread_id, asyncio.Lock())

    async def _channel(self, thread_id: str) -> Any:
        found = self._bot.get_channel(int(thread_id))
        return found or await self._bot.fetch_channel(int(thread_id))

    async def _send(self, send: _Send, client_id: str, channel: Any, words: _Words) -> State:
        """Copy it into Discord, store the id, start the turn."""
        if self._stopping:
            raise NotSent("unavailable")
        thread_id = send.thread_id
        names = [f"picture-{n}.{p.kind}" for n, p in enumerate(send.pictures, 1)]
        # Parked first: a full disk must stop the message and not only its pictures.
        prompt, paths = await asyncio.to_thread(_park, words.text, names, send.pictures)
        kept = await picture_store.copies([(at, p.data) for at, p in enumerate(send.pictures)])
        try:
            if self._stopping:  # since the copies, which can take seconds
                raise NotSent("unavailable")
            message_ids = await self._post(channel, words.text, names, send.pictures)
        except BaseException:
            attachments.unlink_image_paths(paths, site="app")
            await picture_store.forget(kept)
            raise
        # No await from the last post to the started turn.
        self._bot._store.put_app_send(client_id, thread_id, message_ids)
        # Their own words only, like ``inbound.log_said`` has them.
        event_log.record(
            "inbound", thread_id, "\n\n".join(filter(None, (words.typed, *words.spoken))),
            actor=person(OWNER.is_owner), source="user_message", message_id=message_ids[0],
            data={"client_id": client_id, "message_ids": message_ids}
            | ({"voice": True} if words.spoken else {})
            | ({"attachments": names} if names else {})
            | ({"pictures": kept} if kept else {}),
        )
        self._start_turn(self._run(thread_id, channel, words, send.note, message_ids[0], prompt, paths))
        return SENT

    async def _post(self, channel: Any, text: str, names: Sequence[str],
                    pictures: Sequence[Picture]) -> list[str]:
        """The Discord copy: all of it or none of it. The pictures come with the
        last words, and only a message without any words starts with one."""
        texts = mirror.pieces(text) or ([mirror.MARKER] if pictures else [])
        name = iter(names)
        packs = [[discord.File(io.BytesIO(p.data), next(name)) for p in pack]
                 for pack in pack_messages(pictures)]
        posts: list[tuple[str, list[discord.File]]] = [(piece, []) for piece in texts]
        if packs:
            posts[-1:] = [(texts[-1], packs[0]), *(("", pack) for pack in packs[1:])]
        posted: list[Any] = []
        try:
            # The caller logs what they said once, as theirs.
            with event_log.covered():
                for piece, files in posts:
                    posted.append(await channel.send(
                        piece, silent=True,
                        allowed_mentions=discord.AllowedMentions.none(),
                        **({"files": files} if files else {}),
                    ))
            if not posted:
                raise ValueError("nothing to post")
        except BaseException:
            for message in posted:
                try:
                    await message.delete()
                except Exception as exc:
                    log.warning("App: half a message stayed in Discord (%s)", type(exc).__name__)
            raise
        return [str(message.id) for message in posted]

    async def _run(self, thread_id: str, channel: Any, words: _Words, note: str, message_id: str,
                   prompt: str, paths: list[str]) -> None:
        lookup = self._bot._forums.thread_to_project(thread_id)
        if lookup is None:  # deleted while this was on its way
            raise LookupError("the thread is gone")
        try:
            await inbound.run_typed(self._bot, inbound.Said(
                channel=channel, user_id=self._bot._discord_user_id, user_name=self._owner_name(channel),
                access=OWNER, text=prompt, note=note, image_paths=paths,
                typed=words.typed, spoken=words.spoken, message_id=message_id, logged=True,
            ), *lookup)
        finally:
            # Not deleted here: a steered or later turn may still read them.
            if paths:
                self._bot._schedule_pending_image_sweep()

    async def _say_it_failed(self, thread_id: str) -> None:
        await self._tell(
            thread_id, "I could not send that message to the session. Send it again from the app.")

    async def _tell(self, thread_id: str, text: str) -> None:
        """The app has its answer already, so this one is told in the thread."""
        try:
            await self._bot.messenger.send_text(thread_id, text)
        except Exception as exc:
            log.warning("App: could not report a failure (%s)", type(exc).__name__)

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

    async def _woken(self, thread_id: str) -> Any:
        """The thread of a tap, open. The tap is already claimed, so from here it
        goes on whatever Discord says."""
        channel: Any = self._bot.get_partial_messageable(int(thread_id))
        try:
            channel = await self._channel(thread_id)
            # An archived thread refuses every edit, the button row's included.
            if getattr(channel, "archived", False):
                await channel.edit(archived=False)
        except Exception as exc:
            log.warning("App: a tapped thread could not be opened (%s)", type(exc).__name__)
        return channel

    # --- merge, discard and stop ---

    def _branch_offer(self, thread_id: str) -> BranchOffer | None:
        """What the server offers for this thread, asked of the bot itself. Only
        the commits are not counted again: that is a git process, and a merge
        of a branch without any does nothing."""
        store = self._bot._store
        lookup = self._bot._forums.thread_to_project(thread_id)
        return branch_offer(
            lookup[1].session_id if lookup else None,
            instances=store.list_instances(all_=True),
            chained=store.get_all_autopilot_chains().keys(),
            running=self._bot._runner.tracked_ids,
            pending=store.list_pending_merges().keys(),
            card_instance=recap.card_instance_id(store.get_recap(thread_id)),
            in_flight=branches_in_flight(), ahead=lambda *_: 1,
        )

    def _runs_here(self, thread_id: str, instance_id: str) -> bool:
        """Whether this run goes on, in this thread. By thread first: the merge
        resolver works here in a session of its own."""
        runner = self._bot._runner
        if instance_id not in runner.tracked_ids:
            return False
        for entry in live_state.snapshot(runner):
            if entry.instance_id == instance_id:
                return entry.thread_id == thread_id
        inst = self._bot._store.get_instance(instance_id)
        lookup = self._bot._forums.thread_to_project(thread_id)
        return bool(inst and lookup and inst.session_id and inst.session_id == lookup[1].session_id)

    async def _act(self, thread_id: str, action: Action, instance_id: str,
                   message_id: str | None) -> None:
        channel, button = await self._woken(thread_id), _BUTTONS[action]
        self._log_tap(thread_id, f"{button}:{instance_id}", message_id=message_id)
        try:
            await inbound.run_action(self._bot, inbound.Pressed(
                channel_id=thread_id, user_id=self._bot._discord_user_id,
                user_name=self._owner_name(channel), access=OWNER, action=button,
                instance_id=instance_id, source_msg_id=message_id,
            ))
        except Exception:
            # The app was told it is on its way. Say here that it went wrong.
            await self._tell(thread_id, f"Something went wrong with that {action} from the app. "
                             "Look at the session before you try it again.")
            raise

    def _log_tap(self, thread_id: str, button: str, *, label: str | None = None,
                 message_id: str | None = None, stale: bool = False) -> None:
        data: dict = {"callback": button}
        if label:
            data["label"] = label
        if stale:
            data["stale"] = True
        event_log.record("tap", thread_id, actor=person(True), message_id=message_id, data=data)

    # --- the turn ---

    def _owner_name(self, channel: Any) -> str:
        user_id = self._bot._discord_user_id
        guild = getattr(channel, "guild", None)
        user = (guild.get_member(user_id) if guild else None) or self._bot.get_user(user_id)
        return user.display_name if user else "Owner"

    def _start_turn(self, coro) -> asyncio.Task:
        """Apart from the request: a turn takes as long as it takes."""
        task = asyncio.create_task(coro)
        self._turns[task] = asyncio.get_running_loop().time()
        task.add_done_callback(self._turn_ended)
        return task

    def _turn_ended(self, task: asyncio.Task) -> None:
        self._turns.pop(task, None)
        if not task.cancelled() and (exc := task.exception()):
            log.error("App: a turn started from the app failed (%s)", type(exc).__name__)


def _after(door: secret_door.DoorResult) -> _Words:
    return _Words((door.text or "").strip(), [door.transcripts[k] for k in sorted(door.transcripts)])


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


def _seen(task: asyncio.Task) -> None:
    """Read a failure nobody waited for: the phone hung up."""
    if not task.cancelled():
        task.exception()
