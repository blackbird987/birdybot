"""The /chain directive: a chat session handing its plan to the build-to-ship chain."""

from __future__ import annotations

import asyncio
import logging
from datetime import datetime, timezone
from typing import NamedTuple

from bot.textutil import directive_kv, directive_re, find_tilde_block, is_quoted_example, mask_tilde_bodies, parse_iso_utc
from bot import replay_queue
from bot.claude.types import Instance, InstanceOrigin
from bot.engine import (
    prior_art,
    usage_brake,
    workflows,
)
from bot.platform.base import RequestContext
from bot.engine.cmd_state import _get_channel_lock

log = logging.getLogger(__name__)


# --- /chain directive (Tier-2 BOT_CMD — assistant-issued build→ship handoff) ---

# preset= is optional; body is a ~~~plan ... ~~~ fenced block (tilde fences,
# same rationale as /spawn). One chain per response.
_CHAIN_DIRECTIVE_RE = directive_re("chain", args_optional=True)
_CHAIN_ALLOWED_PRESETS = frozenset(workflows._CHAIN_PRESETS)
# Plan body cap — same 32 KiB ceiling as /spawn bodies.
_CHAIN_PLAN_MAX_BYTES = 32 * 1024


class _ChainArgs(NamedTuple):
    """What a /chain directive's arguments asked for.

    ``preset`` None means "let the repo's autonomy policy pick". ``reason`` is
    the stated reason to hold back the merge ('' when none was given).
    """
    preset: str | None
    reason: str


# Presets that stop before the merge. Each one has to say why (CHAIN_CONTEXT):
# the owner never discarded a held branch in two months
# (study/findings/2026-11-20-held-branches-were-never-discarded), so a hold with
# no reason only delays or strands finished work.
_HOLD_PRESETS = frozenset({"hold", "verify"})


def _parse_chain_args(args_str: str) -> _ChainArgs:
    """Read every key=value pair of a /chain directive's arguments.

    ``preset=`` and ``reason=`` may come in either order, and a quoted value may
    hold spaces (``reason="data migration on the live db"``). A bare
    ``ship``/``hold``/``verify`` as the first word is accepted too. An explicit
    but unknown preset degrades to None with a warning, so a typo falls back to
    the default rather than doing nothing.
    """
    args_str = (args_str or "").strip()
    if not args_str:
        return _ChainArgs(None, "")
    kv = directive_kv(args_str)
    # The notices add their own full stop, and a reason is one line, not a plan.
    reason = " ".join((kv.get("reason") or "").split()).rstrip(". ")[:200]
    preset: str | None = None
    if "preset" in kv:
        if kv["preset"] in _CHAIN_ALLOWED_PRESETS:
            preset = kv["preset"]
        else:
            log.warning("BOT_CMD /chain: unrecognized preset in %r", args_str)
    else:
        token = args_str.split()[0]
        if token in _CHAIN_ALLOWED_PRESETS:
            preset = token
        elif not kv:
            log.warning("BOT_CMD /chain: unrecognized preset args: %r", args_str)
    return _ChainArgs(preset, reason)


def _parse_chain_preset(args_str: str) -> str | None:
    """The preset alone; see ``_parse_chain_args``."""
    return _parse_chain_args(args_str).preset


def _resolve_hold(
    preset: str, reason: str, *, confined: bool,
) -> tuple[str, str, bool]:
    """Apply the "a hold needs a reason" rule.

    Returns ``(preset, reason, upgraded)``. A hold or verify with no reason
    becomes ship, unless the session is confined (sandboxed or a guest's):
    those keep exactly the preset they asked for, since a confined session
    must never be able to turn its own chain into a merge.
    """
    if preset in _HOLD_PRESETS and not reason and not confined:
        return "ship", "", True
    return preset, reason, False


def _extract_chain_directive_full(result_text: str) -> tuple[_ChainArgs, str] | None:
    """Find the first REAL (unquoted) /chain directive + its ~~~plan body.

    Returns ``(args, plan_body)`` or None if there's no usable directive.
    ``args.preset`` may be None (→ policy default). Directives on quoted/code/heading
    lines are skipped (same guard as /spawn and /wake).
    """
    scan = mask_tilde_bodies(result_text)
    for m in _CHAIN_DIRECTIVE_RE.finditer(scan):
        if is_quoted_example(scan, m.start()):
            log.debug("BOT_CMD /chain skipped: a quoted example")
            continue
        args = _parse_chain_args(m.group(1) or "")
        span = find_tilde_block(result_text, "plan", m.end())
        body = result_text[span[0]:span[1]].strip() if span else ""
        if len(body.encode("utf-8", "ignore")) > _CHAIN_PLAN_MAX_BYTES:
            body = body.encode("utf-8", "ignore")[:_CHAIN_PLAN_MAX_BYTES].decode(
                "utf-8", "ignore",
            )
        return args, body
    return None


def _extract_chain_directive(result_text: str) -> tuple[str | None, str] | None:
    """``(preset, plan_body)`` of the first real /chain directive, or None."""
    found = _extract_chain_directive_full(result_text)
    if found is None:
        return None
    return found[0].preset, found[1]


class _QueuedChain(NamedTuple):
    preset: str
    plan_body: str
    source_id: str
    repo_path: str
    # Why this chain stops before the merge ('' for a ship).
    hold_reason: str = ""
    # A hold with no reason that was turned into a ship; the start notice says so.
    upgraded: bool = False


# One queued plan per session: a newer /chain overwrites a plan not yet started.
_pending_chains: dict[str, _QueuedChain] = {}
# Sessions with a drain task alive (waiting on the lock or running a chain).
_chain_drainers: set[str] = set()


async def _send_quiet(ctx: RequestContext, text: str) -> None:
    try:
        await ctx.messenger.send_text(ctx.channel_id, text, silent=True)
    except Exception:
        pass


async def _handle_chain_directive(
    ctx: RequestContext, result_text: str, source_inst: "Instance",
) -> None:
    """Launch a build→ship chain from a /chain directive.

    Chain state already on the session does not refuse it. The plan is
    queued per session (newest wins) and a single drain task per session runs
    it under the channel lock (mirrors app._do_cooldown_retry: the launching
    turn finalizes normally, then the chain picks up the lock). So:

    - a second /chain before the first chain starts replaces the queued plan
      instead of starting a second chain (two directives two minutes apart
      once ran the newer plan, then an empty build that paused for 12h);
    - a /chain during a running chain runs right after it;
    - a paused or leftover chain found once the lock is held is superseded,
      because every chain path holds that lock while it runs.

    The one refusal: a chain step (it resumes the same session) writing a
    /chain while its own chain runs. Queuing that would start another chain
    when this one ends, whose steps could do the same.

    Queuing is synchronous (no await before the drain owns the slot), so
    directives queue in the order they arrive and a cancelled turn can't
    leave the session marked as drained by a task that never started.
    """
    parsed = _extract_chain_directive_full(result_text)
    if parsed is None:
        return
    args, plan_body = parsed
    preset, reason = args.preset, args.reason

    session_id = source_inst.session_id
    if not session_id:
        log.warning("BOT_CMD /chain — no session_id on source instance; ignoring")
        return

    if (source_inst.origin != InstanceOrigin.DIRECT
            and ctx.store.get_autopilot_chain(session_id)
            and (ctx.store.get_autopilot_chain_meta(session_id) or {}).get(
                "status") == "running"):
        log.info(
            "BOT_CMD /chain: ignored, emitted by %s (origin=%s) inside the "
            "running chain of session %s",
            source_inst.id, source_inst.origin, session_id,
        )
        await _send_quiet(
            ctx,
            "Ignored a /chain written by a step of the chain that is "
            "running. Ask again once it finishes.",
        )
        return

    # Resolve preset: explicit wins; else the repo's autonomy policy picks.
    # A repo that never wrote .claude/workflow.json reads as "hold", but that
    # is only the no-opt-in fallback for unattended auto-merges, so it ships
    # here: the chain's own review and verify are the gate. Only a repo that
    # explicitly chose hold, or a confined session, holds by default.
    from bot.claude.sandbox import instance_confined
    confined = instance_confined(ctx.store, source_inst, ctx=ctx)
    if preset is None:
        from bot.engine.workflows import load_workflow_policy
        from bot.engine.step_policy import repo_chose_autonomy
        policy = load_workflow_policy(source_inst.repo_path, sandboxed=confined)
        if policy["autonomy"] in ("merge", "ship"):
            preset = "ship"
        elif confined or repo_chose_autonomy(source_inst.repo_path):
            preset = "hold"
            reason = reason or ("this session is confined" if confined
                                else "this repo's workflow.json says hold")
        else:
            preset = "ship"

    preset, reason, upgraded = _resolve_hold(preset, reason, confined=confined)
    if upgraded:
        log.info(
            "BOT_CMD /chain: hold without a reason from %s, running as ship",
            source_inst.id,
        )

    # The newer request replaces one the weekly brake still holds for this
    # session, whoever asked for either of them.
    replaced = replay_queue.drop_held_chains(session_id)
    if source_inst.unattended:
        held = usage_brake.hold_entry(ctx.store, {
            "type": "chain",
            "session_id": session_id,
            "source_id": source_inst.id,
            "repo_path": source_inst.repo_path,
            "repo_name": source_inst.repo_name,
            "preset": preset,
            "plan_body": plan_body,
            "hold_reason": reason if preset != "ship" else "",
            "upgraded": upgraded,
            "channel_id": ctx.channel_id,
            "user_id": ctx.user_id,
            "user_name": ctx.user_name,
            "is_owner": ctx.is_owner,
        }, "a chain")
        if held is not None:
            await _retire_held_cards(ctx, replaced)
            await usage_brake.post_hold_card(
                ctx.messenger, ctx.store, held, f"This **{preset}** chain")
            return

    # Newest wins. The override is written by the drain once it holds the
    # lock, so a chain still running can't have it swapped mid-flight or
    # wiped by its own terminal clear_chain_state.
    _pending_chains[session_id] = _QueuedChain(
        preset, plan_body, source_inst.id, source_inst.repo_path,
        hold_reason=reason if preset != "ship" else "", upgraded=upgraded,
    )

    if session_id in _chain_drainers:
        log.info(
            "BOT_CMD /chain: queued newer plan preset=%s session=%s "
            "(plan %d chars) behind the chain already dispatched",
            preset, session_id, len(plan_body),
        )
        await _retire_held_cards(ctx, replaced)
        await _send_quiet(
            ctx,
            "Got the newer plan. It replaces the one queued, or runs right "
            "after the chain in progress.",
        )
        return

    log.info(
        "BOT_CMD /chain — launching preset=%s session=%s (plan %d chars)",
        preset, session_id, len(plan_body),
    )
    _chain_drainers.add(session_id)
    asyncio.create_task(_drain_chains(ctx, session_id))
    await _retire_held_cards(ctx, replaced)


async def _retire_held_cards(ctx: RequestContext, entries: list[dict]) -> None:
    """Take the buttons off the cards of held chains a newer one replaced."""
    for entry in entries:
        if not entry.get("message_id"):
            continue
        try:
            await ctx.messenger.edit_text(
                str(entry["channel_id"]), entry["message_id"],
                "Replaced by a newer chain.")
        except Exception:
            log.debug("Could not retire the card of %s", entry.get("qid"), exc_info=True)


def _held_chain_is_stale(ctx: RequestContext, entry: dict) -> str | None:
    """Why a held chain must not start any more, or None.

    A hold can last days, and the person may have built the plan by hand since.
    Running it again would do the same work twice.
    """
    if ctx.store.get_instance(entry.get("source_id") or "") is None:
        return "the session that asked for it is no longer on record"
    session_id = entry["session_id"]
    queued = parse_iso_utc(entry.get("created_at"))
    if queued is None:
        return None
    meta = ctx.store.get_autopilot_chain_meta(session_id) or {}
    newer_chain = parse_iso_utc(meta.get("updated_at"))
    if newer_chain is not None and newer_chain > queued:
        return "a newer chain ran here since"
    for inst in ctx.store.list_instances(all_=True):
        if inst.session_id != session_id or inst.origin != InstanceOrigin.BUILD:
            continue
        created = parse_iso_utc(inst.created_at)
        if created is not None and created > queued:
            return "this session was built since"
    return None


async def release_held_chain(ctx: RequestContext, entry: dict) -> None:
    """Start a chain the weekly brake held, through the drain every /chain uses.

    Returns when the chain has ended, or at once when a drain of this session is
    already on: that one picks the plan up after the chain in progress.
    """
    reason = _held_chain_is_stale(ctx, entry)
    session_id = entry["session_id"]
    if reason:
        log.info("BOT_CMD /chain: dropping the held chain of session %s: %s",
                 session_id, reason)
        await _send_quiet(ctx, f"The chain that was on hold did not start: {reason}.")
        return
    if session_id in _pending_chains:
        return  # a newer plan is already queued
    _pending_chains[session_id] = _QueuedChain(
        entry["preset"], entry.get("plan_body") or "", entry["source_id"],
        entry.get("repo_path") or "", hold_reason=entry.get("hold_reason") or "",
        upgraded=bool(entry.get("upgraded")),
    )
    if session_id in _chain_drainers:
        return
    _chain_drainers.add(session_id)
    await _drain_chains(ctx, session_id)


def _format_age(updated_at: str | None) -> str:
    """'12h ago' style age of an ISO timestamp, or '' when unknown."""
    then = parse_iso_utc(updated_at)
    if then is None:
        return ""
    secs = max(0, int((datetime.now(timezone.utc) - then).total_seconds()))
    if secs < 3600:
        return f"{max(1, secs // 60)}m ago"
    if secs < 86400:
        return f"{secs // 3600}h ago"
    return f"{secs // 86400}d ago"


def _supersede_note(remaining: list[str], meta: dict | None) -> str:
    """One line telling the user a leftover chain was replaced."""
    meta = meta or {}
    # "running" here means a crash leftover: a live chain would hold the lock.
    status = "paused" if meta.get("status") == "paused" else "leftover"
    parts = [f"Replaced a {status} chain"]
    age = _format_age(meta.get("updated_at"))
    if age:
        parts.append(f"from {age}")
    if remaining:
        parts.append(f"(stopped at {remaining[0].replace('_', ' ')})")
    return " ".join(parts) + " with this one."


def _start_notice(entry: _QueuedChain) -> str:
    """The one line that opens a chain, written for that entry's own plan."""
    preset = entry.preset
    text = (
        f"Starting **{preset}** chain from our plan. I'll build, review, "
        f"verify"
        + (", release and merge automatically." if preset == "ship"
           else " and release." if preset == "hold"
           else ".")
    )
    if entry.upgraded:
        text += "\nNo reason to hold given, so this will merge on its own."
    elif entry.hold_reason:
        text += f"\nHolding the merge for you: {entry.hold_reason}."
    return text


async def _drain_chains(ctx: RequestContext, session_id: str) -> None:
    """Run this session's queued /chain plans, one at a time, under the lock.

    Holding the channel lock means no chain is live on this session (every
    chain path runs under it), so any chain state still stored is a paused
    or crashed leftover and the newer plan supersedes it. The start notice
    goes out first so a supersede note can never land above it.
    """
    try:
        # Announce the plan queued right now. A newer plan that replaces it
        # before the lock is held gets its own notice below, so the user never
        # reads one plan's preset over another plan's chain.
        announced = _pending_chains.get(session_id)
        if announced is not None:
            await _send_quiet(ctx, _start_notice(announced))
        async with _get_channel_lock(ctx.channel_id):
            while (entry := _pending_chains.pop(session_id, None)) is not None:
                if entry is not announced:
                    await _send_quiet(ctx, _start_notice(entry))
                announced = None
                remaining = ctx.store.get_autopilot_chain(session_id)
                if remaining:
                    meta = ctx.store.get_autopilot_chain_meta(session_id)
                    log.info(
                        "BOT_CMD /chain: superseding stored chain for "
                        "session %s (meta=%s, remaining=%s)",
                        session_id, meta, remaining,
                    )
                    ctx.store.clear_chain_state(session_id)
                    await _send_quiet(ctx, _supersede_note(list(remaining), meta))

                if entry.plan_body:
                    # What was already tried in the files this plan changes
                    # rides into the build with it. The chat session was told
                    # to check before emitting (CHAIN_CONTEXT); this is the
                    # deterministic half, for the turn that did not. Fails
                    # open: no history, the plan goes alone.
                    block = await asyncio.to_thread(
                        prior_art.collect, entry.repo_path, entry.plan_body,
                    )
                    ctx.store.set_chain_plan_override(
                        session_id, prior_art.attach(entry.plan_body, block),
                    )

                try:
                    await workflows.on_conversational_chain(
                        ctx, entry.source_id, entry.preset,
                        hold_reason=entry.hold_reason,
                    )
                except Exception:
                    log.exception(
                        "Conversational chain failed for session %s", session_id,
                    )
    finally:
        _chain_drainers.discard(session_id)
