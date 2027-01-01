"""One way in for what a person says or does to a session, wherever they did it.

Two doors lead here: a message, a tapped choice or a button in Discord, and the
same from the own app (bot/discord/app_inbox.py). Each door does what only it
can (screening an upload, deferring an interaction, mirroring words into the
thread) and then calls ``run_typed``, ``run_choice`` or ``run_action``.

Never copy one of these for a new door: add a field instead. A second front end
that copied the turn's setup went stale and was removed (35beac3), and what
drifts here is a session that is not bound, a guest that is not confined or a
turn that runs twice.
"""

from __future__ import annotations

import asyncio
import logging
import time as _time
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

import discord

from bot.engine import commands, owner_words, pending, steering
from bot.engine.cmd_state import _get_channel_lock
from bot.engine.directives import choices as choices_mod
from bot.platform.base import RequestContext
from bot.platform.recording import person, record_inbound, send_line
from bot.services.twitter import enrich_with_tweets
from bot.store import event_log

if TYPE_CHECKING:
    from bot.discord.access import AccessResult
    from bot.discord.bot import ClaudeBot
    from bot.discord.forums import ForumProject, ThreadInfo

log = logging.getLogger(__name__)


@dataclass
class Said:
    """What someone typed or spoke, after the secret door."""

    channel: Any  # the Discord channel or thread it belongs to
    user_id: int
    user_name: str
    access: AccessResult
    # What the session gets: their words, plus the door's line about a .env,
    # file contents and local paths.
    text: str
    # What the bot itself adds for the session, after their words. It is in the
    # prompt only: not in the log, the title or anything that counts as theirs.
    note: str = ""
    image_paths: list[str] = field(default_factory=list)
    # The Discord message was deleted, so history no longer ends with it.
    message_gone: bool = False

    # For the event log, which holds only their own words.
    typed: str = ""
    spoken: list[str] = field(default_factory=list)
    # What they said about pieces of an answer. The pieces stand in ``text`` only.
    remarks: list[str] = field(default_factory=list)
    message_id: str | None = None
    attachments: list[str] = field(default_factory=list)
    # The bot's own copies of the pictures among them, as the log names them.
    pictures: list[dict] = field(default_factory=list)
    env_summary: str = ""
    test_webhook: bool = False
    # Whoever calls has logged it already, so the turn must not log it again.
    logged: bool = False

    # For a message that has to wait: what the app calls it, where it stands in the
    # thread when the bot posted it, and its files (name, size, kind).
    client_id: str | None = None
    post_ids: list[str] = field(default_factory=list)
    files: list[dict] = field(default_factory=list)
    not_here: list[str] = field(default_factory=list)  # see ``pending.Own``
    # Stop what runs instead of waiting for it.
    interrupt: bool = False
    # The ``ctx.source``. Not theirs when they sent a suggested reply as it stood.
    source: str = "user_message"

    @property
    def channel_id(self) -> str:
        return str(self.channel.id)

    @property
    def words(self) -> str:
        """What they typed and spoke, and nothing else."""
        return "\n\n".join(filter(None, [self.typed, *self.spoken, *self.remarks]))

    @property
    def marked(self) -> str:
        """The same as it stands in ``text``: what was spoken is marked there."""
        return "\n\n".join(filter(None, [self.typed, *(f"[Voice message] {w}" for w in self.spoken)]))


def own_words(said: Said, prompt: str, tweets: str = "") -> pending.Own:
    """Their words apart from the rest of ``prompt``, for a message that waits."""
    # What the bot adds stands around the whole text, so look for that first.
    at, inside = prompt.rfind(said.text), said.text.find(said.marked)
    # Remarks stand between the pieces they are about, so no new words fit in their place.
    found, start = at >= 0 and inside >= 0 and not said.remarks, at + inside
    return pending.Own(
        words=said.words,
        marked=said.marked if said.spoken else "",
        before=prompt[:start] if found else "",
        tweets=tweets if found else "",
        after=prompt[start + len(said.marked):] if found else "",
        fixed=not found,
        attachments=list(said.files) or [{"name": name} for name in said.attachments],
        client_id=said.client_id,
        post_ids=list(said.post_ids) or [m for m in [said.message_id] if m],
        # Not there yet when Discord is away, and then the bot posts it later.
        posted_by_bot=bool(said.post_ids or said.client_id),
        not_here=list(said.not_here),
    )


def log_said(ctx: RequestContext, said: Said, *, ref: bool = False) -> None:
    """Their words in the event log. Never the reason a message is lost."""
    if said.logged:
        ctx.inbound_logged = True
        return
    try:
        data: dict = {}
        if said.attachments:
            data["attachments"] = list(said.attachments)
        if said.pictures:
            data["pictures"] = list(said.pictures)
        if said.spoken:
            data["voice"] = True
        if ref:
            data["ref"] = True
        if said.env_summary:
            data["env_summary"] = said.env_summary
        if said.test_webhook:
            # An armed test webhook passes as the owner and is not them.
            data["test_webhook"] = True
        record_inbound(ctx, said.words,
                       actor=person(ctx.is_owner), message_id=said.message_id, data=data)
        if said.message_id:
            owner_words.note_logged(str(ctx.channel_id), str(said.message_id))
    except Exception:
        event_log.warn("inbound", "could not record a message", exc_info=True)


async def with_tweets(text: str) -> str:
    """``text`` with the posts it links to written out, or as it was."""
    try:
        return await enrich_with_tweets(text)
    except Exception:
        log.warning("Tweet enrichment failed, continuing with original text", exc_info=True)
        return text


async def run_typed(bot: ClaudeBot, said: Said, proj: ForumProject, info: ThreadInfo) -> None:
    """Send someone's words to the session of a mapped thread, and wait for the
    whole turn. The caller has checked who they are and screened the text."""
    channel = said.channel
    channel_id = said.channel_id
    ch_name = getattr(channel, "name", channel_id)
    text = said.text

    # Posting in a hidden repo's thread is work in that
    # repo: same rule as starting a run in one.
    try:
        await bot._forums.wake_repo_if_dormant(
            proj.repo_name, notify_channel_id=channel_id)
    except Exception:
        log.debug("Wake-on-work check failed for %s",
                  proj.repo_name, exc_info=True)
    bot._track_thread_user(info, said.user_id)
    session_id = info.session_id or None
    repo_name = proj.repo_name if proj.repo_name != "_default" else None
    origin = info.origin

    if session_id and origin == "cli":
        log.info("Thread %s resuming CLI session %s, transitioning to bot ownership",
                 ch_name, session_id[:12])
        info.origin = "bot"
        bot._forums.save_forum_map()

    was_pending = not session_id

    # Inject pending /ref context (wall-clock TTL, survives reboot)
    ref = bot._pending_refs.pop(channel_id, None)
    ref_used = False
    if ref:
        ref_text, ref_time = ref
        if (_time.time() - ref_time) < bot._PENDING_REFS_TTL_SECONDS:
            text = f"{ref_text}\n\n{text}"
            ref_used = True
            log.info("Injected /ref context into prompt in thread %s", ch_name)
        bot._save_pending_refs()

    bot._cancel_sleep(channel_id)
    # Backgrounded, never awaited: dropping the 💤 is a
    # thread *name* edit, and thread names carry a
    # 2-per-10-min limit.  discord.py answers a 429 by
    # sleeping the caller for the full Retry-After (seen
    # at 127s on 2026-09-14), so awaiting it parked the
    # whole message before `on_text` ever dispatched the
    # query: no reply, no typing, nothing.  The user
    # re-sends, that second task skips the edit (the
    # `_name_editing` guard is already held) and answers
    # immediately, and then the first task wakes up and
    # answers too.  That is the double reply.  Every other
    # caller of this already backgrounds it; this was the
    # one that did not.  Cosmetic work must never gate the
    # turn.
    asyncio.create_task(bot._clear_thread_sleeping(channel))
    asyncio.create_task(bot._set_thread_active_tag(channel, True))
    asyncio.create_task(bot._refresh_dashboard())
    ctx = bot._ctx(channel_id, session_id=session_id,
                   repo_name=repo_name, thread_info=info,
                   access_result=said.access,
                   source=said.source)
    ctx.user_id = str(said.user_id)
    ctx.user_name = said.user_name
    ctx.pending_image_paths = list(said.image_paths)
    ctx.has_note = bool(said.note or said.remarks)
    bot._forums.attach_session_callbacks(ctx, info, channel_id)
    log_said(ctx, said, ref=ref_used)
    user_text = text  # preserve before tweet enrichment for title/topic
    if said.message_gone:
        bot._forums.current_message_gone.add(channel_id)
    try:
        plain, text = text, await with_tweets(text)
        tweets = text.removesuffix(plain)
        if said.note:
            text = f"{text}\n\n{said.note}"
        ctx.own, ctx.interrupt_now = own_words(said, text, tweets), said.interrupt
        await commands.on_text(ctx, text)
    finally:
        bot._forums.current_message_gone.discard(channel_id)
        if was_pending:
            await bot._forums.finalize_pending_thread(channel_id, channel, user_text)
        if not info._title_generated:
            summary = bot._forums.get_latest_summary(channel_id)
            asyncio.create_task(bot._generate_smart_title(channel, user_text, summary))
        await bot._after_turn(ctx, channel_id)


@dataclass
class Picked:
    """A tapped choice whose offer the caller has already claimed."""

    channel: Any
    channel_id: str
    user_id: int
    user_name: str
    access: AccessResult
    instance_id: str
    offer: dict
    idx: int
    label: str
    # Writes the tap event. Called once, before anything else the tap leads to.
    log_tap: Callable[[], None]


async def run_choice(bot: ClaudeBot, picked: Picked) -> None:
    """Send a claimed choice as the picker's next message, and wait for the
    whole turn. It goes through ``commands.on_text`` like typed text."""
    channel, channel_id = picked.channel, picked.channel_id
    offer, idx, label = picked.offer, picked.idx, picked.label
    choices_mod.record(
        "tapped", channel_id=channel_id, instance_id=picked.instance_id,
        repo=offer.get("repo"), index=idx,
        seconds=choices_mod._age(offer),
    )
    picked.log_tap()  # before the line it causes
    name = discord.utils.escape_mentions(discord.utils.escape_markdown(picked.user_name))
    shown = discord.utils.escape_mentions(discord.utils.escape_markdown(label))
    try:
        await send_line(
            channel, f"{name} picked: **{shown}**", silent=True, repeats="tap",
            allowed_mentions=discord.AllowedMentions.none(),
        )
    except Exception:
        log.debug("Could not post the picked line", exc_info=True)

    lookup = bot._forums.thread_to_project(channel_id)
    t_info = lookup[1] if lookup else None
    repo_name = None
    if lookup and lookup[0].repo_name != "_default":
        repo_name = lookup[0].repo_name
    if t_info is not None:
        bot._track_thread_user(t_info, picked.user_id)
    ctx = bot._ctx(
        channel_id, session_id=t_info.session_id if t_info else None,
        repo_name=repo_name, thread_info=t_info, access_result=picked.access,
        source="choice_tap",
    )
    ctx.user_id = str(picked.user_id)
    ctx.user_name = picked.user_name
    ctx.inbound_logged = True  # the tap is what started this turn
    if t_info is not None:
        bot._forums.attach_session_callbacks(ctx, t_info, channel_id)
    bot._cancel_sleep(channel_id)
    asyncio.create_task(bot._clear_thread_sleeping(channel))
    asyncio.create_task(bot._set_thread_active_tag(channel, True))
    asyncio.create_task(bot._refresh_dashboard())
    ctx.own = pending.Own(words=label)
    try:
        await commands.on_text(ctx, choices_mod.tap_text(offer, idx, label))
    finally:
        await bot._after_turn(ctx, channel_id)


@dataclass
class Pressed:
    """A button. ``run_action`` is for one that acts on something the bot already
    has: merge, discard, kill, a log, a mode. One that starts a session goes
    through ``run_starting_action``, which has the usage gate and the channel's
    lock."""

    channel_id: str
    user_id: int
    user_name: str
    access: AccessResult
    action: str
    instance_id: str
    # The message the button is on. The outcome is written there, and it is what
    # tells an end card from an ordinary one.
    source_msg_id: str | None
    # When they tapped, when that is not now.
    at: float | None = None


async def run_action(bot: ClaudeBot, pressed: Pressed) -> bool | None:
    """Do what a button says, and wait until it is done. False only for a close
    that did not get through."""
    channel_id, action = pressed.channel_id, pressed.action
    lookup = bot._forums.thread_to_project(channel_id)
    t_info = lookup[1] if lookup else None
    ctx = bot._ctx(channel_id, session_id=t_info.session_id if t_info else None,
                   thread_info=t_info, access_result=pressed.access, by_person=True)
    ctx.user_id = str(pressed.user_id)
    ctx.user_name = pressed.user_name
    ctx.tapped_at = pressed.at
    if t_info:
        bot._forums.attach_session_callbacks(ctx, t_info, channel_id)
    try:
        return await commands.handle_callback(ctx, action, pressed.instance_id, pressed.source_msg_id)
    finally:
        bot._forums.persist_ctx_settings(ctx)
        if action.startswith("mode_"):
            asyncio.create_task(bot._refresh_dashboard())
            # Refresh forum tag immediately so the mode tag matches the
            # toggle without waiting for the next run to finish.
            asyncio.create_task(bot._try_apply_tags_after_run(channel_id))


async def run_starting_action(bot: ClaudeBot, pressed: Pressed, channel: Any) -> None:
    """Do what a button that starts a session says (plan, build, retry, continue),
    and wait for the whole turn, or ask first when the usage gate wants to."""
    channel_id, action = pressed.channel_id, pressed.action
    instance_id, source_msg_id = pressed.instance_id, pressed.source_msg_id
    lookup = bot._forums.thread_to_project(channel_id)
    t_info = lookup[1] if lookup else None
    # Before the gate, which wants to know whose start it is.
    ctx = bot._ctx(channel_id, session_id=t_info.session_id if t_info else None,
                   thread_info=t_info, access_result=pressed.access, by_person=True)
    ctx.user_id = str(pressed.user_id)
    ctx.user_name = pressed.user_name

    # The gate is skipped while something runs in the channel: the queued card
    # (Steer, Cancel) owns that case, and the gate would hide it.
    if not _get_channel_lock(channel_id).locked() and await bot._offer_usage_limit_choice_for_callback(
        ctx, action, instance_id, source_msg_id,
    ):
        return

    # The thread looks active only once it is certain that something will run.
    bot._cancel_sleep(channel_id)
    asyncio.create_task(bot._clear_thread_sleeping(channel))
    asyncio.create_task(bot._set_thread_active_tag(channel, True))
    asyncio.create_task(bot._refresh_dashboard())
    if t_info:
        bot._forums.attach_session_callbacks(ctx, t_info, channel_id)

    # The lock keeps two starts in one thread apart, as ``_run_query`` does for
    # typed text. A tap during a run gets a queued card with Steer and Cancel, and
    # carries the callback's own arguments. Nothing is posted when the lock is free.
    async with steering.turn(
        ctx, callback_action=action, callback_instance_id=instance_id,
        callback_source_msg_id=source_msg_id,
    ) as turn:
        if not turn.runs:
            return
        try:
            await commands.handle_callback(ctx, action, instance_id, source_msg_id)
        finally:
            await bot._after_turn(ctx, channel_id, pending_thread=True)
