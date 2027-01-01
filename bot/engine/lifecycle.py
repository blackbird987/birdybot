"""Instance execution, progress callbacks, result delivery, finalization."""

from __future__ import annotations

import asyncio
import json
import logging
import re
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import TYPE_CHECKING

from bot import config, reboot_requests
from bot.procutil import run_capture
from bot.claude.models import NEARLY_FULL, context_fullness, context_tokens_from_usage
from bot.claude import sandbox
from bot.claude.auth_health import (
    REASON_BILLING_REFUSED,
    REASON_ORG_DISABLED,
    runtime_rejection_reason,
)
from bot.claude.parser import is_context_overflow_error, looks_like_fatal_auth_error
from bot.claude.provider import get_provider
from bot.claude.runner import RebootResult
from bot.claude.types import (
    CHAIN_ONLY_ORIGINS, CODE_CHANGE_TOOLS, NOT_A_TURN, ONLY_NOW, ORPHANED_MESSAGE, PEER_ORIGINS, PLAN_ORIGINS,
    TELLS_BACK, Instance, InstanceOrigin, InstanceStatus, RunResult,
)
from bot.platform.base import ButtonSpec, MessageHandle, Messenger, RequestContext
from bot.platform.formatting import (
    action_button_specs,
    append_footer,
    collapse_bot_directives,
    format_context_footer,
    format_delay_secs,
    format_duration,
    format_elapsed,
    format_inline_meta_line,
    format_tokens,
    format_result_md,
    mode_name,
    parse_finalize_output,
    redact_secrets,
    running_button_specs,
    short_model_label,
    stall_button_specs,
    strip_summary_block,
    strip_verify_blocks,
)
from bot.platform.recording import (
    Owed, Pieces, buttons_data, one_event, public_meta, send_data, went_out,
)
from bot.engine.cmd_state import interrupted
from bot.engine import cut_off, fresh_start, live_state, nothing_new, secret_scan, waiting, watches
from bot.platform.redact import redact_report, session_notice, summarize_hits
from bot.engine.directives import choices, suggest
from bot.store import event_log, history as history_mod
from bot.textutil import directive_duration, directive_kv, directive_needs_owner, directive_re, find_tilde_block, is_quoted_example, mask_tilde_bodies, parse_iso_utc, read_duration, unreadable_duration_note

if TYPE_CHECKING:
    from bot.engine.images import Trouble

log = logging.getLogger(__name__)

MAX_COOLDOWN_RETRIES = 3

# Why a turn was rescheduled -> what the countdown says.  Keyed by
# RunResult.retry_reason; anything unlisted (including None) is a plain usage
# limit.  These exist because "usage limit hit" is a lie in every one of these
# cases, and two of them aren't waiting for a reset at all — they're a short
# grace window in case the user signs an account back in.
_RETRY_HEADLINES = {
    "backup_logged_out": (
        "⏳ Backup account logged out — waiting for your main account to "
        "reset, auto-retrying at {t}"
    ),
    "accounts_logged_out": (
        "⏳ Every Claude account is signed out — retrying at {t} in case one "
        "gets signed back in"
    ),
    "some_accounts_logged_out": (
        "⏳ No account was free — and at least one is signed out. Retrying at "
        "{t}; signing it back in unblocks this sooner"
    ),
    "no_account_free": "⏳ No account was free to take this — retrying at {t}",
}
# ...and which of those the user can fix from the auth panel.
_AUTH_RETRY_REASONS = frozenset({
    "backup_logged_out", "accounts_logged_out", "some_accounts_logged_out",
})


def humanize_failure(text: str | None) -> str | None:
    """Replace a raw CLI auth error with something the user can act on.

    ``Failed to authenticate. API Error: 401 OAuth access token has expired.``
    as the headline of a build failure reads like the task broke, when in fact
    an account is simply signed out.  Messages the bot composed itself already
    name the account and the fix (they carry the re-auth command), so those
    pass through untouched — as does any longer output, which is a work product
    that merely mentions auth rather than an account failure (this repo's own
    sessions write about 401s all the time).

    The advice follows the cause.  Signed out is answered by signing in, but
    an org-disabled account and one refused for an unpaid bill are signed in
    fine, and telling the user to re-login sends them to the one fix that
    cannot work.  Each replacement avoids the phrases that picked it, so
    running this on its own output changes nothing.
    """
    if not text or not looks_like_fatal_auth_error(text):
        return text
    if "CLAUDE_CONFIG_DIR" in text:
        return text
    no_login_advice = _NO_LOGIN_FAILURES.get(runtime_rejection_reason(text))
    if no_login_advice:
        return no_login_advice
    return (
        "A Claude account is signed out — the CLI rejected its saved login "
        "(OAuth expired). The task itself is fine.\n"
        "Run /auth to see which account and re-login, or ignore it: the bot "
        "keeps working on any account that's still signed in."
    )


# humanize_failure's answers for the runtime rejections that signing in
# cannot fix (auth_health.NO_LOGIN_REASONS).  None may contain
# ORG_DISABLED_PHRASES or BILLING_REFUSED_PHRASES
# (scripts/test_account_failover.py checks).
_NO_LOGIN_FAILURES = {
    REASON_BILLING_REFUSED: (
        "A Claude account's subscription was refused for an unpaid bill. The "
        "task itself is fine.\n"
        "Pay or renew in Claude's billing settings on claude.ai, then use Try "
        "now in /auth; signing in again won't fix it."
    ),
    REASON_ORG_DISABLED: (
        "A Claude account's organization has Claude Code switched off. The "
        "task itself is fine.\n"
        "An admin has to turn access back on, then use Try now in /auth; "
        "signing in again won't fix it."
    ),
}


def _with_fallback_footer(text: str, result: RunResult) -> str:
    """Append API billing fallback notice to result text if applicable."""
    if not result.api_fallback_used:
        return text
    cost_note = f" · ~${result.cost_usd:.2f}" if result.cost_usd else ""
    return text + f"\n\n`Responded via API billing ({config.API_FALLBACK_MODEL}){cost_note}`"


def _format_reset_time(reset_utc: datetime) -> str:
    """Format a UTC reset time for display (Europe/Amsterdam local time)."""
    # Guard against naive datetimes — assume UTC if no tzinfo
    if reset_utc.tzinfo is None:
        reset_utc = reset_utc.replace(tzinfo=timezone.utc)
    try:
        import zoneinfo
        # TODO: read config.OWNER_TZ instead of repeating the zone here.
        tz = zoneinfo.ZoneInfo("Europe/Amsterdam")
        local = reset_utc.astimezone(tz)
        now_local = datetime.now(tz)
        hour = local.hour % 12 or 12
        minute = local.strftime("%M")
        ampm = "AM" if local.hour < 12 else "PM"
        time_str = f"{hour}:{minute} {ampm}"
        if local.date() != now_local.date():
            time_str = f"{local.strftime('%b %d')}, {time_str}"
        return time_str
    except Exception:
        now_utc = datetime.now(timezone.utc)
        time_str = reset_utc.strftime("%H:%M UTC")
        if reset_utc.date() != now_utc.date():
            time_str = f"{reset_utc.strftime('%b %d')}, {time_str}"
        return time_str


async def schedule_cooldown_retry(
    ctx: RequestContext,
    inst: Instance,
    result: RunResult,
    silent: bool = False,
) -> bool:
    """Schedule auto-retry if usage limit detected. Returns True if scheduled."""
    # Belt-and-braces: an intentional kill (Steer / resolve-cancel) should
    # never trigger a cooldown retry, even if a future code path reaches
    # this function without the early-return in run_instance.  The user
    # wanted to stop this run, not schedule it to come back later.
    if result.killed_intentionally:
        return False
    if not result.usage_limit_reset or inst.origin in ONLY_NOW:
        return False
    if inst.cooldown_retries >= MAX_COOLDOWN_RETRIES:
        # Written on the run, because a chain keeps its steps after a limit
        # (bot/engine/limit_wait.py) and the error text does not say it was one.
        inst.limit_gave_up = True
        ctx.store.update_instance(inst, critical=True)
        return False

    # Record limit observation for smart usage bar.
    # Use both ccusage block cost and the instance's own tracked cost —
    # ccusage may be stale (60s cache) or the block may have rolled over.
    try:
        from bot.engine.usage import get_current_block, record_block_limit_hit
        block = await get_current_block()
        block_cost = block.cost_usd if block else 0
        instance_cost = inst.cost_usd or 0
        if block_cost > 0 or instance_cost > 0:
            record_block_limit_hit(block_cost, instance_cost)
    except Exception:
        log.debug("Failed to record limit observation", exc_info=True)

    # Clamp retry time to at least 60s from now so the cooldown loop
    # picks it up on the next tick (avoids silent skip when parsed time
    # is already in the past due to timezone edge cases or slow runs).
    now = datetime.now(timezone.utc)
    retry_at = max(result.usage_limit_reset, now + timedelta(seconds=60))

    inst.cooldown_retry_at = retry_at.isoformat()
    inst.cooldown_retries += 1
    inst.cooldown_channel_id = ctx.channel_id
    ctx.store.update_instance(inst, critical=True)

    # Display the original reset time (not the clamped time) so the
    # user sees "retrying at 4:00 AM" matching the limit message.
    reset_str = _format_reset_time(result.usage_limit_reset)
    headline = _RETRY_HEADLINES.get(
        result.retry_reason or "", "⏳ Usage limit hit — auto-retrying at {t}",
    ).format(t=reset_str)
    msg = f"{headline} (attempt {inst.cooldown_retries}/{MAX_COOLDOWN_RETRIES})"
    buttons = []
    # Offer pay-per-use opt-in if API key configured, budget not exhausted,
    # and this isn't an unattended autopilot chain. A plan check's reviewer has
    # a session of its own, so its kind says it.
    has_chain = (inst.origin in CHAIN_ONLY_ORIGINS
                 or bool(ctx.store.get_autopilot_chain(inst.session_id)))
    if config.API_FALLBACK_ENABLED and not has_chain:
        daily_spend = ctx.store.get_fallback_spend_today()
        if daily_spend < config.API_FALLBACK_DAILY_MAX_USD:
            cap = config.API_FALLBACK_MAX_USD
            buttons.append([ButtonSpec(
                f"Continue with {config.API_FALLBACK_MODEL} (≤${cap:.2f})",
                f"continue_ppu:{inst.id}",
            )])
    if result.retry_reason in _AUTH_RETRY_REASONS:
        # Fix-it right where the problem is announced, instead of making the
        # user go hunting for the auth panel in The Ark.
        buttons.append([ButtonSpec("Auth panel", "ark:claude_login")])
    buttons.append([ButtonSpec("Cancel Auto-Retry", f"cancel_cooldown:{inst.id}")])
    try:
        await ctx.messenger.send_text(
            ctx.channel_id, msg, buttons=buttons, silent=silent,
        )
    except Exception:
        log.exception("Failed to send cooldown message for %s", inst.id)
    return True


def cooldown_retry_is_due(
    retry_at: str | None,
    now: datetime,
    accounts_free: bool,
) -> bool:
    """Should a parked cooldown retry fire on this pass?

    ``cooldown_retry_at`` is a *prediction* of when an account will be free
    again, never a deadline anyone agreed to: the refuse-to-spawn branch
    stamps it with the earliest live cooldown, and one weekly limit puts that
    days out.  An account signed back in, re-enabled by an org admin, or
    cleared by /auth's "Try now" makes it stale instantly, and nothing
    re-armed it.  On 2026-09-17 eighteen sessions sat parked on a reset four
    days away while a second account had been usable again for minutes, and
    the only way out was retrying each one by hand.

    So availability is the trigger and the timestamp is the fallback, for the
    case where nothing frees up on its own.  It cannot thrash: the account
    that hit the limit stays in ``_account_cooldowns`` until its real reset,
    so a single-account fleet answers ``accounts_free=False`` throughout and
    waits exactly as before.  An unparseable stamp fires only on
    availability: an unreadable prediction is not a reason to keep waiting,
    but it is also not a clock.
    """
    if not retry_at:
        return False
    if accounts_free:
        return True
    due = parse_iso_utc(retry_at)
    return due is not None and now >= due


# Prompts the bot wrote itself to prod a session, not work anyone asked for.
_NUDGE_PREFIX = "SYSTEM NUDGE:"
# A spawned child's result delivered after its wave closed (orchestrator).
_LATE_REPORT_PREFIX = "Late report"


def cooldown_retry_rank(inst) -> int | None:
    """Order in which parked cooldown retries are released; None drops it.

    The cooldown loop releases one retry at a time (COOLDOWN_RETRY_STAGGER_SECS
    apart), so the order decides what the reopened window is spent on:

    0. what the user typed, which is what they are waiting on;
    1. workflow steps (build, review, verify ...), work the user approved;
    2. late child reports, which only inform a parent.

    A nudge is dropped. It prods a turn that ended without signalling how it
    ended; hours later, behind a usage limit, re-running it means resuming a
    whole conversation from a cold cache to tell it something it can no
    longer act on. Dropping it costs one "reply to continue" from the user.
    """
    prompt = (inst.prompt or "").lstrip()
    if prompt.startswith(_NUDGE_PREFIX):
        return None
    if prompt.startswith(_LATE_REPORT_PREFIX):
        return 2
    if inst.origin != InstanceOrigin.DIRECT:
        return 1
    return 0


# Labels that don't auto-derive well from InstanceOrigin.value
_ORIGIN_LABEL_OVERRIDES: dict[InstanceOrigin, str] = {
    InstanceOrigin.DIRECT: "",
    InstanceOrigin.DONE: "wrap-up ",
}


# Origins whose output is a REPORT, not a turn in a conversation. Nothing they
# emit is dispatched as a [BOT_CMD:] directive.
#
# The prompt review is pointed straight at the documents that carry literal
# directive examples: the /watch block in docs/design/watches.md, the /spawn, /reply, /image
# and /repo lines in WORKING_CONTEXT. Quoting one of those inside a proposal is
# the normal thing for it to do, and every directive parser would then arm it
# for real. The quoted-prefix guards in those parsers do not save us: an
# example indented inside a fence starts with whitespace, not a backtick.
#
# TL;DR, and its neighbours in TELLS_BACK, are here for the weaker version of
# the same reason, and for a stronger one of their own. The weaker: a recap of
# the work that just built the /watch or /spawn handling is a turn with those
# literal examples fresh in its context, being asked to restate them. The
# stronger: these are the origins whose whole contract is "explain, do no work,
# ask nothing, change nothing", so a directive from one is incoherent no matter
# how it got there, and there is nothing to lose by refusing to honour one. The
# prompt forbids it too, but a brief is a soft guard and this is the hard one,
# the same split the prompt review draws between its brief and EDITABLE_CLASSES.
#
# The judge and the step-back are here because their whole input is quoted text:
# the owner's messages, a diff, commit subjects. Nothing in it may be dispatched.
_NO_DIRECTIVE_ORIGINS: frozenset[InstanceOrigin] = TELLS_BACK | frozenset({
    InstanceOrigin.PROMPT_REVIEW,
    InstanceOrigin.JUDGE,
    InstanceOrigin.STEPBACK,
    InstanceOrigin.PLAN_CHECK,
    InstanceOrigin.PLAN_CHECK_APPLY,
    InstanceOrigin.PEER_ANSWER,
    InstanceOrigin.PEER_DELIVERY,
    InstanceOrigin.RECAP,
})

# A judge or plan check run is a check on a thread's work and not a turn in it
# (judge.md, plan-check.md). It does not occupy the channel or touch the thread's
# tag: it is a session of its own, so a message arriving meanwhile cannot collide.
# An answer for the other machine is not a turn in any thread at all.
_NOT_A_TURN_ORIGINS = frozenset({
    InstanceOrigin.JUDGE, InstanceOrigin.PLAN_CHECK, InstanceOrigin.PEER_ANSWER,
})

# Runs in a thread that do not have its lock, so stopping one makes no room for a
# message that waits (bot/engine/steering.py).
BESIDE_THE_LOCK = frozenset({
    InstanceOrigin.RECAP, InstanceOrigin.RESOLVE_MERGE, InstanceOrigin.PEER_ANSWER,
})

# Runs that leave the thread's open /choices offer alone: the not-a-turn runs,
# and a TL;DR with its neighbours, which leave the card they were tapped on intact
# (docs/design/tldr.md), choice row included.
_KEEPS_CHOICE_OFFER_ORIGINS = _NOT_A_TURN_ORIGINS | TELLS_BACK | {InstanceOrigin.RECAP}

_FINALIZE_ORIGINS = frozenset({
    InstanceOrigin.COMMIT, InstanceOrigin.DONE, InstanceOrigin.RELEASE,
})


def finalize_status(text: str | None) -> str | None:
    """The finished status line of a commit, Done or release turn.

    Its result card is gone when the end card follows it
    (``_end_card_follows``), so the line under the step carries the one
    fact worth keeping there: the version it cut, or the commit it made.
    """
    info = parse_finalize_output(text or "")
    if not info:
        return None
    if info.version:
        return f"done: {info.version}"
    if info.commit_hash:
        return f"done: committed {info.commit_hash[:7]}"
    return None


def _end_card_follows(inst: Instance) -> bool:
    """Whether this finished turn's result card is replaced by the end card.

    Only when the caller running it posts one (``recap.card_follows``):
    ``on_done`` for a standalone Done, the chain for its Done and release.
    A /commit, a lone /release, or a Done re-run by a cooldown retry or
    /retry has no such caller, so it keeps its card and its Merge/Discard.
    A question is never replaced: nothing is finished yet.
    """
    from bot.engine import recap
    return recap.card_replaced(inst) and recap.card_will_follow()


# These runs are read by their caller. They post no result card and are not a child
# landing, and a usage limit means they could not check, so they do not retry on a
# timer: the retry runs the bare prompt, and nobody would read the answer. The two
# runs of a plan check are the exception (CHAIN_ONLY_ORIGINS). They only ever run
# inside a chain, which runs that step again when the limit is over. The plan
# check's author run is here too but not above, since it resumes the thread's own
# session and has to hold the channel while it does, and a machine-link delivery
# for the same reason.
_CALLER_READS_ORIGINS = _NOT_A_TURN_ORIGINS | {
    InstanceOrigin.PLAN_CHECK_APPLY, InstanceOrigin.PEER_DELIVERY,
    InstanceOrigin.RECAP,
}


def _origin_label(origin: InstanceOrigin) -> str:
    """Human-readable prefix for completion messages, e.g. 'review-code '."""
    if origin in _ORIGIN_LABEL_OVERRIDES:
        return _ORIGIN_LABEL_OVERRIDES[origin]
    return origin.value.replace("_", "-") + " "


# Siblings older than this are treated as zombie RUNNING instances (crashed
# runner, skipped finalize) and hidden. Sub-5s entries are filtered too —
# short-lived RUNNING blips from other threads' turn boundaries.
_SIBLING_MAX_AGE_SEC = 2 * 3600
_SIBLING_MIN_AGE_SEC = 5


def get_sibling_summary(store, inst: Instance) -> str | None:
    """Scan running instances in same repo, return summary for system prompt."""
    if not inst.repo_name:
        return None
    now = datetime.now(timezone.utc)
    siblings: list[tuple[Instance, float]] = []
    for i in store.list_by_status(InstanceStatus.RUNNING):
        if i.repo_name != inst.repo_name:
            continue
        if i.id == inst.id:
            continue
        started = parse_iso_utc(i.created_at)
        if started is None:
            continue
        age_sec = (now - started).total_seconds()
        if age_sec < _SIBLING_MIN_AGE_SEC or age_sec > _SIBLING_MAX_AGE_SEC:
            continue
        siblings.append((i, age_sec))

    if not siblings:
        return None
    siblings.sort(key=lambda t: t[1], reverse=True)  # oldest first

    lines = []
    for s, age_sec in siblings[:8]:
        label = s.origin.value.replace("_", "-")
        age = format_elapsed(age_sec)
        branch = f" on {s.branch}" if s.branch else ""
        # Collapse whitespace so multi-line prompts don't break the blurb
        # into phantom sibling lines when rendered in the system prompt.
        snippet = " ".join(s.prompt.split())[:60]
        lines.append(f"{s.display_id()} {label}{branch} {age} — {snippet}")
    return "Other active sessions in this repo:\n" + "\n".join(lines)


async def notify_parent(
    ctx: RequestContext, inst: Instance, result: RunResult, display_text: str,
    *, skip_blocked: bool = False,
) -> None:
    """Tell a /spawn parent that this child just landed (the wave-join seam).

    The one implementation for both finalize paths, ``run_instance`` and the
    chat turn in ``commands._execute_query``. The reasoning behind each label
    is at the ``run_instance`` callsite. ``skip_blocked`` lets a caller drop
    the BLOCKED notice when a human is already in the child's thread. Never
    raises: a post failure must not abort the child's finalize.
    """
    if ctx.notify_parent_on_finalize is None or result.killed_intentionally:
        return
    status_label = None
    if result.needs_input:
        status_label = None if skip_blocked else "BLOCKED"
    elif inst.status == InstanceStatus.COMPLETED:
        status_label = "COMPLETED"
    elif inst.status == InstanceStatus.FAILED:
        status_label = "FAILED"
    if status_label is None:
        return
    try:
        await ctx.notify_parent_on_finalize(status_label, display_text)
    except Exception:
        log.exception("notify_parent_on_finalize failed for inst %s", inst.id)


@asynccontextmanager
async def parent_told_last(
    ctx: RequestContext, inst: Instance, result: RunResult, display_text: str,
    *, skip_blocked: bool = False,
):
    """Tell the parent once what this turn asked for is in hand, also when that fails.

    A chain, a timer or a restart of the bot that the answer asks for is work still
    to come. Told before those are read, the parent hears "finished" from a child
    that has only just begun. A turn that a stop of the bot cancels tells nobody:
    the wave sweep looks at the child after the restart.
    """
    try:
        yield
    except Exception:
        await notify_parent(ctx, inst, result, display_text, skip_blocked=skip_blocked)
        raise
    await notify_parent(ctx, inst, result, display_text, skip_blocked=skip_blocked)


def _owner_detail(ctx: RequestContext, inst: Instance) -> bool:
    """May the final reply name a hidden key (``[hidden:NAME@repo/file]``)?

    Only an owner's own turn with no guest, outside the sandbox and not for
    the other machine. Fails closed: anything unsure gets plain ``[hidden]``.
    """
    try:
        return (
            bool(inst.vault_eligible)
            and inst.origin not in PEER_ORIGINS
            and not sandbox.instance_confined(ctx.store, inst, ctx=ctx)
        )
    except Exception:
        return False


# Side turns of the session that read the secret filter's note without using
# it up: the end card's recap, a TL;DR and its neighbours. The user's next real
# turn still gets it.
_HIDDEN_NOTE_PEEK_ORIGINS = TELLS_BACK | {InstanceOrigin.RECAP}
_HIDDEN_NOTE_MAX_HITS = 100


def _remember_hidden(ctx: RequestContext, inst: Instance, hidden: list[str]) -> None:
    """Keep a note for the session's next turn in this thread. Kinds only.

    Added to a note still pending: the session has been told about neither reply.
    """
    if inst.origin in _NOT_A_TURN_ORIGINS or not ctx.channel_id:
        return
    try:
        pending = ctx.store.get_hidden_note(ctx.channel_id) or {}
        hits = [str(h) for h in (pending.get("hits") or [])] + list(hidden)
        ctx.store.put_hidden_note(ctx.channel_id, {
            "hits": hits[-_HIDDEN_NOTE_MAX_HITS:],
            "at": datetime.now(timezone.utc).isoformat(),
        })
    except Exception:
        log.debug("Could not save the secret filter's note", exc_info=True)


def _take_hidden_note(ctx: RequestContext, inst: Instance) -> None:
    """Hand the thread's pending note to this turn, if it resumes the session.

    Used up either way, except by a side turn: a fresh session never wrote the
    reply it describes.
    """
    if not ctx.channel_id:
        return
    try:
        if inst.origin in _HIDDEN_NOTE_PEEK_ORIGINS:
            note = ctx.store.get_hidden_note(ctx.channel_id)
        else:
            note = ctx.store.pop_hidden_note(ctx.channel_id)
    except Exception:
        return
    hits = [str(h) for h in (note or {}).get("hits") or []]
    if hits and inst.session_id:
        inst._hidden_note = session_notice(len(hits), summarize_hits(hits))


async def run_instance(
    ctx: RequestContext,
    inst: Instance,
    handle: MessageHandle | None = None,
    silent: bool = False,
) -> None:
    """Run an instance with optional live progress via handle."""
    on_progress = on_stall = on_recovery = on_context_reset = heartbeat = None
    heartbeat_task = None
    async with starting(ctx, inst, handle):
        inst.status = InstanceStatus.RUNNING
        # Reset per-run context warning flag + clear any leftover near-limit tag
        # from a previous run in the same thread.  Fire-and-forget on tag clear:
        # the thread may not be a forum thread.
        inst.warning_pinned = False
        inst.channel_id = ctx.channel_id
        if inst.origin not in _NOT_A_TURN_ORIGINS:  # the tag belongs to the thread's own session
            asyncio.create_task(_try_apply_near_limit(ctx, inst, False))
        ctx.store.update_instance(inst, critical=True)
        if inst.origin not in _NOT_A_TURN_ORIGINS:
            _take_hidden_note(ctx, inst)

        if handle:
            (
                on_progress, on_stall, heartbeat, on_recovery, on_context_reset,
            ) = make_progress_callbacks(
                ctx, inst, handle, ctx.effective_verbose,
            )

        sibling_ctx = get_sibling_summary(ctx.store, inst)

        start_time = asyncio.get_event_loop().time()
        result = None
        finalized = False
        if inst.origin not in NOT_A_TURN and not nothing_new.may_be(inst):
            suggest.retire(ctx.store, ctx.channel_id)
        if inst.origin not in _KEEPS_CHOICE_OFFER_ORIGINS and not nothing_new.may_be(inst):
            # A workflow step, chain step or wake is a turn in the thread too, so
            # it retires the open /choices offer (a judge, plan check or TL;DR
            # does not).
            await _retire_offer(ctx, inst)
        ctx.runner.begin_task(
            inst.id, session_id=inst.session_id,
            channel_id=None if inst.origin in _NOT_A_TURN_ORIGINS else ctx.channel_id,
        )
    if heartbeat:
        heartbeat_task = asyncio.create_task(heartbeat())
    live_state.begin(ctx.runner, inst, ctx.channel_id)
    try:
        try:
            result = stopped_before_start(ctx, inst) or await ctx.runner.run(
                inst, on_progress=on_progress, on_stall=on_stall,
                context=ctx.effective_context,
                sibling_context=sibling_ctx,
                on_recovery=on_recovery,
                on_context_reset=on_context_reset,
            )
        finally:
            if heartbeat_task:
                heartbeat_task.cancel()

        if result.interrupted:
            finalize_run(ctx, inst, result)
            finalized = True
            if inst.goes_on_by_itself:
                await edit_interrupted_card(ctx, handle, inst.id, goes_on=True)
                return

        # Update thinking message to show completion.
        # Skipped only when the killer will rewrite this very message — the
        # Kill button turns the card it sits on into "Killed <id>" with
        # Retry/Log attached, and a slow finalize must not overwrite that.
        # Typed /kill posts a separate message and leaves the flag False, so
        # we still resolve the card here rather than stranding it on
        # "thinking...".
        if handle and not result.kill_owns_card:
            elapsed_str = format_elapsed(
                asyncio.get_event_loop().time() - start_time
            )
            escaped = ctx.messenger.escape(inst.display_id())
            if result.killed_intentionally:
                icon, status, state = killed_words(result)
            elif result.needs_input:
                icon, status, state = "❓", "asking a question", "asking"
            elif result.is_error:
                icon, status, state = "❌", "failed", "failed"
            else:
                icon, status, state = "✅", "done", "finished"
                if inst.origin in _FINALIZE_ORIGINS:
                    status = finalize_status(result.result_text) or status
            origin_label = _origin_label(inst.origin)
            prefix = f"{icon} " if icon else ""
            try:
                await edit_progress(
                    ctx.messenger, handle,
                    f"{prefix}{escaped} {origin_label}{status} ({elapsed_str})",
                    state, inst.id,
                )
            except Exception:
                pass

        if not finalized:
            finalize_run(ctx, inst, result)
            finalized = True

        # Intentional kill (Steer / resolve-cancel) — finalize already
        # wrote KILLED status and preserved error_message
        # on the Instance for /log + history.  Skip the embed delivery,
        # cooldown retry, and orchestrator callback below: the replacement
        # run (Steer's whole purpose) will produce its own progress card,
        # and we don't want to spam the thread with a red FAILED-looking
        # card right before it.  The edited thinking message above is the
        # minimal trace.
        if result.killed_intentionally:
            return

        # Its caller reads the answer from the instance and decides what a failure means.
        if inst.origin in _CALLER_READS_ORIGINS:
            if result.api_fallback_used and result.cost_usd:
                ctx.store.add_fallback_cost(result.cost_usd)
            if inst.origin in CHAIN_ONLY_ORIGINS:
                await schedule_cooldown_retry(ctx, inst, result, silent=silent)
            return

        # Usage limit: schedule auto-retry instead of showing normal failure
        if await schedule_cooldown_retry(ctx, inst, result, silent=silent):
            return  # Timer loop in app.py picks this up
        await retire_offer_after_check(ctx, inst)

        # Displayed copy only — engine control markers stripped and [BOT_CMD:]
        # directives collapsed to one line each. The dispatchers below are
        # deliberately handed result.result_text (RAW): collapsing before them
        # would silently disarm every directive this turn emitted.
        display_text = collapse_bot_directives(
            strip_verify_blocks(result.result_text)
        )
        # [BOT_CMD: /image] and /page: post these BEFORE the result embed so the
        # workflow buttons stay the last thing in the thread. Raw text: the
        # collapsed copy above has already had the directives stripped out.
        dispatch_directives = inst.origin not in _NO_DIRECTIVE_ORIGINS
        troubles: list[Trouble] = []
        if result.result_text and not result.is_error and dispatch_directives:
            from bot.engine.images import deliver_images
            from bot.engine.pages import deliver_pages
            troubles = (await deliver_images(ctx, result.result_text, inst)).failures
            troubles += await deliver_pages(ctx, result.result_text, inst)
        if inst.origin == InstanceOrigin.FRESH_SUMMARY:
            display_text = f"{display_text}\n\n*{await fresh_start.settle(ctx, inst, result)}*".strip()
        await send_result(
            ctx, inst, _with_fallback_footer(display_text, result),
            silent=silent, result=result,
        )

        # Auto-merge veto: a completed build branch parked on Merge/Discard,
        # under a repo that opted into merge/ship autonomy, gets a countdown to
        # auto-merge instead of waiting on a manual tap. Never for chain steps
        # (the chain owns its own merge) or when the agent paused with a
        # question.
        try:
            if not inst.nothing_new:
                await _maybe_schedule_auto_merge(ctx, inst, result)
        except Exception:
            log.debug("auto-merge veto scheduling failed for %s", inst.id, exc_info=True)

        # Orchestrator: if this thread was spawned by /spawn, tell the parent
        # this child just landed so it can re-evaluate its wave.
        #
        # needs_input gets its OWN label rather than being suppressed. It is
        # not a completion: `finalize_run` flips status to COMPLETED whenever
        # the model paused with a question, so calling it done would tell the
        # parent the child finished when it is actually parked. But staying
        # silent (the old behaviour) meant a child could sit on a question
        # indefinitely with nobody told: the parent's wave stalled until its
        # timeout, and the user only found out by noticing. BLOCKED lets the
        # parent, which wrote this child's brief, answer it.
        #
        # KILLED still doesn't call back: an intentional kill already returned
        # above, and a user-cancelled child is reported by the wave join as a
        # settled non-result.
        async with parent_told_last(ctx, inst, result, display_text):
            secret_scan.schedule(inst.session_id, ctx.channel_id, ctx.messenger)

            # Track API fallback spending for daily budget cap
            if result.api_fallback_used and result.cost_usd:
                ctx.store.add_fallback_cost(result.cost_usd)

            # Tier 2: scan for [BOT_CMD: /repo|/spawn] directives, the same surface
            # the chat path exposes (commands.py on_query tail). Chain/background
            # turns get the same system prompt documenting these directives, so
            # without this scan a directive emitted mid-chain was swallowed
            # silently instead of dispatched or explicitly refused by the
            # handler's gates (autopilot, depth, wave cap, budget). Local import:
            # commands imports lifecycle at module level.
            if result.result_text and not result.is_error and dispatch_directives:
                from bot.engine.directives.dispatch import _execute_bot_commands
                await _execute_bot_commands(ctx, result.result_text, source_inst=inst)

            # Check reboot request BEFORE end_task so it's queued when end_task
            # checks for pending reboots on idle.  Safe because check_reboot_request
            # just queues (no waiting): the actual reboot fires from end_task.
            await check_reboot_request(ctx, inst)
            # Self-wake: convert a [BOT_CMD: /wake] directive in this turn's output
            # (or the legacy wake file) into a thread-bound one-shot schedule, else
            # reset the runaway counter. Pass the raw result text so the directive
            # can be parsed and a turn that CLAIMED a self-wake but scheduled
            # nothing gets a notice-only heads-up instead of a silent dead-end.
            if dispatch_directives:
                await check_wake_request(ctx, inst, final_text=result.result_text,
                                         troubles=troubles)

    except asyncio.CancelledError:
        # Shutdown cancelled this task. The 30s drain in app.py keeps the
        # event loop alive long enough for us to attempt delivery.
        delivered = False
        if result is not None:
            # Result was computed — try to finalize + deliver it.
            # Guard against double-finalize if cancellation hit after
            # finalize_run() but before send_result().
            try:
                if not finalized:
                    finalize_run(ctx, inst, result)
                # Its caller reads the answer, on any path: posting it here would
                # put a judge's verdict in the thread, or the other machine's text
                # in one with nothing in front of it.
                if inst.origin not in _CALLER_READS_ORIGINS:
                    display_text = collapse_bot_directives(
                        strip_verify_blocks(result.result_text)
                    )
                    await send_result(
                        ctx, inst, _with_fallback_footer(display_text, result),
                        silent=silent, result=result,
                    )
                delivered = True
            except (asyncio.CancelledError, Exception):
                pass
        else:
            mark_interrupted(ctx, inst)
        # Only overwrite thinking message if result wasn't delivered,
        # otherwise it already shows the correct completion status.
        if not delivered:
            await edit_interrupted_card(ctx, handle, inst.id, goes_on=inst.goes_on_by_itself)
        raise

    except Exception as e:
        if not finalized:
            await fail_unfinalized(ctx, inst, handle, e, started=result is not None)
        log.error("run_instance %s raised", inst.id, exc_info=True)
        raise

    finally:
        live_state.end(inst.id)
        ctx.runner.end_task(inst.id)

def mark_interrupted(ctx: RequestContext, inst: Instance) -> None:
    """Record a run that shutdown cancelled before it produced a result."""
    inst.session_id = inst.live_session_id or inst.session_id
    inst.mark_cut_off(planned=ctx.runner.stop_is_planned)
    inst.status = InstanceStatus.FAILED
    inst.error = ORPHANED_MESSAGE
    inst.finished_at = datetime.now(timezone.utc).isoformat()
    ctx.store.update_instance(inst, critical=True)


def stopped_before_start(ctx: RequestContext, inst: Instance) -> RunResult | None:
    """The end of a run that was interrupted before it had a process, or None.

    Asked right before ``runner.run``, which forgets every earlier kill: without
    this, an interrupt while a turn is being prepared would stop nothing.
    """
    if inst.origin in BESIDE_THE_LOCK or not interrupted(ctx.channel_id):
        return None
    return RunResult(
        is_error=True, error_message="Stopped before it started",
        session_id=inst.session_id, killed_intentionally=True, kill_reason="steer",
    )


def killed_words(result: RunResult) -> tuple[str, str, str]:
    """Icon, word and state for the card of a run somebody stopped. "Steered" only
    when another message takes its place: a plain stop is a stop."""
    if result.kill_reason == "steer":
        return "", "steered", "steered"
    return "⏹", "stopped", "killed"


async def edit_progress(
    messenger: Messenger, handle: MessageHandle, text: str, state: str, instance_id: str,
) -> None:
    """Rewrite a progress card because the run changed state, and log that
    state. Heartbeats edit the card too and are left out of the event log."""
    with one_event("progress", handle.get("channel_id"), text,
                   instance_id=instance_id, data={"state": state}) as event:
        event.ids.append(handle.get("message_id"))
        event.edited(await messenger.edit_thinking(handle, text))


async def edit_interrupted_card(
    ctx: RequestContext, handle: MessageHandle | None, instance_id: str,
    *, goes_on: bool = False,
) -> None:
    if not handle:
        return
    try:
        await edit_progress(
            ctx.messenger, handle,
            f"🔄 {cut_off.GOES_ON_TEXT}" if goes_on else "Interrupted by bot restart",
            "interrupted", instance_id)
    except (asyncio.CancelledError, Exception):
        pass


async def _retire_offer(ctx: RequestContext, inst: Instance) -> None:
    source = ctx.source if ctx.source != "system" else inst.origin.value
    await choices.close_offer(ctx, ctx.channel_id, choices.close_reason(source))


async def retire_offer_after_check(ctx: RequestContext, inst: Instance) -> None:
    """Close the thread's open /choices offer now that a check turned out to be news.

    Every other turn closes it when it starts. A check that may find nothing new
    leaves the question before it standing, so it waits for the verdict.
    """
    if nothing_new.may_be(inst) and not inst.nothing_new:
        suggest.retire(ctx.store, ctx.channel_id)
        await _retire_offer(ctx, inst)


async def fail_unfinalized(
    ctx: RequestContext, inst: Instance, handle: dict | None,
    exc: BaseException, *, started: bool,
) -> None:
    """Mark a run FAILED when an exception escaped before ``finalize_run``.

    Most often the runner failing to prepare the run (worktree setup, argv
    build) before the CLI ever started. Without this the instance stays
    RUNNING in state forever and its card spins on "thinking..." (t-8954 sat
    that way for a day after _ensure_worktree raised). Callers only use it
    while the run is unfinalized: once finalized, the instance already carries
    its real status and is left alone. Shared by ``run_instance`` and the chat
    path in ``commands._execute_query``.
    """
    stage = "while finishing the run" if started else "before the run could start"
    inst.status = InstanceStatus.FAILED
    inst.error = f"Internal error {stage}: {type(exc).__name__}: {exc}"
    inst.finished_at = datetime.now(timezone.utc).isoformat()
    try:
        ctx.store.update_instance(inst, critical=True)
    except Exception:
        log.exception("could not persist failure of %s", inst.id)
    await retire_offer_after_check(ctx, inst)
    if handle:
        try:
            escaped = ctx.messenger.escape(inst.display_id())
            await edit_progress(
                ctx.messenger, handle,
                f"❌ {escaped} {_origin_label(inst.origin)}failed", "failed", inst.id,
            )
        except Exception:
            pass


@asynccontextmanager
async def starting(
    ctx: RequestContext, inst: Instance, handle: MessageHandle | None = None,
) -> AsyncIterator[None]:
    """Around whatever comes between "this run exists" and ``begin_task``.

    From ``begin_task`` on the turn's own ``try`` settles the run. Before it
    nothing did, so one failed Discord call left a run that says it is working
    for ever, with nothing behind it.
    """
    try:
        yield
    except asyncio.CancelledError:
        mark_interrupted(ctx, inst)
        await edit_interrupted_card(ctx, handle, inst.id, goes_on=inst.goes_on_by_itself)
        raise
    except Exception as exc:
        await fail_unfinalized(ctx, inst, handle, exc, started=False)
        log.error("run %s could not start", inst.id, exc_info=True)
        raise


async def first_card(ctx: RequestContext, inst: Instance, text: str) -> MessageHandle:
    """Post the card a run shows its progress on, and remember its message.

    A messenger that cannot reach Discord returns a handle without a message,
    and everything after it accepts one: the run goes on without a card. Any
    other error ends the run as failed and is raised.
    """
    async with starting(ctx, inst):
        handle = await ctx.messenger.send_thinking(
            ctx.channel_id, text, buttons=running_button_specs(inst.id),
        )
        if handle.get("message_id"):
            inst.message_ids.setdefault(ctx.platform, []).append(handle.get("message_id"))
            ctx.store.update_instance(inst)
    return handle


def _repo_has_changes(repo_path: str) -> bool:
    """Check if a repo has uncommitted changes (staged or unstaged)."""
    try:
        r = run_capture(["git", "status", "--porcelain"], cwd=repo_path, timeout=5)
        return bool(r.stdout.strip())
    except Exception:
        log.warning("Failed to check repo changes in %s", repo_path, exc_info=True)
        return False


def should_bind_session(result: RunResult) -> bool:
    """Is this turn's session_id safe to register onto the thread?

    Success always is.  A usage-limit failure also is, and must be: it is a
    pause, not an ending — _do_cooldown_retry_locked resumes that exact
    session_id, so a thread that doesn't learn it can never continue the work.

    A run whose session recovery was exhausted binds too, and for the same
    shape of reason: that flag is only ever set by a path that first PROVED
    the old id unusable — the conversation is filed on no account under any
    spelling, or its transcript will not compact — and then deliberately
    started a fresh session in its place.  Refusing here leaves the thread
    bound to an id that can never run again, so the next message resumes it,
    dies the same way, and the thread is wedged for good.  That is the
    2026-09-03 "prompt too long" failure: five consecutive runs against one
    un-compactable session, each starting from the same dead binding.

    Every other error is refused.  A crashed run can emit a FRESH session_id
    carrying none of the thread's history with nothing proven about the old
    one, and adopting that would silently amputate the conversation.

    A run that recovered onto a fresh session AND then hit the limit still
    binds — deliberately.  The old id is already unreachable at that point
    (that is what recovery exhaustion means) and the retry resumes the new
    one, so refusing here would strand the thread for a second time.
    """
    if not result.session_id:
        return False
    return (
        (not result.is_error)
        or bool(result.usage_limit_reset)
        or result.session_recovery_exhausted
    )


async def bind_thread_session(
    ctx: RequestContext, inst: Instance, session_id: str | None,
) -> None:
    """Register *session_id* as the thread's session.

    The one place that writes a finished turn's session back onto the thread.
    Every later resume path — the next user message, a self-wake, a fired
    /watch — reads ThreadInfo.session_id, so a turn that doesn't land here is
    a turn the thread can never continue.

    Callers decide eligibility; this only mutates.  The repo_name is passed so
    the platform wrapper can refuse a rebind that crosses the thread's bound
    repo (see bot.discord.forums.set_thread_session — RebindResult).
    """
    if not session_id:
        return
    # Non-Discord platforms track one global active session; Discord threads
    # are isolated and carry their own via ctx.session_id.
    if not ctx.session_id:
        ctx.store.active_session_id = session_id
    if ctx.on_session_resolved:
        await ctx.on_session_resolved(session_id, inst.repo_name or None)


async def backfill_thread_session(ctx: RequestContext, inst: Instance) -> bool:
    """Give a sessionless thread the session this run just used.  Never rebinds.

    For the paths that call run_instance directly instead of going through
    commands._execute_query: the cooldown auto-retry, /retry, the Retry button,
    "continue on pay-per-use", and /bg and /release (a /bg build is refused
    below because it runs in a worktree).  run_instance deliberately does not bind: a
    workflow step's session belongs to the step, not the conversation — so
    without this a thread that is already sessionless stays that way, and every
    later resume path (the next message, a self-wake, a fired /watch) has
    nothing to resume.  The pay-per-use button is the sharpest case: it is the
    manual twin of the cooldown retry, fired from the very usage-limit card
    whose lost binding this whole change exists to fix.

    FILL A GAP, NEVER REBIND.  Each of those callers can also be pointed at a
    workflow step or at an instance that belongs to another thread, and
    rebinding from here would let one of those amputate a thread's chat
    history.  Writing only into an EMPTY binding cannot lose anything.
    Worktree builds are excluded on top of that: a build runs its own session
    inside an isolated checkout and must not become a thread's chat session
    even when the slot is free.

    Returns True iff it wrote.  Never raises — a failed state write must not be
    able to cost the caller its run or its answer.
    """
    if not inst.session_id or inst.worktree_path:
        return False
    # resolve_session_id is wired only by attach_session_callbacks, so its
    # absence is a faithful "this context isn't thread-bound" — nothing to
    # fill.  Its value is read live off ThreadInfo, so this is the current
    # binding, not a stale copy taken before the run.
    if ctx.resolve_session_id is None or ctx.resolve_session_id():
        return False
    try:
        await bind_thread_session(ctx, inst, inst.session_id)
        return True
    except Exception:
        log.exception("Failed to backfill thread session from %s", inst.id)
        return False


def note_fresh_session(ctx: RequestContext, inst: Instance, session_id: str | None) -> None:
    """Put the session of a run that starts fresh with a summary on its thread, as
    soon as it has one.

    Not at the end and not by ``should_bind_session``: a new session that was
    killed or failed has the owner's message in it and the old one does not.
    """
    if not (inst.fresh_from and session_id and ctx.on_fresh_session):
        return
    try:
        if ctx.on_fresh_session(inst, session_id):
            ctx.session_id = session_id
    except Exception:
        log.exception("Could not put the fresh session of %s on its thread", inst.id)


DECIDED_AWAY_MARKER = "decided while you were away"


def finalize_run(ctx: RequestContext, inst: Instance, result: RunResult) -> None:
    """Apply RunResult to Instance and persist."""
    if result.interrupted:
        inst.mark_cut_off(planned=ctx.runner.stop_is_planned)
        if cut_off.cut_twice(inst):
            result.error_message = cut_off.STOPPED_TEXT
    if inst.cut_off != "waiting":
        inst.replay_entry = None  # only a run that goes on needs its message again
    # Defense in depth: a synthetic RunResult from refuse-to-spawn or an
    # error path may carry session_id=None even though the instance has a
    # valid prior session.  Don't clobber it — that's exactly the t-3452
    # poisoning that caused the cooldown retry to forget which session
    # to resume.
    if result.session_id:
        inst.session_id = result.session_id
    elif inst.fresh_from and not inst.session_id:
        inst.session_id = inst.live_session_id  # a Retry goes on in it, as the thread does
    note_fresh_session(ctx, inst, inst.session_id)
    inst.cost_usd = result.cost_usd
    inst.duration_ms = result.duration_ms
    inst.tools_used = result.tools_used
    inst.num_turns = result.num_turns
    inst.input_tokens = result.input_tokens
    inst.output_tokens = result.output_tokens
    # Prefer the final streamed usage — falls back to anything the live
    # callbacks already wrote when the result event omits usage.
    if result.context_tokens:
        inst.context_tokens = result.context_tokens
        inst.cache_read_tokens = result.cache_read_tokens
        inst.cache_creation_tokens = result.cache_creation_tokens
    if result.model:
        inst.context_model = result.model
    inst.needs_input = result.needs_input
    inst.finished_at = datetime.now(timezone.utc).isoformat()
    # A quiet hours turn that made calls on the owner's behalf lists them under
    # this line (config.QUIET_HOURS_BLOCK). The Needs you list shows the thread
    # until someone writes there (bot/engine/waiting.py, decided_away).
    if inst.quiet_hours and not result.is_error:
        inst.decided_away = DECIDED_AWAY_MARKER in (result.result_text or "").lower()
    # Carry path-poisoning hits onto the Instance so workflows.py (which
    # only sees Instance, not RunResult) can enrich the zero-diff halt
    # notice with which paths the model tried to edit in the main repo.
    if result.path_poisoning:
        inst.path_poisoning = list(result.path_poisoning)

    # Detect session context flags (plan/code) from this instance or siblings
    tools = set(result.tools_used)
    plan_tools = {"EnterPlanMode"}

    if (plan_tools & tools) or inst.origin in PLAN_ORIGINS or inst.mode == "plan":
        inst.plan_active = True
        log.debug("%s plan_active=True (tools=%s, origin=%s, mode=%s)",
                  inst.id, plan_tools & tools, inst.origin.value, inst.mode)
    if CODE_CHANGE_TOOLS & tools:
        inst.code_active = True
    elif "Agent" in tools and inst.repo_path:
        # Subagents (Agent tool) can make edits that don't appear in parent's
        # tools_used. Check git for actual uncommitted changes in the repo.
        # Use worktree path when available (worktree builds isolate changes there).
        inst.code_active = _repo_has_changes(inst.worktree_path or inst.repo_path)

    # Inherit flags from session siblings if not already set
    if inst.session_id and not (inst.plan_active and inst.code_active):
        for sibling in ctx.store.list_instances():
            if sibling.session_id == inst.session_id:
                if sibling.plan_active:
                    inst.plan_active = True
                if sibling.code_active:
                    inst.code_active = True
                if inst.plan_active and inst.code_active:
                    break

    if result.is_error and not result.needs_input:
        if result.killed_intentionally:
            # User-initiated kill (Steer / resolve-cancel via kill_and_wait).
            # Render as KILLED so the embed is suppressed by run_instance,
            # but preserve the underlying error_message so /log and history
            # still surface a real crash that happened to coincide with the
            # kill window (Windows in particular cannot distinguish on
            # returncode — see runner._stream_output for the rationale).
            inst.status = InstanceStatus.KILLED
            inst.error = humanize_failure(result.error_message or None)
        else:
            inst.status = InstanceStatus.FAILED
            inst.error = humanize_failure(
                result.error_message or result.result_text
            )
    else:
        inst.status = InstanceStatus.COMPLETED

    quiet_runs = nothing_new.decide(ctx, inst, result)
    ctx.store.update_instance(inst, critical=True)

    if result.cost_usd:
        ctx.store.add_cost(result.cost_usd)

    # The other machine's text and answers about a repo stop here. A later session's
    # prompt quotes history, and the evals quote results.
    if inst.origin in PEER_ORIGINS:
        return

    # No failure to learn from or to list: the run that carries it on is the one
    # that ends, and has its own line.
    if inst.goes_on_by_itself:
        return

    # Append to persistent session history log (best-effort)
    _log_history(ctx, inst, result.result_text, quiet_runs)

    # Run session evaluation (best-effort, never blocks).
    # evaluate_instance reads result text from inst.result_file so we don't
    # need to plumb result_text through.
    try:
        from bot.engine.eval import evaluate_instance
        evaluate_instance(inst)
    except Exception:
        log.debug("Eval failed for %s", inst.id, exc_info=True)


# Origins that are internal auto-loop iterations — not useful in history
_SKIP_HISTORY_ORIGINS = frozenset({
    InstanceOrigin.REVIEW_PLAN,
    InstanceOrigin.APPLY_REVISIONS,
    InstanceOrigin.PLAN_CHECK,
    InstanceOrigin.PLAN_CHECK_APPLY,
    InstanceOrigin.PEER_ANSWER,
    InstanceOrigin.PEER_DELIVERY,
    InstanceOrigin.RECAP,
})


def _log_history(
    ctx: RequestContext, inst: Instance, result_text: str | None = None,
    quiet_runs: list[str] | None = None,
) -> None:
    """Append a session history entry for completed/failed instances.

    ``quiet_runs`` are the runs of a check that found nothing new, this one and the
    tries before it, whose lines are in the file already.

    Skips internal auto-loop origins (review_plan, apply_revisions) unless
    they failed — failures are always logged.
    """
    if inst.status not in (InstanceStatus.COMPLETED, InstanceStatus.FAILED):
        return
    # Not even when they failed: a failure's text can quote the other machine.
    if inst.origin in PEER_ORIGINS:
        return
    # Skip noisy intermediate steps (unless they failed)
    if (inst.origin in _SKIP_HISTORY_ORIGINS
            and inst.status != InstanceStatus.FAILED):
        return

    # Redact before cutting, everywhere below: half a key is no longer
    # recognised as one, and this file is read again by the app and by prompts.
    # Build summary: prefer error for failures, result text for successes
    summary = ""
    if inst.status == InstanceStatus.FAILED:
        summary = redact_secrets(inst.error or "")[:300]
    elif result_text:
        summary = redact_secrets(strip_verify_blocks(result_text).strip())[:300]

    # For workflow steps (build, done, etc.), the prompt is a canned string.
    # Traverse parent chain to find the root instance's prompt (the user's question).
    topic = redact_secrets(inst.prompt or "")[:200]
    if inst.origin != InstanceOrigin.DIRECT and inst.parent_id:
        parent = ctx.store.get_instance(inst.parent_id)
        for _ in range(10):  # max chain depth
            if not parent or not parent.parent_id:
                break
            parent = ctx.store.get_instance(parent.parent_id)
        if parent and parent.prompt:
            topic = redact_secrets(parent.prompt)[:200]

    entry = {
        "id": inst.id,
        "thread_id": ctx.channel_id,
        "repo": inst.repo_name or "",
        "topic": topic,
        "status": inst.status.value,
        "started": inst.created_at,
        "finished": inst.finished_at,
        "summary": summary,
        "cost": f"${inst.cost_usd:.4f}" if inst.cost_usd else None,
        "branch": inst.branch,
        "mode": inst.mode,
        "origin": inst.origin.value if inst.origin else "direct",
    }
    if quiet_runs:
        entry |= {"nothing_new": True, "runs": quiet_runs}
    history_mod.append_entry(entry)


def make_progress_callbacks(
    ctx: RequestContext,
    inst: Instance,
    handle: MessageHandle,
    verbose: int = 1,
):
    """Create the on_progress, on_stall, heartbeat, on_recovery and
    on_context_reset closures.

    The latest ``message.usage`` is cached at closure scope so the context
    footer persists across the 5s throttle on_progress and the 10s heartbeat
    without flickering.
    """
    last_update = [0.0]
    start_time = asyncio.get_event_loop().time()
    # (text, buttons, footer, severity) of the last edit sent or in flight.
    last_sent: list[tuple | None] = [None]
    is_stalled = [False]
    last_activity = ["processing..."]  # tracks last known tool activity
    has_real_activity = [False]  # False until on_progress sees a real event
    latest_usage: list[dict | None] = [None]
    near_limit_applied = [False]  # tracks current near-limit tag state
    context_pct: list[int | None] = [None]  # of the context window, 0-100
    mode_tag = f"[{inst.mode}] " if inst.mode and inst.mode != "explore" else ""
    # Model shown in the live header. Starts as the model the run *would*
    # use (last known from a prior resume, else the provider's own
    # resolution — Claude and Cursor route differently); _compute_footer
    # overwrites it with the model the CLI actually reports as soon as the
    # first assistant event arrives, so a limit-failover downgrade
    # self-corrects within one edit cycle.
    model_tag = [short_model_label(
        inst.context_model or get_provider(config.PROVIDER).default_model(inst)
    )]

    def _elapsed() -> str:
        return format_elapsed(asyncio.get_event_loop().time() - start_time)

    def _compute_footer() -> tuple[str | None, str | None]:
        """Render footer text + severity from cached usage. (None, None) if empty.

        Side effect: mirrors the live ``context_tokens`` and ``context_model``
        onto ``inst`` so the result embed and persisted state reflect the last
        live value even if no result event arrives (e.g. killed run). Cache
        token totals are intentionally NOT written here — they're sums computed
        by ``parser.extract_result`` from the events captured up to stream end.
        Killed runs therefore receive a partial sum covering the events
        processed before the kill; analytics needing complete totals should
        filter to ``status == 'completed'``.
        """
        usage = latest_usage[0]
        if not usage:
            return None, None
        tokens = context_tokens_from_usage(usage)
        if tokens <= 0:
            return None, None
        model = usage.get("model") if isinstance(usage, dict) else None
        text, pct = format_context_footer(tokens, model, inst.repo_path)
        if not text:
            return None, None
        context_pct[0] = round(pct * 100)
        severity = None
        fullness = context_fullness(tokens, model, inst.repo_path)
        if fullness >= 0.95:
            severity = "crit"
        elif fullness >= NEARLY_FULL:
            severity = "warn"
        # context_tokens is a snapshot (current context-window size) — safe to
        # update live. cache_read/creation are session totals owned solely by
        # parser.extract_result at completion; writing per-call snapshots here
        # would corrupt the totals if the session crashes before finalization.
        inst.context_tokens = tokens
        if isinstance(model, str):
            inst.context_model = model
            model_tag[0] = short_model_label(model)
        return text, severity

    def _header(escaped_id: str, activity: str) -> str:
        """Live status line: `🔄 [build] t-6113 · Fable 5 — activity (12s)`."""
        model_bit = ""
        if model_tag[0]:
            model_bit = f" · {ctx.messenger.escape(model_tag[0])} —"
        return f"🔄 {mode_tag}{escaped_id}{model_bit} {activity} ({_elapsed()})"

    stop_buttons = running_button_specs(inst.id)

    def _log_state(state: str, text: str = "") -> None:
        event_log.record("progress", handle.get("channel_id"), text, instance_id=inst.id,
                         message_id=handle.get("message_id"), data={"state": state})

    async def _edit(text: str, buttons=None, *, footer=None, severity=None):
        # Skip an edit that would change nothing on the card. Buttons are part
        # of the comparison (ButtonSpec is a dataclass, so == is by value):
        # every caller passes them, and treating "has buttons" as "always
        # changed" sent a real PATCH on every heartbeat.
        edit = (text, buttons, footer, severity)
        if edit == last_sent[0]:
            return
        # Claimed before the await: the heartbeat and the stream reader both
        # edit this card, and one stuck in a 429 backoff must not let the
        # other send the same PATCH behind it.
        previous = last_sent[0]
        last_sent[0] = edit
        try:
            # A heartbeat is not an event: only _log_state is.
            with event_log.covered():
                await ctx.messenger.edit_thinking(
                    handle, text, buttons, footer=footer, severity=severity,
                )
        except Exception:
            # Not sent, so forget it and let the next identical edit retry,
            # unless a newer edit has claimed the card since.
            if last_sent[0] is edit:
                last_sent[0] = previous

    async def _maybe_pin_warning() -> None:
        """Fire once per session when context first crosses 95%."""
        if inst.warning_pinned:
            return
        inst.warning_pinned = True
        try:
            ctx.store.update_instance(inst)
        except Exception:
            log.debug("Failed to persist warning_pinned for %s", inst.id, exc_info=True)
        try:
            await ctx.messenger.send_text(
                ctx.channel_id,
                (
                    f"`{inst.display_id()}` context is ≥95% — consider wrapping up "
                    "or starting a fresh session before the model degrades."
                ),
            )
        except Exception:
            log.debug("Failed to send 95%% warning for %s", inst.id, exc_info=True)

    async def _dispatch_severity(severity: str | None) -> None:
        """Fire time-critical severity signals — runs outside the 5s edit throttle
        so tag + pinned-warning never lag behind a rapid context spike, and the
        tag clears immediately if context drops (e.g. after compaction)."""
        want = severity in ("warn", "crit")
        if want != near_limit_applied[0]:
            near_limit_applied[0] = want
            asyncio.create_task(_try_apply_near_limit(ctx, inst, want))
        if severity == "crit":
            await _maybe_pin_warning()

    async def on_progress(message: str, detail: str = "", *, usage: dict | None = None):
        if is_stalled[0]:
            _log_state("recovered")
        is_stalled[0] = False
        if usage is not None:
            latest_usage[0] = usage
        # Always track latest activity (even if throttled); empty message is a
        # usage-only refresh — keep prior activity.
        if message:
            display = detail if verbose >= 2 and detail else message
            last_activity[0] = display
            has_real_activity[0] = True
        # Compute footer + dispatch severity BEFORE both the verbose gate and
        # the visible-edit throttle — safety signals (near-limit tag, 95%
        # warning) must fire regardless of display preference and must not
        # lag by up to 5s behind a rapid context spike.
        footer, severity = _compute_footer()
        note_fresh_session(ctx, inst, inst.live_session_id)
        # Before the first await, the verbose gate and the throttle: the live
        # state follows every step, whatever the card shows.
        live_state.progress(inst.id, message, context_pct[0])
        await _dispatch_severity(severity)
        if verbose == 0:
            return
        now = asyncio.get_event_loop().time()
        if now - last_update[0] < 5:
            return
        last_update[0] = now
        escaped = ctx.messenger.escape(inst.display_id())
        escaped_display = ctx.messenger.escape(last_activity[0])
        await _edit(
            _header(escaped, escaped_display),
            buttons=stop_buttons,
            footer=footer,
            severity=severity,
        )

    async def on_stall(instance_id: str, snapshot=None):
        live_state.stalled(inst.id)
        newly_stalled = not is_stalled[0]
        is_stalled[0] = True
        escaped = ctx.messenger.escape(inst.display_id())
        footer, severity = _compute_footer()
        await _dispatch_severity(severity)
        head = (
            f"{escaped} quiet for {config.STALL_TIMEOUT_SECS}s "
            f"— /kill if stuck ({_elapsed()})"
        )
        lines = [head]
        # Diagnostic line — added when the runner passes a StallSnapshot.
        # Tells you at a glance whether the CLI is busy (CPU>0, possibly
        # waiting on Anthropic if HTTPS conns are open) or genuinely idle.
        diag_line = ""
        if snapshot is not None and hasattr(snapshot, "summary_line"):
            try:
                diag_line = snapshot.summary_line()
            except Exception:
                diag_line = ""
        if diag_line:
            lines.append(f"Diagnostic: {ctx.messenger.escape(diag_line)}")
        if has_real_activity[0]:
            activity = " ".join(last_activity[0].split())
            if len(activity) > 120:
                activity = activity[:117] + "..."
            lines.append(f"Last activity: {ctx.messenger.escape(activity)}")
        else:
            lines.append("Last activity: no events yet")
        text = "\n".join(lines)
        if newly_stalled:
            _log_state("stalled", text)
        await _edit(
            text,
            buttons=stall_button_specs(instance_id),
            footer=footer,
            severity=severity,
        )

    async def heartbeat():
        await asyncio.sleep(3)
        while True:
            if not is_stalled[0]:
                escaped = ctx.messenger.escape(inst.display_id())
                activity = ctx.messenger.escape(last_activity[0])
                footer, severity = _compute_footer()
                await _dispatch_severity(severity)
                await _edit(
                    _header(escaped, activity),
                    buttons=stop_buttons,
                    footer=footer,
                    severity=severity,
                )
            await asyncio.sleep(10)

    # Layer 4 of t-3541: when the runner's Layer 3 recovery silently clears
    # session_id, post a visible thread warning so the user understands why
    # context just vanished.  Without this, a recovery looks identical to a
    # normal turn and the next "code disappeared" panic has no explanation.
    recovery_warned = [False]

    async def on_recovery(
        reason: str,
        lost_session_id: str | None,
        worktree_path: str | None,
    ) -> None:
        # Fire at most once per session even if recovery fires multiple
        # times (defensive — Layer 3 only runs once per error_text but
        # nothing prevents re-entry across retries).
        if recovery_warned[0]:
            return
        recovery_warned[0] = True
        sid_tail = (lost_session_id or "")[-8:] or "(none)"
        path = worktree_path or inst.repo_path or "(unknown)"
        # Trim CLI error to one line so the message stays compact, and
        # strip backticks so the inline-code wrapping below can't be
        # broken by an error message that happens to contain one.
        reason_line = (reason or "session not found").splitlines()[0][:200]
        reason_line = reason_line.replace("`", "'")
        path_safe = path.replace("`", "'")
        # Two callers, two different endings. Layer 3 hands the user a thread
        # that will start fresh on their NEXT message; the context-overflow
        # recovery has already started the replacement run and is carrying on
        # with this turn. Telling an overflow user to re-state their request
        # would have them repeat work that is running in front of them.
        if is_context_overflow_error(reason or ""):
            tail = (
                "The work is continuing now in a fresh session, primed with "
                "this thread's recent messages — but it no longer has the "
                "earlier conversation verbatim, so re-state anything that "
                "matters if it looks like it lost the thread."
            )
        else:
            tail = (
                "Your next message will start with fresh context — "
                "re-state what you want it to do."
            )
        try:
            await ctx.messenger.send_text(
                ctx.channel_id,
                (
                    f"**Session context lost — recovery respawn**\n"
                    f"`{inst.display_id()}` lost its conversation history.\n"
                    f"• Session id: `…{sid_tail}`\n"
                    f"• Worktree:   `{path_safe}`\n"
                    f"• Reason:     `{reason_line}`\n"
                    f"\n"
                    f"{tail}"
                ),
            )
        except Exception:
            log.debug(
                "Failed to send recovery warning for %s",
                inst.id,
                exc_info=True,
            )

    # Context-overflow recovery: the runner is about to abandon a session whose
    # transcript will not compact and start a fresh one in its place.  It asks
    # here for something to hand the replacement, because the thread's history
    # lives in the platform layer, not in the runner.
    #
    # mode="resume" rather than "cold" — the ~12K-token budget exists for
    # exactly this shape of loss (the verbatim exchange is gone but the thread
    # is mid-task), where the ~500-token cold brief is meant for a thread that
    # has barely started.  It bypasses the cache by construction, so a briefing
    # built here reflects the messages that landed while the dead session was
    # still being retried.
    #
    # What comes back is a ready-to-prepend BLOCK, not the bare digest: the
    # same preamble + "---" separator that commands._execute_query wraps a
    # briefing in (config.prime_preamble).  That wrapper is not decoration.
    # The quoted blocks are the user's own earlier messages, and a session
    # handed them unframed reads them as live instructions and re-runs work
    # nobody asked for -- the worst possible answer for a recovery whose whole
    # premise is "your predecessor's edits are already on disk".  The runner
    # glues this in front of the prompt verbatim, so the separator the
    # preamble promises has to be part of it.
    async def on_context_reset() -> str | None:
        if ctx.maybe_prime_briefing is None:
            return None
        try:
            briefing = await ctx.maybe_prime_briefing("resume")
        except Exception:
            log.exception(
                "Context-reset briefing failed for %s", inst.id,
            )
            return None
        if not briefing:
            return None
        preamble = config.prime_preamble(config.PRIME_SITUATION_LOST)
        return f"{preamble}\n\n{briefing}\n\n---"

    return on_progress, on_stall, heartbeat, on_recovery, on_context_reset


async def _try_apply_near_limit(
    ctx: RequestContext, inst: Instance, apply: bool,
) -> None:
    """Fire-and-forget: apply or clear the conversation's near-limit marker."""
    try:
        await ctx.messenger.set_near_limit(ctx.channel_id, apply)
    except Exception:
        log.debug("near-limit tag update failed for %s", inst.id, exc_info=True)


# Only a completed Build (the [Build It] button) parks a branch on
# Merge/Discard for the auto-merge veto to pick up. Deliberately narrow:
# DIRECT would fire on any freeform message that completes in a build thread
# (the user is likely still iterating), and VERIFY completes regardless of
# its pass/fail verdict — auto-merging a *failed* standalone verify would push
# broken code. Verified auto-ship goes through /chain (ship preset), which
# runs verify before merge. Chain steps are excluded separately via the
# active-chain guard.
_AUTO_MERGE_ORIGINS = {
    InstanceOrigin.BUILD,
}


async def _maybe_schedule_auto_merge(
    ctx: RequestContext, inst: Instance, result: RunResult | None,
) -> None:
    """Schedule an auto-merge veto for a parked build branch (opt-in repos).

    Fires only when: the run completed, left a build branch, isn't part of an
    active chain, the agent didn't pause with a question, and the repo's
    ``.claude/workflow.json`` autonomy is ``merge`` or ``ship``. Posts a
    "merging in N min — Hold" notice; the autonomy loop in bot/autonomy.py performs the
    actual merge at the deadline unless Held. Deduped per session so a
    build→verify sequence doesn't stack two countdowns.
    """
    if inst.status != InstanceStatus.COMPLETED or not inst.branch:
        return
    if inst.origin not in _AUTO_MERGE_ORIGINS:
        return
    # TODO: needs_input only catches the CLI's own question tool. A question
    # asked in prose ("want me to merge?") is not detected, so this can still
    # schedule a merge under an open question, and that gap is why autonomy
    # stays opt-in for Build-button runs (see study/findings, held branches).
    if result is not None and result.needs_input:
        return
    if ctx.store.get_autopilot_chain(inst.session_id):
        return
    # Dedup: one countdown per session.
    if ctx.store.get_scheduled_merge_by_session(inst.session_id):
        return

    from bot.engine.workflows import load_workflow_policy
    policy = load_workflow_policy(
        inst.repo_path, sandboxed=sandbox.instance_confined(ctx.store, inst),
    )
    if policy["autonomy"] not in ("merge", "ship"):
        return

    veto = policy["merge_veto_minutes"]
    merge_at = (datetime.now(timezone.utc) + timedelta(minutes=veto)).isoformat()
    ctx.store.set_scheduled_merge(
        inst.id,
        session_id=inst.session_id,
        channel_id=ctx.channel_id,
        repo_name=inst.repo_name,
        branch=inst.branch,
        merge_at=merge_at,
    )
    try:
        await ctx.messenger.send_text(
            ctx.channel_id,
            f"Auto-merging `{inst.branch}` in {veto} min — tap **Hold** to keep "
            f"it open for review. (This repo is set to auto-{policy['autonomy']}.)",
            buttons=[[ButtonSpec("Hold", f"hold_merge:{inst.id}")]],
            silent=True,
        )
    except Exception:
        log.debug("Failed to post auto-merge notice for %s", inst.id, exc_info=True)


def _is_marker_only_unattended(
    ctx: RequestContext,
    inst: Instance,
    display_text: str,
    result: RunResult | None,
) -> bool:
    """True for an unattended turn that succeeded and said nothing but the marker.

    *display_text* is the already-stripped copy, so empty means nothing was
    left for the user once [TURN_COMPLETE] came out. A failed turn, a
    user-typed turn, or an empty reply without the marker keeps the summary
    card: those are not a deliberate silence.
    """
    if getattr(ctx, "source", None) not in ("wake", "cooldown"):
        return False
    if inst.status != InstanceStatus.COMPLETED:
        return False
    if result is None or result.is_error:
        return False
    if (display_text or "").strip():
        return False
    return has_turn_complete_marker(result.result_text or "")


def _result_event_data(
    inst: Instance, meta: dict, buttons: list, silent: bool, mention_uid: str | None,
) -> dict:
    """What the event log keeps next to a result's text."""
    data: dict = {
        "status": inst.status.value if inst.status else None,
        "origin": inst.origin.value, "mode": inst.mode,
        "result_file": inst.result_file, "meta": public_meta(meta),
    } | send_data(buttons, silent, mention_uid)
    if inst.error:
        data["error_text"] = inst.error
    return data


# Room for the small print of a check, under Discord's 2000 characters.
_QUIET_MAX = 1800


def _small_print(text: str) -> str:
    """``-#`` in front of every line outside a code block, where it would show."""
    lines, fenced = [], False
    for line in text.splitlines():
        if line.lstrip().startswith("```"):
            fenced = not fenced
            lines.append(line)
        elif fenced or not line.strip() or line.startswith("-# "):
            lines.append(line)
        else:
            lines.append(f"-# {line}")
    if fenced:
        lines.append("```")
    return "\n".join(lines)


async def _send_quietly(ctx: RequestContext, inst: Instance, text: str) -> None:
    """What a check that found nothing new has to say: one message in small print, no
    buttons and no ping. The card before it keeps its place and its buttons."""
    text, hidden = redact_report(text, detail=_owner_detail(ctx, inst))
    if hidden:
        _remember_hidden(ctx, inst, hidden)
    shown = text.strip()
    if len(shown) > _QUIET_MAX:
        shown = shown[:_QUIET_MAX].rsplit("\n", 1)[0] + "\n..."
    shown = _small_print(f"Checked, nothing new\n{shown}")
    with one_event(
        "result", ctx.channel_id, text, instance_id=inst.id, source=ctx.source,
        data=_result_event_data(inst, {}, [], True, None) | {"shape": "quiet"},
    ) as sent:
        try:
            for piece in ctx.messenger.chunk_message(ctx.messenger.markdown_to_markup(shown)):
                msg_id = await ctx.messenger.send_text(ctx.channel_id, piece, None, True)
                sent.ids.append(msg_id)
                if msg_id:
                    inst.message_ids.setdefault(ctx.platform, []).append(msg_id)
        except Exception:
            # What the caller does next must not hang on this line: the wake or
            # watch that makes it look again is still to be planned.
            log.exception("Failed to say that %s found nothing new", inst.id)
            sent.data |= {"delivered": False}
    ctx.store.update_instance(inst)


async def send_result(
    ctx: RequestContext,
    inst: Instance,
    result_text: str,
    silent: bool = False,
    result: RunResult | None = None,
    choices: list[str] | None = None,
) -> str | None:
    """Send result to channel: short inline, long as summary + file.

    ``choices`` puts a /choices row on the card (completed results only).
    Returns the id of the message carrying the buttons when ``choices`` made
    it onto one, else None: the caller records an offer only for a message
    that really shows it, never for the suppressed or fallback shapes.
    """
    if inst.status != InstanceStatus.COMPLETED:
        choices = None
    button_msg_id: str | None = None
    if _is_marker_only_unattended(ctx, inst, result_text, result):
        # A system-fired turn (scheduled nudge, self-wake, cooldown retry)
        # that chose to say nothing: its whole reply was [TURN_COMPLETE].
        # The empty-text branch below would post a summary card for it, which
        # in a thread a non-developer reads is a bare engine marker plus build
        # buttons. The "done" status line already shows the turn ran.
        log.info(
            "send_result: marker-only unattended turn %s (source=%s), "
            "result card suppressed", inst.id, ctx.source,
        )
        ctx.store.update_instance(inst)
        return None
    if inst.nothing_new:
        await _send_quietly(ctx, inst, result_text)
        return None
    has_chain = bool(ctx.store.get_autopilot_chain(inst.session_id))
    # Stamp the JSONL uuid on every chunk we send so the Branch button can
    # locate the fork point.  Only the last chunk renders the button (buttons
    # are gated to is_last below), but stamping all chunks is harmless.
    last_uuid = result.last_assistant_uuid if result else None
    sent: Pieces  # the one event for whatever goes out below

    def _record_msg(msg_id: str) -> None:
        sent.ids.append(msg_id)
        if msg_id:
            inst.message_ids.setdefault(ctx.platform, []).append(msg_id)
            if last_uuid:
                inst.jsonl_uuid_by_msg_id[str(msg_id)] = last_uuid
        elif last_uuid and isinstance(msg_id, Owed):
            msg_id.piece["answer"] = last_uuid      # for when it has an id

    buttons = action_button_specs(
        inst, has_autopilot_chain=has_chain, choices=choices,
    )

    # Mention user on final result embed (no pending chain steps).
    mention_uid = ctx.user_id if not has_chain else None

    if result_text:
        result_text, hidden = redact_report(result_text, detail=_owner_detail(ctx, inst))
        if hidden:
            _remember_hidden(ctx, inst, hidden)
    whole_text = result_text  # before a finalize card or a preview reduces it

    # Pass structured metadata for Discord embeds
    meta = {"_status": inst.status.value, "_mode": inst.mode} if inst.status else {}
    dur = format_duration(inst.duration_ms) if inst.duration_ms else None
    if dur:
        meta["Duration"] = dur
    if inst.num_turns:
        meta["Turns"] = str(inst.num_turns)
    total_tokens = inst.input_tokens + inst.output_tokens
    if total_tokens:
        meta["Tokens"] = format_tokens(total_tokens)
    if inst.cost_usd:
        meta["Cost"] = f"${inst.cost_usd:.4f}"
    if inst.branch:
        meta["Branch"] = inst.branch
    meta["Mode"] = mode_name(inst.mode)
    if inst.worktree_path:
        session_loc = f"worktree: {inst.branch or '?'}"
    else:
        session_loc = "master"
    model_label = short_model_label(inst.context_model or inst.model)
    if model_label:
        session_loc = f"{model_label} · {session_loc}"
    meta["_session_loc"] = session_loc
    if inst.deferred_revisions:
        meta["_deferred_revisions"] = inst.deferred_revisions

    # Parse structured finalize output for commit/done/release origins
    is_finalize = inst.origin in (
        InstanceOrigin.COMMIT, InstanceOrigin.DONE, InstanceOrigin.RELEASE,
    )
    finalize_info = None
    if is_finalize and result_text and inst.status == InstanceStatus.COMPLETED:
        finalize_info = parse_finalize_output(result_text)
        if finalize_info:
            # Strip the raw summary block from result_text
            result_text = strip_summary_block(result_text)
            meta["_finalize"] = finalize_info
            if _end_card_follows(inst):
                # The end card (bot/engine/recap.py) carries the changelog,
                # version and run facts this card would repeat.
                log.info("send_result: %s card left to the end card", inst.id)
                inst.card_left_out = True
                ctx.store.update_instance(inst)
                return None

    with one_event(
        "result", ctx.channel_id, whole_text or inst.error or inst.summary or "",
        instance_id=inst.id, source=getattr(ctx, "source", ""),
        data=_result_event_data(inst, meta, buttons, silent, mention_uid),
    ) as sent:
        try:
            if inst.status == InstanceStatus.FAILED or not result_text or finalize_info:
                # Failed/empty results use summary embed; finalize results use rich embed
                inst.result_collapsed = False   # no Expand button on this shape
                formatted = format_result_md(inst)
                markup = ctx.messenger.markdown_to_markup(formatted)
                msg_id = await ctx.messenger.send_result(
                    ctx.channel_id, markup, metadata=meta,
                    buttons=buttons, silent=silent,
                    mention_user_id=mention_uid,
                )
                _record_msg(msg_id)
                button_msg_id = msg_id
                sent.data |= {"shape": "finalize" if finalize_info else "summary"}

            elif len(result_text) <= config.RESULT_INLINE_MAX:
                inst.result_collapsed = False
                sent.data |= {"shape": "inline"}
                result_text = append_footer(
                    result_text, format_inline_meta_line(inst, session_loc),
                )
                markup = ctx.messenger.markdown_to_markup(result_text)
                chunks = ctx.messenger.chunk_message(markup)
                # Prepend mention to first chunk so user gets pinged.
                # Force non-silent only for the chunk carrying the mention.
                mention = ctx.messenger.format_mention(mention_uid) if mention_uid else None
                for i, chunk in enumerate(chunks):
                    is_last = i == len(chunks) - 1
                    text = chunk
                    chunk_silent = silent
                    # First choice is the top of the answer; failing that, the end
                    # of the last chunk. A chunk that filled to the 2000-char cap
                    # has no room for the mention, and that got likelier the moment
                    # the inline ceiling went up -- without the second try, a full
                    # first chunk means a message containing nothing but "@user".
                    if mention and (i == 0 or is_last):
                        combined = (
                            f"{mention}\n{chunk}" if i == 0 else f"{chunk}\n{mention}"
                        )
                        if len(combined) <= 2000:
                            text = combined
                            mention = None  # consumed
                            chunk_silent = False
                    msg_id = await ctx.messenger.send_text(
                        ctx.channel_id, text,
                        buttons if is_last else None, chunk_silent,
                    )
                    _record_msg(msg_id)
                    if is_last:
                        button_msg_id = msg_id
                # Mention fit in neither end: send it separately
                if mention:
                    sent.ids.append(await ctx.messenger.send_text(
                        ctx.channel_id, mention, silent=False,
                    ))

            else:
                inst.result_collapsed = True
                expand_buttons = action_button_specs(
                    inst, show_expand=True, choices=choices,
                )
                sent.data |= {"shape": "preview", "buttons": buttons_data(expand_buttons)}
                formatted = format_result_md(inst, preview=result_text)
                markup = ctx.messenger.markdown_to_markup(formatted)
                msg_id = await ctx.messenger.send_result(
                    ctx.channel_id, markup, metadata=meta,
                    buttons=expand_buttons, silent=silent,
                    mention_user_id=mention_uid,
                )
                _record_msg(msg_id)
                button_msg_id = msg_id

        except Exception:
            log.exception("Failed to send result for %s", inst.id)
            sent.data |= {"delivered": False, "fallback": True}
            try:
                error_text = inst.error or inst.summary or "Result delivery failed"
                msg_id = await ctx.messenger.send_text(
                    ctx.channel_id,
                    f"{inst.display_id()}: {error_text[:500]}",
                    silent=silent,
                )
                _record_msg(msg_id)
            except Exception:
                log.exception("Last-resort notification also failed for %s", inst.id)
            button_msg_id = None  # the fallback text carries no buttons

    ctx.store.update_instance(inst)
    return button_msg_id if (choices and went_out(button_msg_id)) else None


def _drop_stale_reboot() -> None:
    """Remove a deferred reboot nobody took up within ``REBOOT_DEFERRED_TTL_SECS``.

    With an error in the log, so a dropped intent can be traced. One without a
    readable time goes as well: nothing can be said about its age.
    """
    path = config.REBOOT_REQUEST_DEFERRED_FILE
    try:
        waiting = json.loads(path.read_text(encoding="utf-8"))
        since = parse_iso_utc(waiting.get("blocked_at"))
    except FileNotFoundError:
        return
    except Exception:
        log.warning("Malformed deferred reboot file, removing", exc_info=True)
        path.unlink(missing_ok=True)
        return
    age = None if since is None else (datetime.now(timezone.utc) - since).total_seconds()
    if age is None or age > config.REBOOT_DEFERRED_TTL_SECS:
        log.error("Dropping stale deferred reboot (blocked_at=%s, ttl=%ds, message=%s)",
                  waiting.get("blocked_at"), config.REBOOT_DEFERRED_TTL_SECS,
                  waiting.get("message", "?"))
        path.unlink(missing_ok=True)


def _take_reboot_file(path: Path) -> dict | None:
    """Read a request and remove it, so that nobody else reads it again."""
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(data, dict):
            raise ValueError("not an object")
    except FileNotFoundError:
        return None
    except OSError:
        log.warning("Could not read the reboot request %s", path.name, exc_info=True)
        return None
    except ValueError:
        log.warning("Malformed reboot request %s, removing", path.name, exc_info=True)
        data = None
    try:
        path.unlink(missing_ok=True)
    except OSError:
        log.warning("Could not remove the reboot request %s", path.name, exc_info=True)
    return data


def _new_reboot_requests(ctx: RequestContext, inst: Instance | None) -> list[dict]:
    """The requests that can be taken now, each with its writer's thread.

    A run that is still going keeps its file: it is not done with its turn. One
    whose writer is gone was written after its end, or by a run that never got
    here, and still belongs to that writer.
    """
    found = []
    try:
        paths = sorted(config.REBOOT_REQUESTS_DIR.glob("*.json"))
    except OSError:
        paths = []
    for path in paths:
        if inst is not None and path.stem == inst.id:
            thread, platform = ctx.channel_id, ctx.platform
        elif path.stem in ctx.runner.tracked_ids:
            continue
        else:
            writer = ctx.store.get_instance(path.stem)
            thread = writer.channel_id if writer else None
            platform = writer.origin_platform if writer else ""
        data = _take_reboot_file(path)
        if data is None:
            continue
        if not thread:
            log.error("Dropping a reboot request: nothing known about its writer %s "
                      "(message=%s)", path.stem, data.get("message", "?"))
            continue
        found.append({**data, "channel_id": thread, "platform": platform})

    data = _take_reboot_file(config.REBOOT_REQUEST_FILE)
    if data is not None:
        # The one file without a writer. It can name its own thread.
        data.setdefault("channel_id", ctx.channel_id)
        data.setdefault("platform", ctx.platform)
        found.append(data)
    return found


async def check_reboot_request(ctx: RequestContext, inst: Instance | None = None) -> None:
    """Take up what sessions wrote to have the bot restarted. *inst* just ended.

    Queues the reboot on the runner, which executes it once nothing runs any
    more, one reboot for everyone who asked. Also tries a deferred one again.
    """
    _drop_stale_reboot()
    new = _new_reboot_requests(ctx, inst)
    waiting = reboot_requests.put_off()
    if not new and not waiting:
        return

    data = dict(new[-1] if new else waiting)
    data.pop("blocked_by", None)
    data.pop("blocked_at", None)
    data["requests"] = reboot_requests.asks(waiting, *new)

    # The run that just ended does not hold up its own request.
    current_iid = inst.id if inst is not None else (
        ctx.runner.active_instance_for_session(ctx.session_id)
        or ctx.runner.active_instance_for_channel(ctx.channel_id)
    )
    result = ctx.runner.request_reboot(data, current_iid=current_iid)
    if result is not RebootResult.DEFERRED:
        log.info("Queued reboot request (reason: %s, total pending: %d)",
                 data.get("message", "reboot requested"), len(ctx.runner.pending_reboots()))
        return

    blocked_by = reboot_requests.put_off().get("blocked_by") or []
    log.info("Reboot deferred (reason: %s, blocked_by: %s)",
             data.get("message", "reboot requested"), blocked_by)
    # Only who asks now is told, in the thread that asked. A deferral is tried
    # again at every session end, and each used to post the same notice.
    grace_min = max(1, round(config.REBOOT_DEFER_GRACE_SECS / 60))
    most_min = reboot_requests.longest_wait_min()
    for ask in reboot_requests.asks(*new):
        try:
            await ctx.messenger.send_text(
                ask["channel_id"],
                f"Reboot waiting: {', '.join(blocked_by) or 'another session'} still running "
                "on another thread. It goes ahead as soon as they finish. After "
                f"{grace_min} min schedules and the next steps of chains wait for the "
                f"restart, and what you send still starts. After {most_min} min the bot "
                "restarts anyway, and what still runs goes on by itself after it. Only a "
                "background job, a release or a merge gets longer, up to two hours.",
                silent=True,
            )
        except Exception:
            log.exception("Failed to send deferred-reboot notice")


def _wake_schedule_at(data: dict) -> tuple[str, int] | None:
    """Parse a wake request's timing into (next_run_iso, clamped_delay_secs).

    Accepts ``delay_secs`` (preferred) or an absolute ISO ``wake_at``. The
    effective delay is clamped to [WAKE_MIN_DELAY_SECS, WAKE_MAX_DELAY_SECS].
    Returns None if neither field is present/valid.
    """
    now = datetime.now(timezone.utc)
    secs: int | None = None
    if data.get("delay_secs") is not None:
        try:
            secs = int(float(data["delay_secs"]))
        except (TypeError, ValueError):
            return None
    elif data.get("wake_at"):
        target = parse_iso_utc(str(data["wake_at"]))
        if target is None:
            return None
        secs = int((target - now).total_seconds())
    if secs is None:
        return None
    secs = max(config.WAKE_MIN_DELAY_SECS, min(secs, config.WAKE_MAX_DELAY_SECS))
    return (now + timedelta(seconds=secs)).isoformat(), secs


# Meta-discussion camouflage for the claim scan: fenced/inline code and
# double-quoted phrases are someone TALKING ABOUT a wake claim (docs, reviews,
# reports quoting the detector's own trigger phrases), never a first-person
# assertion of one — a turn narrating its own action doesn't quote itself.
# Stripped before WAKE_CLAIM_RE runs so explaining this feature can't trip it.
_CLAIM_META_RE = re.compile(
    r"```.*?```"        # fenced code blocks
    r"|`[^`\n]+`"       # inline code spans
    r"|\"[^\"\n]+\""    # double-quoted phrases
    r"|“[^”\n]+”",  # curly-quoted phrases
    re.DOTALL,
)


def claims_self_wake(text: str) -> bool:
    """True if the final text CLAIMS a self-wake was queued/scheduled/written.

    Catches a turn that asserts it already armed the wake (narration of the
    action) while nothing got scheduled — used by ``check_wake_request`` to
    send a notice-only heads-up (it never schedules anything; heuristic
    auto-arming was removed after repeated phantom wakes from prose that
    merely discussed the feature). Verify blocks, code spans, and quoted
    phrases are stripped first so meta-discussion can't false-trigger.
    """
    cleaned = strip_verify_blocks(mask_tilde_bodies(text or ""))
    cleaned = _CLAIM_META_RE.sub(" ", cleaned)
    return bool(config.WAKE_CLAIM_RE.search(cleaned))


def promises_continuation(text: str) -> bool:
    """True if the final text PROMISES to continue after this turn ends.

    "I'll report back when the tests finish", "I'm polling in the background".
    The process exits when the turn does, so unless the same turn armed a
    ``[BOT_CMD: /wake]`` or ``/watch``, that sentence describes something that
    will never happen and the thread is left with nothing to resume it.

    Notice/nudge-only, exactly like ``claims_self_wake``: this NEVER schedules
    a poll. ``check_wake_request`` re-invokes the session with
    ``_PROMISE_NUDGE_PROMPT`` and only a directive the session then emits arms
    anything — the distinction that keeps the deleted auto-arming heuristic
    (phantom 3-minute wakes off prose that merely discussed a build) dead.

    Same camouflage guards in the same order as the claim scan: verify blocks,
    then fenced/inline code and quoted phrases (``_CLAIM_META_RE``), so a
    report quoting one of these phrases — including this feature's own
    documentation — can't trip it.
    """
    return _promise_match(text) is not None


def _promise_match(text: str) -> re.Match | None:
    """The one place the promise scan is defined; see the two callers below."""
    # Tilde bodies first: "I'll report back" inside a /spawn brief is the
    # child's promise to keep, not this turn's.
    cleaned = strip_verify_blocks(mask_tilde_bodies(text or ""))
    cleaned = _CLAIM_META_RE.sub(" ", cleaned)
    return config.WAKE_PROMISE_RE.search(cleaned)


def promise_evidence(text: str) -> str:
    """The promising phrase itself, for a report. "" when there is none.

    Deliberately scans the same CLEANED text as ``promises_continuation``
    rather than the raw text: quoting the phrase out of a fence would
    otherwise let a report show evidence for a promise the decision function
    never saw.
    """
    match = _promise_match(text)
    return match.group(0).strip()[:100] if match else ""


def has_turn_complete_marker(text: str) -> bool:
    """True if the turn emitted the ``[TURN_COMPLETE]`` marker as a real signal,
    or ``[NOTHING_NEW]``, which ends a turn just as well.

    An unattended turn (cooldown retry / self-wake fire) ends this way to say
    "done or waiting on the user — don't nudge me". Fenced code blocks, inline
    code spans, and quoted phrases are stripped first (same camouflage guard as
    the wake-directive and claim scans) so quoting the instruction back — as the
    guidance itself, or a report discussing this feature — doesn't false-signal
    completion and silence a genuine nudge.
    """
    if not text:
        return False
    cleaned = _CLAIM_META_RE.sub(" ", mask_tilde_bodies(text))
    return config.TURN_COMPLETE_SENTINEL in cleaned or config.NOTHING_NEW_SENTINEL in cleaned


# Injected as the resume prompt when an unattended turn dead-ends (no wake, no
# [TURN_COMPLETE]). Fired through the ordinary wake path (add_wake → scheduler →
# on_self_wake → replay), so the re-invoked turn is itself unattended and the
# nudge loop stays capped by nudge_count.
_NUDGE_PROMPT = (
    "SYSTEM NUDGE: your previous unattended turn ended with a plan but took no "
    "action and left nothing to resume the thread — no work committed, no "
    "[BOT_CMD: /wake] scheduled, and no [TURN_COMPLETE] marker. Nobody is "
    "watching this thread, so a 'next I'll...' plan just strands it. Do NOT "
    "merely restate the plan. Pick ONE and act on it THIS turn: (a) do the "
    "pending work now, finish it, then end with [TURN_COMPLETE]; (b) if you are "
    "genuinely blocked waiting on a long external job, schedule a self-wake with "
    "a [BOT_CMD: /wake] directive; or (c) if the work is actually already done "
    "or you truly need the user, end with [TURN_COMPLETE]."
)


# Injected when a turn PROMISED to continue ("I'll report back when the tests
# finish") but armed no [BOT_CMD: /wake] and no /watch — see
# promises_continuation. Delivered through the same wake path as _NUDGE_PROMPT,
# so the re-invoked turn is unattended and is itself held to the
# end-of-turn protocol; a second dead-end there is caught by _nudge_or_stop
# under the shared nudge cap. The session — not this code — decides what to
# arm, because it is the only party that knows the pid, the log path and how
# long the job takes.
_PROMISE_NUDGE_PROMPT = (
    "SYSTEM NUDGE: your previous turn told the user you would report back / "
    "keep watching / continue once something finishes, but it armed nothing — "
    "no [BOT_CMD: /watch], no [BOT_CMD: /wake]. Your process exits when a turn "
    "ends, so nothing would ever have resumed this thread and the user would "
    "have waited forever. Do NOT merely restate the promise. Pick ONE and act "
    "on it THIS turn: (a) the job is still running locally — find it (`pgrep "
    "-af <name>`, or the log file you already wrote to) and end with a "
    "[BOT_CMD: /watch pid=<pid> log=\"<path>\" label=\"<what>\"] directive plus "
    "its ~~~watch body, so you are woken the moment it finishes; (b) there is "
    "no local process to point at (a remote deploy, CI, someone else's job) — "
    "end with a [BOT_CMD: /wake delay=<secs> reason=\"<why>\"] directive plus "
    "its ~~~wake body, choosing a delay that matches how fast that state "
    "actually changes; (c) the job has already finished — read the result now, "
    "report it, and end with [TURN_COMPLETE]; (d) there was never anything "
    "pending and the promise was loose talk — say so plainly in one line and "
    "end with [TURN_COMPLETE]."
)


# --- [BOT_CMD: /wake] directive (the self-wake channel) --------------------
# A finished turn schedules a self-wake by emitting this directive in its
# output, parsed here post-turn — the same proven mechanism as [BOT_CMD: /spawn]
# (a separate parser, mirroring its kv + quoted-line-skip approach), and
# strictly more reliable than the data/wakes/<id>.json file it replaced: the
# directive IS the action (text in the response), so the model can't narrate
# "self-wake queued" while skipping a separate file-write tool call.
_WAKE_DIRECTIVE_RE = directive_re("wake", args_optional=True)
# Tilde-fenced ~~~wake body carries the (possibly multiline) resume prompt,
# located by textutil.find_tilde_block. Tildes avoid colliding with the ```
# code fences a prompt body may itself contain.
# A directive on a quoted/code/heading line is an EXAMPLE (this guidance quoted
# back, or a fenced snippet), not a real request — skip it. Mirrors the guard in
# commands._execute_bot_commands so meta-discussion can't self-trigger a wake.


def _parse_wake_directive(text: str) -> dict | None:
    """Extract a ``[BOT_CMD: /wake ...]`` directive from a turn's output.

    Returns a dict shaped like the legacy wake file
    (``{"prompt", "delay_secs", "reason"}``) so the downstream scheduling path
    is identical, or ``None`` if no real (unquoted) directive with a usable
    prompt is present. The resume prompt comes from the adjacent
    ``~~~wake ... ~~~`` body (preferred) or an inline ``prompt=`` kv. A missing
    or non-numeric delay defaults to ``WAKE_FALLBACK_DELAY_SECS`` so a directive
    that carries a prompt always arms with a sane delay rather than dropping; a
    delay that WAS written and could not be read is also returned as typed in
    ``unreadable_delay``, so the confirmation can say so. A
    directive with no prompt is treated as absent (returns ``None``) so the
    claim notice can still surface it instead of a silent drop.
    """
    if not text:
        return None
    # Every guard below reads the MASKED text: a /wake written inside another
    # directive's tilde body (a parent's /spawn brief telling the child how to
    # wake itself) belongs to that session, never to this one. Offsets are
    # shared, so the body is still read from the original.
    raw = text
    text = mask_tilde_bodies(raw)
    for m in _WAKE_DIRECTIVE_RE.finditer(text):
        # Skip EXAMPLES, not real requests (all common when the feature itself
        # is being discussed). The first REAL directive wins, so an example
        # shown ABOVE a real one doesn't shadow it.
        if is_quoted_example(text, m.start()):
            continue
        kv = directive_kv(m.group(1) or "")
        span = find_tilde_block(raw, "wake", m.end())
        prompt = (raw[span[0]:span[1]].strip() if span
                  else (kv.get("prompt") or "").strip())
        if not prompt:
            # No resume prompt (no ~~~wake body, no prompt= kv) — not a usable
            # request. Skip so a later real directive, or the claim notice,
            # can engage instead of dropping at the downstream guard.
            continue
        # Coerce delay to a sane int here (default on absent/garbage) so a
        # typo'd delay can't silently drop a directive that carries a prompt.
        # Unit suffixes go through the SAME grammar as /watch's timeout=
        # ("3d", "90m", bare seconds): once the ceiling moved past 24h a
        # session writing delay=3d was the obvious spelling, and the old
        # int(float(...)) turned it into the 180s fallback without a word.
        raw_delay = directive_duration(m.group(1) or "", "delay", "delay_secs")
        delay_secs = read_duration(raw_delay)
        unreadable = raw_delay if delay_secs is None else None
        return {
            "prompt": prompt,
            "delay_secs": (config.WAKE_FALLBACK_DELAY_SECS
                           if delay_secs is None else delay_secs),
            "reason": kv.get("reason", ""),
            "asks_owner": directive_needs_owner(kv),
            "unreadable_delay": unreadable,
        }
    return None


def armed_a_directive(text: str) -> bool:
    """True if this turn's text carries a usable ``/wake`` or ``/watch``.

    The public form of the pair ``check_wake_request`` branches on, so a
    caller that only has the text (``eval``) asks the same question the
    runtime did instead of re-implementing the parse.
    """
    return (_parse_wake_directive(text) is not None
            or watches.parse_watch_directive(text) is not None)


async def check_wake_request(
    ctx: RequestContext, instance: Instance, *, final_text: str = "",
    troubles: list[Trouble] | None = None,
) -> None:
    """Schedule a thread-bound self-wake requested by the just-finished turn.

    The channel is a ``[BOT_CMD: /wake ...]`` directive in the turn's output
    (parsed by ``_parse_wake_directive``), converted into a one-shot,
    thread-bound Schedule that the Scheduler later fires via
    ``_replay_to_thread``.

    None present ⇒ the turn ended without asking to poll, so reset the
    runaway counter and stop. An explicit parsed request is the ONLY way this
    function schedules anything: heuristic auto-arming (off watch-promise or
    wake-claim phrases in ``final_text``) was removed after it repeatedly
    armed phantom re-checks on prose that merely discussed jobs or this very
    feature. Two heuristics survive and NEITHER schedules a poll: a turn that
    asserts it armed a self-wake while nothing parsed gets a notice-only
    heads-up, and a turn that PROMISED to report back later with nothing armed
    is re-invoked once (``_promise_nudge``) so it can arm a real directive
    itself — the session, not this function, decides. Worktree builds can't safely
    self-wake — their dir may be merged/discarded by fire time — so they're
    refused with a note (parity with the runner gate).

    ``troubles`` (from ``images.deliver_images`` and ``pages.deliver_pages``)
    are the turn's pictures and pages that never reached the thread, and the
    pages that did but look different there. The turn has
    already ended, usually saying they were shared, so the session is told:
    the note rides on whatever resumes the thread next (this turn's own watch
    or wake, or one already pending), and when nothing does, the session is
    re-invoked once under the shared nudge cap so it can retry them or say
    plainly which did not post.
    """
    async def _notice(text: str) -> None:
        try:
            await ctx.messenger.send_text(ctx.channel_id, text, silent=True)
        except Exception:
            log.debug("wake notice send failed", exc_info=True)

    def _reset() -> None:
        if ctx.reset_wake_count is not None:
            try:
                ctx.reset_wake_count()
            except Exception:
                log.debug("reset_wake_count raised", exc_info=True)

    def _reset_nudge() -> None:
        if ctx.reset_nudge_count is not None:
            try:
                ctx.reset_nudge_count()
            except Exception:
                log.debug("reset_nudge_count raised", exc_info=True)

    async def _nudge_once(
        *, prompt: str, log_msg: str, exhausted: str, capped: str, nudged: str,
    ) -> None:
        """Re-invoke this thread once with ``prompt``, under the shared cap.

        One body for both dead-end nudges — the unattended turn that ended
        mid-plan and the turn that promised to report back with nothing armed.
        They differ only in wording, and letting them drift is how one gets
        fixed while the other keeps failing (same lesson as ``perform_kill``).

        The policy is the shared part: a context-exhausted session is handed to
        the user instead of re-invoked, ``MAX_CONSEC_NUDGES`` consecutive
        nudges stop with a notice, and otherwise the thread is resumed after
        ``WAKE_MIN_DELAY_SECS``. Both counters are cleared on every terminal
        branch so a thread that stops nudging starts clean.
        """
        if instance.warning_pinned:
            # Context-exhausted: re-invoking only degrades it. Hand to the user.
            _reset()
            _reset_nudge()
            await _notice(exhausted)
            return
        count = ctx.bump_nudge_count() if ctx.bump_nudge_count is not None else 1
        if count > config.MAX_CONSEC_NUDGES:
            _reset()
            _reset_nudge()
            await _notice(capped)
            return
        next_run_at = (
            datetime.now(timezone.utc)
            + timedelta(seconds=config.WAKE_MIN_DELAY_SECS)
        ).isoformat()
        ctx.store.add_wake(
            prompt=prompt,
            channel_id=ctx.channel_id,
            next_run_at=next_run_at,
            repo_name=instance.repo_name or "",
            repo_path=instance.repo_path or "",
        )
        log.info(log_msg, ctx.channel_id, count)
        await _notice(nudged)

    async def _nudge_or_stop(prefix: str = "") -> None:
        # An unattended turn (cooldown retry / self-wake fire) dead-ended: no
        # wake scheduled AND no [TURN_COMPLETE] marker. Left alone the thread
        # silently dies (the q-12314 dead-end). Re-invoke it once (capped) with
        # an explicit instruction to finish, wake, or signal completion.
        # ``prefix`` carries the note about what did not post, so one nudge covers both.
        await _nudge_once(
            prompt=f"{prefix}\n\n{_NUDGE_PROMPT}" if prefix else _NUDGE_PROMPT,
            log_msg=("Auto-nudge scheduled for unattended dead-end in thread "
                     "%s (nudge=%d)"),
            exhausted=(
                "⚠️ This unattended turn stopped mid-plan without finishing or "
                "scheduling a follow-up, and the session is out of context — "
                "start a fresh thread to carry it on."
            ),
            capped=(
                f"⏸ Stopped after {config.MAX_CONSEC_NUDGES} nudges — this "
                "unattended turn kept ending mid-plan without finishing or "
                "scheduling a follow-up. Reply or tap a button to continue."
            ),
            nudged=(
                "↻ That turn ended mid-plan with nothing to resume it — nudging "
                "myself to finish it or hand off cleanly."
            ),
        )

    async def _promise_nudge() -> None:
        # The turn ended cleanly by its own account — attended, or unattended
        # with [TURN_COMPLETE] — but it promised to come back ("I'll report
        # back when the tests finish") and armed nothing. The user has been
        # told to expect a message that can never arrive, so this is a dead-end
        # too, just a quieter one. Re-invoke once and let the SESSION arm a
        # real directive; this path never schedules a poll of its own.
        await _nudge_once(
            prompt=_PROMISE_NUDGE_PROMPT,
            log_msg=("Promise nudge scheduled for thread %s — turn promised to "
                     "report back with nothing armed (nudge=%d)"),
            exhausted=(
                "⚠️ This turn said it would report back later, but nothing is "
                "armed to resume the thread and the session is out of context "
                "— start a fresh thread to carry it on."
            ),
            capped=(
                f"⏸ Stopped after {config.MAX_CONSEC_NUDGES} nudges — this "
                "session kept promising to report back without arming a watch "
                "or a self-wake. Reply or tap a button to continue."
            ),
            nudged=(
                "↻ That turn said it would report back but armed nothing to "
                "resume the thread — asking it to watch the job properly."
            ),
        )

    def _thread_has_pending_wake() -> bool:
        """Is a self-wake armed for LATER — i.e. is the promise already backed?

        Not the same question as "does a wake row exist". A firing wake resumes
        the thread and is only deleted once that turn RETURNS (the try/finally
        in ``Scheduler._execute_wake``, which awaits ``_replay_to_thread``), so
        on a wake-sourced turn the row still in the store is the one being
        consumed right now — it backs nothing, and counting it would suppress
        the nudge for exactly the turns most likely to need it: "still running,
        I'll report back", said by a turn a watch or a wake just resumed.
        ``add_wake`` allows one wake per thread, so on such a turn the visible
        row is always that one.
        """
        if ctx.source == "wake":
            return False
        return ctx.store.pending_wake_for_channel(ctx.channel_id) is not None

    async def _stop_capped() -> None:
        # Runaway cap hit: reset and tell the user we stopped (never a silent
        # stall — that's the whole failure this path guards against).
        _reset()
        await _notice(
            f"⏸ Stopped auto-checking after {config.MAX_CONSEC_WAKES} rounds — "
            "reply when you want me to keep going."
        )

    share_note = shared = ""
    lost = False
    if troubles:
        from bot.engine.images import things, trouble_note
        share_note = trouble_note(troubles)
        lost = any(not t.arrived for t in troubles)
        shared = things([t for t in troubles if not t.arrived] or troubles)
        if instance.branch:
            # A worktree build is never re-invoked (its directory may be gone
            # by fire time), so the person in the thread is the only way back.
            share_note = ""
            if lost:
                await _notice(
                    f"(Those {shared} didn't post, and a build session can't be "
                    "resumed to retry them. Reply and ask it to share them again.)"
                )

    def _with_share_note(prompt: str) -> str:
        """Prefix the note onto a resume prompt, once."""
        nonlocal share_note
        if not share_note:
            return prompt
        note, share_note = share_note, ""
        return f"{note}\n\nThen continue with the following.\n\n{prompt}"

    async def _share_nudge(extra: str = "") -> None:
        # Something did not post, or not as it was, and nothing else is about to
        # resume the thread.
        await _nudge_once(
            prompt=share_note + (f"\n\n{extra}" if extra else ""),
            log_msg=("Share nudge scheduled for thread %s: something from "
                     "the last turn did not post as it was (nudge=%d)"),
            exhausted=(
                f"⚠️ Those {shared} {'did not post' if lost else 'are not right'}, "
                "and the session is out of context so it can't retry them. "
                "Start a fresh thread to share them."
            ),
            capped=(
                f"⏸ Stopped after {config.MAX_CONSEC_NUDGES} nudges, the "
                f"{shared} still aren't {'posting' if lost else 'right'}. "
                "Reply or tap a button to continue."
            ),
            nudged=(
                f"↻ Asking the session to retry the {shared} that didn't post."
                if lost else f"↻ Telling the session what is wrong with the {shared}."
            ),
        )

    def _fold_into_armed() -> bool:
        """Carry the note on a watch or wake armed by an EARLIER turn.

        Adding a wake here would supersede it (one wake per thread), so the
        note rides on it instead and reaches the session when it fires.
        """
        if not share_note:
            return False
        armed = ctx.store.watch_for_channel(ctx.channel_id)
        if armed is not None:
            armed.prompt = _with_share_note(armed.prompt)
            ctx.store.update_watch(armed)
            return True
        sched = (ctx.store.pending_wake_for_channel(ctx.channel_id)
                 if _thread_has_pending_wake() else None)
        # A recurring thread-bound row (bot.engine.nudges) would repeat the
        # note forever, and add_wake leaves it alone anyway, so only a
        # one-shot wake carries it.
        if sched is not None and not getattr(sched, "is_recurring", False):
            sched.prompt = _with_share_note(sched.prompt)
            ctx.store.update_schedule(sched)
            return True
        return False

    async def _deliver_share_note(extra: str = "") -> None:
        """Get the note to the session when this turn arms nothing.

        Rides on a watch or wake an earlier turn armed if there is one,
        otherwise re-invokes the session with the list. ``extra`` is appended
        to that nudge (a promise answered in the same resume).
        """
        if not share_note:
            return
        if _fold_into_armed():
            _reset_nudge()
            return
        await _share_nudge(extra)

    # A [BOT_CMD: /watch] directive outranks /wake in the same turn: it names
    # the actual job rather than guessing how long it will take, so it is
    # strictly better information. Handled here (not in a separate post-turn
    # hook) so a watch shares the wake path's worktree gate, runaway budget and
    # nudge accounting instead of quietly bypassing all three.
    watch_data = watches.parse_watch_directive(final_text)
    if watch_data is not None:
        _reset_nudge()
        if instance.branch:
            _reset()
            await _notice(
                "(Can't watch a job from a build/worktree session — the "
                "directory may be merged or discarded before it finishes. "
                "Reply or tap a button when you want me to continue.)"
            )
            return
        watch_sandboxed = sandbox.instance_confined(ctx.store, instance)
        if watch_sandboxed:
            refusal = watches.sandbox_refusal(watch_data, instance.repo_path or "")
            if refusal:
                _reset()
                await _notice(refusal)
                await _deliver_share_note()
                return
        count = ctx.bump_wake_count() if ctx.bump_wake_count is not None else 1
        if count > config.MAX_CONSEC_WAKES:
            await _stop_capped()
            return
        existing = ctx.store.watch_for_channel(ctx.channel_id)
        if (existing is None
                and len(ctx.store.list_watches()) >= config.WATCH_MAX_ACTIVE):
            _reset()
            await _notice(
                f"(Can't watch that — {config.WATCH_MAX_ACTIVE} jobs are "
                "already being watched across all threads. Reply when you "
                "want me to check on it.)"
            )
            await _deliver_share_note()
            return
        if share_note:
            watch_data = {**watch_data, "prompt": _with_share_note(watch_data["prompt"])}
        watch = watches.build_watch(
            watch_data,
            channel_id=ctx.channel_id,
            repo_name=instance.repo_name or "",
            repo_path=instance.repo_path or "",
        )
        if watch_sandboxed:
            watch.log_root = instance.repo_path or ""
        # Already gone before we even armed? Record it. The poller will fire on
        # its next tick either way, but the resume prompt has to distinguish a
        # job that finished during the turn from a captured WRAPPER pid — they
        # look identical here, and only one of them means the work is done.
        watch.pid_dead_at_arm = bool(
            watch.pid and not watches.process_alive(watch.pid, watch.pid_start)
        )
        # Arming a watch retires whatever this thread was waiting on before —
        # a leftover timer would otherwise fire mid-job and resume the session
        # against a half-finished run.
        ctx.store.cancel_wakes(ctx.channel_id)
        ctx.store.add_watch(watch)
        label = watch.label or (f"pid {watch.pid}" if watch.pid else "that job")
        if watch.pid_dead_at_arm:
            msg = (f"⏳ Watching **{label}** — heads up, pid {watch.pid} is "
                   "already gone, so either it just finished or that pid was a "
                   "wrapper. Picking it up now.")
        else:
            msg = f"⏳ Watching **{label}** — I'll pick this up the moment it finishes."
        for note in watches.unreadable_fields(watch_data):
            msg += f" {note}"
        await _notice(msg)
        log.info(
            "Armed watch %s for thread %s (pid=%s done=%r timeout=%s)",
            watch.id, ctx.channel_id, watch.pid, watch.done_re, watch.timeout_at,
        )
        return
    if watches.has_watch_directive(final_text):
        # A /watch was WRITTEN but couldn't be armed. Staying silent here is
        # the exact dead-end this feature removes — the turn believes it is
        # being watched and nothing is. Say what was missing, then fall
        # through: a /wake in the same turn is still a valid fallback.
        log.info(
            "Unarmable /watch directive in thread %s — nothing watched",
            ctx.channel_id,
        )
        await _notice(
            "(I couldn't arm that watch — a [BOT_CMD: /watch] needs a `pid=`, "
            "or a `done=` marker together with the `log=` to find it in, plus "
            "a `~~~watch` body holding the prompt to resume with. Nothing is "
            "being watched.)"
        )

    data = _parse_wake_directive(final_text)

    if data is None:
        # No wake scheduled this turn. For an UNATTENDED turn (cooldown retry or
        # self-wake fire) that ALSO omitted the [TURN_COMPLETE] marker, the
        # thread would silently die with nothing to resume it — the exact
        # q-12314 dead-end. Auto-nudge it once (capped) to force real work, a
        # wake, or the marker. Build/worktree sessions are excluded: their dir
        # may be merged/discarded by fire time, same gate as the wake path.
        unattended = ctx.source in ("wake", "cooldown")
        if (unattended and not instance.branch
                and not has_turn_complete_marker(final_text)):
            await _nudge_or_stop(prefix=share_note)
            return
        # Ended cleanly — an attended turn (real completion or a plain human
        # reply), or an unattended turn that signalled [TURN_COMPLETE]. Reset
        # the runaway counter and hand back to the user, unless the final
        # message contradicts "ended cleanly" in one of two ways.
        #
        # Neither branch below EVER schedules a poll of its own: heuristic
        # auto-arming (first off watch-promises, then off wake-claims) kept
        # firing on prose that merely discussed the feature, and an explicit
        # parsed directive remains the sole scheduling channel.
        _reset()
        if share_note:
            # (0) Something did not post. A promise in the same turn is
            # answered in the same nudge, so the two never compete for the one
            # wake slot. A self-wake claim needs no notice of its own here:
            # the thread is about to be resumed either way.
            promised = promises_continuation(final_text)
            await _deliver_share_note(_PROMISE_NUDGE_PROMPT if promised else "")
            return
        if instance.nothing_new:
            return  # it said in so many words how it ended
        if claims_self_wake(final_text):
            # (1) The turn ASSERTS it armed a self-wake (e.g. a malformed
            # directive the parser rejected) yet nothing was scheduled. Notify
            # only — a specific diagnosis, so it wins over the looser promise
            # check below and the two never double-report.
            _reset_nudge()
            log.info(
                "Wake claim without a parsed directive in thread %s — "
                "notice only, nothing scheduled", ctx.channel_id,
            )
            await _notice(
                "(This turn mentioned arming a self-wake, but no valid "
                "[BOT_CMD: /wake] directive was found — nothing is "
                "scheduled. Reply or tap a button to continue.)"
            )
            return
        # (2) The turn PROMISED to continue later with nothing armed. Unlike a
        # claim, this is recoverable: re-invoke the session and let it arm a
        # real directive. Gated on there being genuinely nothing to resume the
        # thread — an armed watch (from this turn or an earlier one) or a
        # pending wake means the promise is already backed, and a watch that
        # tripped into add_wake(next_run_at=now) shows up as the latter.
        # Worktree builds are excluded for the same reason the wake path
        # refuses them: the directory may be merged or discarded by fire time.
        if (promises_continuation(final_text)
                and not instance.branch
                and ctx.store.watch_for_channel(ctx.channel_id) is None
                and not _thread_has_pending_wake()):
            await _promise_nudge()
            return
        _reset_nudge()
        return

    # A real wake was requested — the turn made a genuine continue decision, so
    # it's not a dead-end. Clear the nudge counter regardless of which sub-path
    # below handles it.
    _reset_nudge()

    if instance.branch:
        _reset()
        await _notice(
            "(Can't self-wake from a build/worktree session — reply or tap a "
            "button when you want me to continue.)"
        )
        return

    prompt = (data.get("prompt") or "").strip()
    sched_at = _wake_schedule_at(data)
    if not prompt or sched_at is None:
        log.info("Wake request missing prompt or valid delay; ignoring")
        await _deliver_share_note()
        return
    prompt = _with_share_note(prompt)
    next_run_at, secs = sched_at

    # Runaway guard: every wake request bumps the per-thread counter (reset
    # whenever a turn ends without one). Cap stops an endless poll loop.
    count = ctx.bump_wake_count() if ctx.bump_wake_count is not None else 1
    if count > config.MAX_CONSEC_WAKES:
        await _stop_capped()
        return

    # Same one-thing-per-thread invariant as the watch path: a turn that arms a
    # timer has stopped waiting on whatever job it was watching.
    armed_watch = ctx.store.watch_for_channel(ctx.channel_id)
    if armed_watch is not None:
        ctx.store.delete_watch(armed_watch.id)

    reason = (data.get("reason") or "").strip()
    ctx.store.add_wake(
        prompt=prompt,
        channel_id=ctx.channel_id,
        next_run_at=next_run_at,
        repo_name=instance.repo_name or "",
        repo_path=instance.repo_path or "",
        reason=waiting.one_line(reason, config.WAKE_REASON_CHARS),
        asks_owner=data.get("asks_owner", False),
    )
    # Same formatter the collapsed `/wake` chip uses, so the directive's
    # one-liner and this confirmation quote an identical delay.
    msg = f"I'll check back in ~{format_delay_secs(secs)}"
    if reason:
        msg += f" — {reason}"
    if data.get("unreadable_delay"):
        # Same message, said first: the time that follows is not the one the
        # session asked for.
        msg = (unreadable_duration_note(
            "delay", data["unreadable_delay"], "the default") + " " + msg)
    await _notice(msg + ".")
    log.info(
        "Scheduled self-wake for thread %s in %ds (count=%d)",
        ctx.channel_id, secs, count,
    )
