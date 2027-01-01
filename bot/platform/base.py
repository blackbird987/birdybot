"""Messenger protocol, ButtonSpec, MessageHandle, RequestContext, NotificationService."""

from __future__ import annotations

import asyncio
import contextlib
import logging
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field, replace
from typing import TYPE_CHECKING, Any, Protocol, runtime_checkable

from bot.platform.modes import cap_mode

if TYPE_CHECKING:
    from bot.claude.runner import ClaudeRunner
    from bot.store.file_store import Kept
    from bot.store.state import StateStore

log = logging.getLogger(__name__)


@dataclass
class ButtonSpec:
    """Platform-agnostic button definition."""
    label: str
    callback_data: str


@dataclass
class MessageHandle:
    """Opaque handle for a thinking/progress message.

    Each platform stores whatever it needs to edit the message later.
    The engine never inspects internals — just passes it to edit_thinking.
    """
    platform: str
    _data: dict = field(default_factory=dict)

    def get(self, key: str, default=None):
        return self._data.get(key, default)


@dataclass
class CardSpec:
    """A platform-neutral summary card. The end card (bot/engine/recap.py)
    is the one user: a title, short named fields, a footer and one optional
    picture, all inside Discord's embed limits by construction."""
    title: str
    description: str = ""
    fields: list[tuple[str, str]] = field(default_factory=list)
    color: str = "green"  # green | gold | blurple | red
    footer: str = ""
    image_path: str | None = None
    image_field: str | None = None  # name of the field about the picture

    def without_image(self) -> CardSpec:
        """The same card where its picture cannot be shown. The field about the
        picture goes with it: there would be nothing to look at."""
        return replace(self, image_path=None, fields=[
            f for f in self.fields if f[0] != self.image_field])

    def as_text(self) -> str:
        """The card as plain markdown, for a messenger with no cards. Text
        carries no picture."""
        parts = [f"**{self.title}**"] if self.title else []
        if self.description:
            parts.append(self.description)
        for name, value in self.without_image().fields:
            if value:
                parts.append(f"**{name}**\n{value}")
        if self.footer:
            parts.append(self.footer)
        return "\n\n".join(parts)


@dataclass(frozen=True)
class PageSpec:
    """A page a session made (bot/engine/pages.py). The page itself is the bot's
    own copy and nothing else: a messenger says that it is there, and never gets
    to see what is in it."""
    title: str
    name: str
    size: int
    copy: Kept
    scripts: bool = False
    picture_path: str | None = None


@dataclass
class SpawnArgs:
    """Inputs for ctx.spawn_session — the [BOT_CMD: /spawn] dispatch contract.

    The engine fills this in after parsing the directive; the platform
    callback owns thread creation, ctx construction, and prompt dispatch.
    """
    repo: str
    title: str
    prompt: str
    mode: str = "build"
    effort: str | None = None
    parent_depth: int = 0


@dataclass
class SpawnResult:
    """Outcome of a successful spawn dispatch.

    The engine uses these fields to post the confirmation reply in the
    parent thread. ``thread_url`` is preferred when available; ``thread_mention``
    is the fallback for renderers that don't hyperlink mentions.
    """
    thread_id: str
    thread_mention: str
    thread_url: str | None = None


@runtime_checkable
class Messenger(Protocol):
    """Protocol for platform-specific messaging.

    Calls that act on a message or conversation that already exists (the
    edits, the button strip, the deletion, the close) return True when the
    wanted state is in place, also when there was nothing left to do, and
    False when it is not. They do not raise for a platform that refuses.
    """

    @property
    def platform_name(self) -> str:
        """Return the platform identifier (e.g. 'discord')."""
        ...

    async def send_thinking(
        self, channel_id: str, text: str,
        buttons: list[list[ButtonSpec]] | None = None,
    ) -> MessageHandle:
        """Send initial thinking/progress message. Returns handle for editing."""
        ...

    async def edit_thinking(
        self, handle: MessageHandle, text: str,
        buttons: list[list[ButtonSpec]] | None = None,
        *, footer: str | None = None, severity: str | None = None,
    ) -> bool:
        """Edit a thinking message identified by handle. False: not edited.

        *footer* — optional short status line (e.g. context usage).  Adapters
        that support embeds render it in the footer slot; others may ignore.
        *severity* — None/"warn"/"crit" for color escalation.
        """
        ...

    async def send_text(
        self, channel_id: str, text: str,
        buttons: list[list[ButtonSpec]] | None = None,
        silent: bool = False,
    ) -> str:
        """Send a regular text message. Returns message_id as string."""
        ...

    async def send_result(
        self, channel_id: str, text: str,
        metadata: dict | None = None,
        buttons: list[list[ButtonSpec]] | None = None,
        silent: bool = False,
        mention_user_id: str | None = None,
    ) -> str:
        """Send a result message. Returns message_id as string."""
        ...

    async def send_card(
        self, channel_id: str, card: CardSpec,
        buttons: list[list[ButtonSpec]] | None = None,
        silent: bool = False,
        mention_user_id: str | None = None,
    ) -> str:
        """Send a summary card, with its picture attached when it has one.

        A picture that cannot be shown never costs the card: what goes out
        then is ``card.without_image()``. Callers fall back to
        ``send_result(card.as_text())`` when a messenger has no cards.
        Returns message_id as string.
        """
        ...

    async def edit_text(
        self, channel_id: str, msg_id: str | None, text: str | None,
        buttons: list[list[ButtonSpec]] | None = None,
    ) -> bool:
        """Edit a regular message. If text is None, only update buttons.
        False: not edited."""
        ...

    async def delete_message(self, channel_id: str, msg_id: str) -> bool:
        """Delete a message. False: it may still be there."""
        ...

    async def send_file(
        self, channel_id: str, file_path: str, filename: str,
        caption: str | None = None,
    ) -> str:
        """Send a file. Returns message_id as string."""
        ...

    async def send_files(
        self, channel_id: str, file_paths: list[str],
        caption: str | None = None,
    ) -> list[str]:
        """Send several files, batched into one message where supported.

        Used by the [BOT_CMD: /image] path so a handful of pictures arrive as
        one message instead of a burst. Default: fall back to one send_file per
        file, which every adapter already implements.
        """
        from pathlib import Path as _Path
        out: list[str] = []
        for p in file_paths:
            out.append(await self.send_file(
                channel_id, p, _Path(p).name, caption,
            ))
            caption = None  # caption belongs to the first message only
        return out

    async def send_page(self, channel_id: str, page: PageSpec) -> str:
        """Say that there is a page to open in the app, with its picture if it
        has one. Returns message_id as string."""
        ...

    def markdown_to_markup(self, md: str) -> str:
        """Convert markdown to platform markup."""
        ...

    def escape(self, text: str) -> str:
        """Escape text for the platform."""
        ...

    def chunk_message(self, text: str) -> list[str]:
        """Split text into platform-safe chunks."""
        ...

    def format_mention(self, user_id: str) -> str | None:
        """Format a user mention string. Returns None if not supported."""
        return None

    async def on_repo_added(self, repo_name: str) -> None:
        """Called after a repo is registered. Platform can provision resources.

        Default: no-op.
        """

    async def on_repo_visibility_changed(self, repo_name: str, hidden: bool) -> None:
        """Called after a repo was hidden or unhidden.

        The platform parks (or retrieves) whatever surface represents the repo.
        Nothing is destroyed: the repo stays registered either way.
        Default: no-op.
        """

    async def on_deploy_state_changed(self, repo_name: str) -> None:
        """Called after deploy state is updated post-merge.

        Platform implementations use this to refresh UI (e.g., control room).
        Default: no-op.
        """

    async def on_repo_meta_changed(self, repo_name: str) -> None:
        """Called after a repo's displayed metadata changed (e.g. its blurb).

        Separate from on_deploy_state_changed so the call site reads as what
        it is; both happen to redraw the same surface today.
        Default: no-op.
        """

    async def set_near_limit(self, channel_id: str, apply: bool) -> None:
        """Mark (or unmark) a conversation whose session is near its context limit.

        Discord shows this as the `near-limit` forum tag.
        Default: no-op.
        """

    async def close_conversation(self, channel_id: str, *, skip_mention: bool = False,
                                 again: bool = False) -> bool:
        """Close/archive a conversation. False: it is not closed.

        If *skip_mention* is True, skip the participant mention (e.g., when
        the result embed already pinged the user). *again* is for one that was
        closed before, and has its line in the archive already.
        """
        ...

    async def owner_messages(self, channel_id: str) -> list[str] | None:
        """Everything the owner typed in this conversation, oldest first.

        None means it could not be read, which is not the same as an empty
        list. The judge treats both as "could not check". Default: None.
        """
        return None

    async def is_conversation_closed(self, channel_id: str) -> bool:
        """Return True if the conversation has been archived/closed.

        Used by the engine to suppress @mentions to threads that have
        already been auto-merged + closed (which would cause a redundant
        ping and unwanted unarchive). Default: False (assume open).
        """
        return False

    def shows_buttons(self, channel_id: str) -> bool:
        """Whether a message sent to *channel_id* would carry its buttons.

        The /choices offer asks first, so a channel that drops buttons (a
        guest with them off, a platform with none) never records an offer
        nobody can tap. Default: False.
        """
        return False

    async def strip_button_rows(
        self, channel_id: str, msg_id: str, prefix: str,
    ) -> bool:
        """Remove every button row on one message that holds a button whose
        callback starts with *prefix*, leaving the other rows as they are.

        Used to close a /choices offer without redrawing the card from specs,
        which would bring back workflow buttons a later step already took
        away. False: the rows may still be there. Default: no-op, True.
        """
        return True


# Sources that are a person answering in the thread: typed text, a tap on
# a /choices button (which sends the label as the tapper's next message), or the
# reply a session suggested, sent from the app as it stood.
# All reset the spawn-wave cap and count as the human re-engaging.
HUMAN_SOURCES: frozenset[str] = frozenset({"user_message", "choice_tap", "suggested_reply"})

# Sources that are a tap, although the turn itself is the bot's own text. Only
# asked while a restart waits (``RequestContext.started_by_person``).
_TAP_SOURCES: frozenset[str] = frozenset({
    "callback_resume",        # Resume parent
    "secret_allow",           # Allow on a session's request for a key
    "prompt_review_approve",  # Approve on the weekly prompt review
})

# Sources of a turn nobody is waiting for. The weekly brake holds these
# (bot/engine/usage_brake.py) and nothing else. "cooldown" is not here: a retry
# is as attended as the run it repeats (``Instance.unattended``). A new source
# goes in this set or in scripts/test_usage_brake.py's list of attended ones,
# which fails on one it does not know.
UNATTENDED_SOURCES: frozenset[str] = frozenset({
    "wake",            # a self-wake, a finished watch, a nudge, a --here schedule
    "spawn_dispatch",  # the first turn of a spawned child
    "parent_reply",    # a parent answering its child
    "wave_resume",     # the bot resuming a parent, not the Resume parent tap
    "fleet_verify",    # the check after a deploy
    "judge_repair",    # the idle judge asking a session to fix something
    "auto_fix",        # a failed deploy or monitor starting a fix session
})


# What a thread can have of its own. The names are the same on ``RequestContext``
# and on ``ThreadInfo`` (bot/discord/forums.py).
THREAD_SETTINGS = ("mode", "context", "verbose_level", "effort", "model")


@dataclass
class RequestContext:
    """Everything an engine function needs to operate on a request."""
    messenger: Messenger
    channel_id: str
    platform: str           # e.g. "discord"
    store: StateStore
    runner: ClaudeRunner
    session_id: str | None = None  # per-request override (Discord channels)
    repo_name: str | None = None   # per-request repo override (Discord channels)
    # Per-thread settings overrides (None = inherit from global store)
    mode: str | None = None
    context: str | None = None        # None=inherit, ""=cleared, str=set
    verbose_level: int | None = None
    effort: str | None = None         # None=inherit, "low"/"medium"/"high"/"xhigh"/"max"
    # Per-thread model pin (/model). None=inherit normal routing, ""=explicitly
    # cleared back to routing, str=this exact --model for every run in the thread.
    model: str | None = None
    # What the thread had for the five above when this was made, so that only
    # what the turn itself changed goes back to it (``settings_to_keep``).
    thread_had: dict[str, Any] | None = None
    # Session resolution callbacks (Discord race-condition fix)
    resolve_session_id: Callable[[], str | None] | None = None
    # Async so the platform wrapper can post a user-visible message when it
    # rejects a cross-repo rebind (see bot.discord.forums.set_thread_session
    # and the wrapper in attach_session_callbacks).
    on_session_resolved: Callable[[str, str | None], Awaitable[None]] | None = None

    # A run that starts the thread fresh with a summary has a session of its own:
    # (run, session id) -> whether the thread goes on in it (bot/engine/fresh_start.py).
    on_fresh_session: Callable[["Instance", str], bool] | None = None
    # Context priming for cold and post-compaction CLI sessions (Discord forum
    # threads only). maybe_prime_briefing returns a digest of recent thread
    # messages or None; the caller passes mode="cold" for fresh sessions and
    # mode="resume" when --resume hit a compacted JSONL (bigger budget, no cache).
    # invalidate_prime drops the cached digest after a failed run.
    maybe_prime_briefing: Callable[[str], Awaitable[str | None]] | None = None
    invalidate_prime: Callable[[], None] | None = None
    # User identity (for multi-user access control)
    user_id: str | None = None
    user_name: str | None = None
    is_owner: bool = True             # True = bot owner (full access)
    thread_has_guest: bool = True     # Fails closed: only a platform that checked the thread may clear this. Decides vault_eligible
    mode_ceiling: str | None = None   # Max mode for non-owners (None = no limit)
    # Access policy (populated by platform layer — engine never imports access module)
    bash_policy: str | None = None           # "allowlist", "full", "none" (None = default)
    max_daily_queries: int | None = None     # None = no limit
    check_rate_limit: Callable[[], bool] | None = None    # Returns True if allowed
    increment_query_count: Callable[[], None] | None = None
    # Platform callbacks (set by platform layer, called by engine)
    on_merged: Callable[[], Awaitable[None]] | None = None  # Apply "merged" tag after branch merge
    # Usage-limit gate: if set and returns True, the engine skips normal execution
    # (the platform handled the message by offering Run/Queue/Cancel buttons).
    offer_usage_limit_choice: Callable[["RequestContext", str], Awaitable[bool]] | None = None
    # Image attachments saved for this request. Nothing here owns their
    # deletion: an upload outlives the request that carried it (its path is in
    # the session transcript, so a steer/retry/follow-up turn can still read
    # it), and a retention sweep reaps it later instead — see
    # ``reap_pending_images``. A cancelled queue entry is the one early delete.
    pending_image_paths: list[str] = field(default_factory=list)
    # [BOT_CMD: /spawn] — platform-supplied callback that creates a fresh
    # session thread and dispatches `args.prompt` into it. Engine never
    # imports platform modules; if None, the engine refuses the directive.
    spawn_session: Callable[["SpawnArgs"], Awaitable["SpawnResult"]] | None = None
    # Spawn-depth seed for the first Instance created from this ctx. When the
    # platform dispatches a spawned prompt into a new thread, it sets this to
    # parent_depth + 1; the engine stamps it onto the new Instance so the
    # recursion cap in /spawn handler trips correctly inside the spawned thread.
    spawn_depth_inherit: int = 0
    # Source of this request — used by the engine to decide whether to reset
    # the parent's orchestrator wave counter. Only HUMAN_SOURCES (a typed
    # message, or a tap on a /choices button) reset; every other source (replay, schedule,
    # autopilot, callback_resume, wave_resume, spawn_dispatch, etc.) leaves the counter
    # intact so the cap survives across the full orchestration loop.
    # Default is the safest "non-reset" value: missing tags fail safe.
    source: str = "system"
    # The owner tapped Run now on held work: attended, whatever ``source`` says.
    owner_started: bool = False
    # The run of this turn when it was a check that found nothing new
    # (bot/engine/nothing_new.py): the thread stays where it was in every list.
    quiet_run: str | None = None
    # A person's button, slash command or form started this. ``source`` stays
    # "system" for most of those, because its readers ask other questions.
    by_person: bool = False
    # When that was, for one that is carried out later (a close with Undo).
    tapped_at: float | None = None
    # The first step of this chain is behind us, so what comes next starts by
    # itself, whoever tapped the chain (bot/engine/chain_runner.py).
    chain_goes_on: bool = False
    # The run a restart cut off, or a usage limit stopped, that this request
    # carries on, and whether a session was told so already. Every run started
    # from here until the work is done gets the id, so it is not carried on a
    # second time in a row (bot/engine/cut_off.py).
    cut_off_id: str | None = None
    cut_off_told: bool = False
    # How often a usage limit has stopped the step of a chain that this request
    # runs again. Put on every run of that step, because a step can be two runs,
    # and zero again for the next one (bot/engine/limit_wait.py).
    step_tries: int = 0
    # True once the event log holds what started this turn, so ``on_text`` does
    # not log it again (bot/platform/recording.py).
    inbound_logged: bool = False
    # The bot put something behind their words that others can have written
    # (``inbound.Said.note``), so the text is never read as a command.
    has_note: bool = False
    # The person's own words apart from what the bot put around them
    # (``bot.engine.pending.Own``), so that they can still be changed while the
    # message waits. None: nothing here to change.
    own: Any | None = None
    # Stop what runs in the thread instead of waiting for it (bot/engine/steering.py).
    interrupt_now: bool = False
    # A message that waited runs with what the thread is set to when its turn comes:
    # called with the lock held. None: it keeps what it was sent with.
    catch_up: Callable[[], None] | None = None
    # Orchestrator seam: called after a turn of a child session is over and its
    # directives are in hand (``lifecycle.parent_told_last``), and once more when
    # a chain ends or stands still (``chain_runner``). The platform closure looks
    # whether the wave this child belongs to is complete, and tells the parent
    # when it is. None is a no-op. Signature: (status, summary_text) -> None.
    notify_parent_on_finalize: Callable[[str, str], Awaitable[None]] | None = None
    # [BOT_CMD: /reply] — platform-supplied callback that delivers a message
    # into an ALREADY-EXISTING thread this session spawned, so a parent can
    # answer a child that parked on a question instead of the human having to.
    # The engine enforces the "only your own children" restriction before
    # calling; the platform just dispatches. Signature:
    # (child_thread_id, prompt) -> delivered?
    reply_to_child: Callable[[str, str], Awaitable[bool]] | None = None
    # Orchestrator join: called once this response's /spawn dispatch loop has
    # handed out every child it is going to. The platform seals the wave and
    # re-checks it, which closes the case where every child finished before
    # the loop did (nothing else would be left to trigger the join).
    on_spawn_wave_sealed: Callable[[], Awaitable[None]] | None = None
    # Orchestrator wave-cap accessor: returns the current spawn count for THIS
    # thread (the thread issuing the /spawn directive). Used by the engine to
    # enforce _MAX_SPAWN_WAVES across orchestration turns. Returns 0 if the
    # thread isn't trackable (non-forum platforms).
    read_spawn_wave_count: Callable[[], int] | None = None
    # Reset the orchestrator wave counter for THIS thread. Called by the engine
    # when a person answers in the thread (source in HUMAN_SOURCES) so
    # the cap allows a fresh orchestration loop after the user re-engages.
    reset_spawn_wave_count: Callable[[], None] | None = None
    # Self-wake runaway-cap accessors (forum threads only; None elsewhere).
    # Mirror the spawn-wave pattern: a per-thread counter on ThreadInfo, read/
    # written by lifecycle.check_wake_request. bump increments and returns the
    # new count; reset zeroes it. Used to cap an endless self-wake poll loop.
    bump_wake_count: Callable[[], int] | None = None
    reset_wake_count: Callable[[], None] | None = None
    # Unattended-turn nudge-cap accessors (forum threads only; None elsewhere).
    # Same per-thread ThreadInfo counter pattern as the wake cap. bump increments
    # and returns the new count; reset zeroes it. Used by check_wake_request to
    # cap the auto-nudge loop that re-invokes a dead-ended unattended turn.
    bump_nudge_count: Callable[[], int] | None = None
    reset_nudge_count: Callable[[], None] | None = None

    @property
    def started_by_person(self) -> bool:
        """Did somebody type or tap this just now?

        That starts while a restart waits, and the rest is held until after it
        (``ClaudeRunner.holds``). A guest counts too: nothing that starts in that
        time moves the restart.
        """
        return not self.chain_goes_on and (
            self.by_person or self.owner_started
            or self.source in HUMAN_SOURCES or self.source in _TAP_SOURCES)

    @property
    def effective_mode(self) -> str:
        return self.mode if self.mode is not None else self.store.mode

    @property
    def effective_context(self) -> str | None:
        if self.context is None:
            return self.store.context      # inherit global
        return self.context or None        # "" sentinel -> None (cleared)

    @property
    def effective_verbose(self) -> int:
        return self.verbose_level if self.verbose_level is not None else self.store.verbose_level

    @property
    def effective_effort(self) -> str:
        return self.effort if self.effort is not None else self.store.effort

    @property
    def effective_model(self) -> str | None:
        """The model pinned to this thread, or None to use normal routing.

        "" is the cleared sentinel (mirrors ``context``): the user explicitly
        went back to default, which resolves the same as never having set one --
        spawn-time routing first, then the deployment-wide default.
        """
        return self.model or None

    def update_mode(self, value: str) -> None:
        # Enforce mode ceiling for non-owners
        self.mode = cap_mode(value, self.mode_ceiling)

    def update_context(self, value: str | None) -> None:
        self.context = value if value is not None else ""  # "" = explicitly cleared

    def update_verbose(self, value: int) -> None:
        self.verbose_level = value

    def update_effort(self, value: str) -> None:
        self.effort = value

    def update_model(self, value: str | None) -> None:
        """Pin *value* as this thread's model; "" / None clears back to routing."""
        self.model = value or ""

    def settings_to_keep(self) -> dict[str, Any]:
        """The settings the thread should have from now on, by name.

        Only those this turn changed itself. A turn takes minutes, and the owner
        can change a setting on the welcome card or in the own app meanwhile:
        the copy the turn started with must not undo that.
        """
        now = {name: getattr(self, name) for name in THREAD_SETTINGS}
        had = self.thread_had or {}
        self.thread_had = now
        return {name: value for name, value in now.items()
                if value is not None and value != had.get(name)}


class NotificationService:
    """Broadcasts notifications to all registered Messengers (best-effort)."""

    def __init__(self) -> None:
        self._messengers: dict[str, tuple[Messenger, str]] = {}

    def register(self, messenger: Messenger, default_channel_id: str) -> None:
        self._messengers[messenger.platform_name] = (messenger, default_channel_id)

    async def broadcast(
        self, text: str,
        buttons: list[list[ButtonSpec]] | None = None,
        silent: bool = False,
        ttl: float | None = None,
    ) -> int:
        """Send to all registered platforms. Best-effort — one failure doesn't block others.

        If *ttl* is set (seconds), auto-delete the message after that delay.
        Returns how many platforms took the message: zero is normal before the
        messenger has registered, so a caller that needs delivery must check.
        """
        from bot.platform.recording import only_now, went_out   # it imports this module
        delivered = 0
        for platform, (messenger, channel_id) in self._messengers.items():
            try:
                with only_now() if ttl else contextlib.nullcontext():
                    msg_id = await messenger.send_text(channel_id, text, buttons, silent)
                if went_out(msg_id):
                    delivered += 1
                if ttl and msg_id:
                    asyncio.create_task(
                        delete_after(messenger, channel_id, msg_id, ttl)
                    )
            except Exception:
                log.exception("Failed to broadcast to %s", platform)
        return delivered


async def delete_after(
    messenger: Messenger, channel_id: str, msg_id: str, delay: float,
) -> None:
    """Sleep, then delete the message. Best-effort: a failed delete is ignored."""
    try:
        await asyncio.sleep(delay)
        await messenger.delete_message(channel_id, msg_id)
    except Exception:
        pass
