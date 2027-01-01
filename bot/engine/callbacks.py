"""Button callbacks: one dispatcher from a callback id to the handler that owns it."""

from __future__ import annotations

import logging
import time
from pathlib import Path

from bot import config
from bot.claude.types import Instance, InstanceOrigin, InstanceStatus
from bot.engine import missed, recap
from bot.engine import (
    lifecycle,
    workflows,
)
from bot.engine.directives.choices import offer_labels_for
from bot.platform.base import RequestContext
from bot.platform.formatting import (
    action_button_specs,
    expanded_button_specs,
    format_expanded_result_chunks,
    format_result_md,
    merge_failed_button_specs,
    mode_label,
)
from bot.platform.recording import buttons_data, one_event
from bot.engine.branch_actions import (
    _finish_branch_action,
    _finish_resolved_branch,
    branch_action_slot,
    discard_progress_text,
    merge_progress_text,
    perform_discard,
    show_branch_progress,
)
from bot.engine.cmd_state import _clear_chain_on_manual_finalize
from bot.engine.instance_cmds import (
    _start_retry,
    on_cut_off_release,
    on_new,
    on_share,
    perform_kill,
)
from bot.engine.resolver import (
    _on_resolve_cancel,
    _on_resolve_merge,
    _resolver_in_flight,
)

log = logging.getLogger(__name__)


# --- Callback dispatch ---

async def _clear_expand_overflow(ctx: RequestContext, inst: Instance) -> list[str]:
    """Delete the follow-up messages a previous Expand posted.

    Expand spills a long result across extra messages; Collapse (or a second
    Expand) has to take them back down, or the thread accumulates orphaned
    halves of an answer nobody asked for twice.

    Returns the ids that are gone, for the event log. One that Discord would
    not delete is dropped from the instance all the same, and not in there.
    """
    if not inst.expand_msg_ids:
        return []
    gone: list[str] = []
    for msg_id in list(inst.expand_msg_ids):
        try:
            if await ctx.messenger.delete_message(ctx.channel_id, msg_id) is not False:
                gone.append(msg_id)
        except Exception:
            log.debug("Could not delete expand overflow message %s", msg_id)
    inst.expand_msg_ids.clear()
    ctx.store.update_instance(inst)
    return gone


async def _on_kill(ctx: RequestContext, inst: Instance, source_msg_id: str | None) -> None:
    await perform_kill(ctx, inst, source_msg_id)


async def _chain_goes_on(ctx: RequestContext, inst: Instance, source_msg_id: str | None) -> bool:
    """Does a chain stand still at this run? Then its step runs again, now.

    A retry of the bare prompt would do the work beside the chain, which would
    still stand there and read nothing of it.
    """
    session_id = ctx.store.chain_stopped_at(inst.id)
    if session_id is None:
        return False
    await workflows.resume_autopilot_chain(ctx, inst.id, source_msg_id, session_id)
    return True


async def _on_retry(ctx: RequestContext, inst: Instance, source_msg_id: str | None) -> None:
    if await _chain_goes_on(ctx, inst, source_msg_id):
        return
    started = await _start_retry(ctx, inst, source_msg_id)
    if not started:
        return
    new_inst, handle = started
    async with ctx.runner.rerun_lock_scope(new_inst):
        await lifecycle.run_instance(ctx, new_inst, handle=handle)
    await lifecycle.backfill_thread_session(ctx, new_inst)


async def _on_log(ctx: RequestContext, inst: Instance, source_msg_id: str | None) -> None:
    if inst.result_file and Path(inst.result_file).exists():
        await ctx.messenger.send_file(
            ctx.channel_id, inst.result_file, f"{inst.id}.md",
            caption=f"Full output for {inst.display_id()}",
        )
        return
    text = inst.error or inst.summary or "No output recorded."
    escaped = ctx.messenger.escape(text)
    if source_msg_id:
        await ctx.messenger.edit_text(ctx.channel_id, source_msg_id, escaped)
    else:
        await ctx.messenger.send_text(ctx.channel_id, escaped)


async def _on_diff(ctx: RequestContext, inst: Instance, source_msg_id: str | None) -> None:
    if inst.diff_file and Path(inst.diff_file).exists():
        await ctx.messenger.send_file(
            ctx.channel_id, inst.diff_file, f"{inst.id}.diff",
            caption=f"Diff for {inst.display_id()}",
        )
    else:
        await ctx.messenger.send_text(ctx.channel_id, "No diff available.")


async def _on_merge(ctx: RequestContext, inst: Instance, source_msg_id: str | None) -> None:
    tapped_at = time.time()
    # Resolver in flight: reject, the user must Cancel the resolver first.
    if _resolver_in_flight(ctx, inst.id):
        await ctx.messenger.send_text(
            ctx.channel_id,
            "Cannot retry merge while the resolver is running. Tap **Cancel** first.",
        )
        return
    with branch_action_slot(inst) as claimed:
        if not claimed:
            # The first tap's progress line is already on the card.
            log.info("Merge tap on %s ignored: one is already running", inst.id)
            return
        _clear_chain_on_manual_finalize(ctx.store, inst.session_id, "Merge button")
        on_card = recap.card_record(ctx.store, ctx.channel_id, source_msg_id) is not None
        # Early guard: branch already cleared by a prior merge/discard
        if not inst.branch:
            msg = await ctx.runner.merge_branch(inst)  # returns "Already merged (...)"
            await _finish_resolved_branch(
                ctx, inst, msg, await _off_card(ctx, source_msg_id, on_card))
            return
        if on_card:
            # Tapped on the end card: the card stays, the progress and the
            # outcome go in a message of their own.
            source_msg_id = await recap.move_branch_action_off_card(
                ctx, source_msg_id, merge_progress_text(inst))
        else:
            await show_branch_progress(ctx, source_msg_id, merge_progress_text(inst))
        # The "merged" tag lands inside merge_from_user, before the close.
        escaped, msg = await workflows.merge_from_user(ctx, inst, owner_approved=ctx.is_owner)
        keep_open = workflows.merge_blocks_ship(msg)
        await _finish_branch_action(
            ctx, inst, escaped, source_msg_id,
            keep_open=keep_open or on_card,
            kept_buttons=merge_failed_button_specs(inst.id),
            on_card=on_card, at=tapped_at,
        )
        if on_card and not inst.branch:
            await recap.branch_resolved(ctx, keep_open=keep_open, at=tapped_at)


async def _off_card(ctx: RequestContext, source_msg_id: str | None,
                    on_card: bool) -> str | None:
    """Where an "already resolved" answer goes: over the tapped message, or,
    tapped on the end card, below it with the card's branch row taken off
    (the card itself is never overwritten)."""
    if not on_card:
        return source_msg_id
    await recap.take_branch_row_off(ctx, source_msg_id)
    return None


async def _on_discard(ctx: RequestContext, inst: Instance, source_msg_id: str | None) -> None:
    tapped_at = time.time()
    with branch_action_slot(inst) as claimed:
        if not claimed:
            log.info("Discard tap on %s ignored: a merge or discard is running", inst.id)
            return
        on_card = recap.card_record(ctx.store, ctx.channel_id, source_msg_id) is not None
        # Early guard: branch already cleared by a prior merge/discard
        if not inst.branch:
            _clear_chain_on_manual_finalize(ctx.store, inst.session_id, "Discard button")
            outcome = await ctx.runner.discard_branch(inst)  # returns "Already discarded (...)"
            await _finish_resolved_branch(
                ctx, inst, outcome.message, await _off_card(ctx, source_msg_id, on_card))
            return
        if on_card:
            source_msg_id = await recap.move_branch_action_off_card(
                ctx, source_msg_id, discard_progress_text(inst))
        else:
            await show_branch_progress(ctx, source_msg_id, discard_progress_text(inst))
        outcome = await perform_discard(ctx, inst, "Discard button")
        escaped = ctx.messenger.escape(outcome.message)
        await _finish_branch_action(ctx, inst, escaped, source_msg_id,
                                    keep_open=on_card, on_card=on_card, at=tapped_at)
        if on_card and not inst.branch:
            await recap.branch_resolved(ctx, at=tapped_at)


async def _on_expand(ctx: RequestContext, inst: Instance, source_msg_id: str | None) -> None:
    if not inst.result_file or not Path(inst.result_file).exists():
        await ctx.messenger.send_text(ctx.channel_id, "Result file not available.")
        return
    result_text = Path(inst.result_file).read_text(encoding="utf-8")
    # Expand posts the WHOLE result: chunk 0 replaces the card, the rest
    # follow as plain messages. Collapse deletes the follow-ups again.
    chunks = format_expanded_result_chunks(inst, result_text)
    buttons = expanded_button_specs(
        inst, choices=offer_labels_for(ctx.store, ctx.channel_id, inst.id, source_msg_id))
    # The result's own event already holds the text, so this one has none.
    with one_event("expand", ctx.channel_id, instance_id=inst.id, data={
            "removed": [], "buttons": buttons_data(buttons),
            "in_place": bool(source_msg_id)}) as event:
        event.data["removed"] = await _clear_expand_overflow(ctx, inst)
        head = ctx.messenger.markdown_to_markup(chunks[0])
        if source_msg_id:
            event.ids.append(source_msg_id)
            event.edited(await ctx.messenger.edit_text(
                ctx.channel_id, source_msg_id, head, buttons))
        else:
            event.ids.append(await ctx.messenger.send_text(ctx.channel_id, head, buttons))
        # A table takes more room in Discord than in the text it was cut from.
        for extra in (piece for chunk in chunks[1:] for piece in
                      ctx.messenger.chunk_message(ctx.messenger.markdown_to_markup(chunk))):
            msg_id = await ctx.messenger.send_text(ctx.channel_id, extra, silent=True)
            event.ids.append(msg_id)
            if msg_id:
                inst.expand_msg_ids.append(str(msg_id))
    if chunks[1:]:
        ctx.store.update_instance(inst)


async def _on_collapse(ctx: RequestContext, inst: Instance, source_msg_id: str | None) -> None:
    with one_event("collapse", ctx.channel_id, instance_id=inst.id, data={
            "removed": [], "in_place": bool(source_msg_id)}) as event:
        event.data["removed"] = await _clear_expand_overflow(ctx, inst)
        collapsed = format_result_md(inst, preview=inst.read_result_text())
        buttons = action_button_specs(
            inst, show_expand=True,
            choices=offer_labels_for(ctx.store, ctx.channel_id, inst.id, source_msg_id))
        event.data["buttons"] = buttons_data(buttons)
        markup = ctx.messenger.markdown_to_markup(collapsed)
        if source_msg_id:
            event.ids.append(source_msg_id)
            event.edited(await ctx.messenger.edit_text(
                ctx.channel_id, source_msg_id, markup, buttons))
        else:
            event.ids.append(await ctx.messenger.send_text(ctx.channel_id, markup, buttons))


async def _on_continue_autopilot(
    ctx: RequestContext, inst: Instance, source_msg_id: str | None,
) -> None:
    if await _chain_goes_on(ctx, inst, source_msg_id):
        return
    if inst.status == InstanceStatus.FAILED and not inst.cut_off:
        # The button of a run a limit stopped, and its chain stands there no more.
        # It may stand at a later step by now, with a question this tap does not
        # answer.
        await ctx.messenger.send_text(ctx.channel_id, "That step already went on, or its chain has ended.")
        return
    # Resume the stored chain verbatim. Do NOT re-slice from a default step
    # list, which would re-inject "merge" into Hold chains.
    resumed = await workflows.resume_autopilot_chain(
        ctx, inst.id, source_msg_id, inst.session_id,
    )
    if resumed is None:
        await ctx.messenger.send_text(ctx.channel_id, "No paused chain to continue.")


async def _on_continue_ppu(
    ctx: RequestContext, inst: Instance, source_msg_id: str | None,
) -> None:
    # Pay-per-use is for single runs. A chain goes on with the accounts it has.
    if await _chain_goes_on(ctx, inst, source_msg_id):
        return
    if not config.API_FALLBACK_ENABLED:
        await ctx.messenger.send_text(ctx.channel_id, "API fallback not configured.")
        return
    # Budget gate: refuse if the daily cap is exhausted
    daily_spend = ctx.store.get_fallback_spend_today()
    if daily_spend >= config.API_FALLBACK_DAILY_MAX_USD:
        await ctx.messenger.send_text(
            ctx.channel_id,
            f"API fallback budget exhausted "
            f"(${daily_spend:.2f}/${config.API_FALLBACK_DAILY_MAX_USD:.2f} today). "
            "Waiting for free auto-retry instead.",
        )
        return
    # Cancel pending cooldown auto-retry
    ctx.store.drop_planned_retry(inst)
    started = await _start_retry(ctx, inst, source_msg_id, pay_per_use=True)
    if not started:
        return
    new_inst, handle = started
    async with ctx.runner.rerun_lock_scope(new_inst):
        await lifecycle.run_instance(ctx, new_inst, handle=handle)
    # Pay-per-use is the manual twin of the cooldown auto-retry: it fires
    # from the same usage-limit card, so it needs the same backstop.
    await lifecycle.backfill_thread_session(ctx, new_inst)


async def _on_mode(
    ctx: RequestContext, target: str, instance_id: str, source_msg_id: str | None,
) -> None:
    current = ctx.effective_mode
    ctx.update_mode(target)
    actual = ctx.effective_mode  # may be capped by mode_ceiling

    # Update source message buttons to reflect new mode
    inst = ctx.store.get_instance(instance_id)
    if inst and source_msg_id:
        inst.mode = actual
        ctx.store.update_instance(inst)
        # Third place that used to guess "is there more behind Expand?"
        # from the result file's size. The delivery path records it.
        show_expand = bool(inst.result_collapsed and inst.result_file)
        buttons = action_button_specs(
            inst, show_expand=show_expand,
            choices=offer_labels_for(ctx.store, ctx.channel_id, inst.id, source_msg_id))
        await ctx.messenger.edit_text(ctx.channel_id, source_msg_id, None, buttons)

    capped = actual != target and ctx.mode_ceiling
    note = (f" (capped \u2014 your ceiling is {mode_label(ctx.mode_ceiling)})"
            if capped else "")
    if actual == current and not capped:
        return  # same effective mode, skip duplicate message
    # Capped: always explain why, even on repeat taps.
    await ctx.messenger.send_text(
        ctx.channel_id, f"Mode: {mode_label(actual)}{note}", silent=True,
    )


# Buttons that act on one recorded instance, which is looked up first: a
# missing one gets "Instance not found." and the handler never runs.
_INSTANCE_ACTIONS = {
    "kill": _on_kill,
    "retry": _on_retry,
    "log": _on_log,
    "diff": _on_diff,
    "merge": _on_merge,
    "discard": _on_discard,
    "expand": _on_expand,
    "collapse": _on_collapse,
    "continue_autopilot": _on_continue_autopilot,
    "continue_ppu": _on_continue_ppu,
    "missed": missed.on_missed_tap,
}

# Workflow step buttons: action -> the ``workflows`` facade function it calls,
# by name. It is read off the facade at tap time, so a harness patching the
# facade (on_autopilot is one of the two names allowed) is still honoured.
# ``amend`` re-runs the chain's done step with the verifier's rationale, and
# ``continue_anyway`` clears needs_input on a verify_release and resumes.
_WORKFLOW_ACTIONS = {
    "plan": "on_plan",
    "build": "on_build",
    "review_plan": "on_review_plan",
    "apply_revisions": "on_apply_revisions",
    "review_code": "on_review_code",
    "tldr": "on_tldr",
    "where": "on_where",
    "fresh_start": "on_fresh_start",
    "commit": "on_commit",
    "autopilot": "on_autopilot",
    "autopilot_hold": "on_autopilot_hold",
    "build_and_ship": "on_build_and_ship",
    "amend": "on_amend_done",
    "continue_anyway": "on_continue_anyway",
    "sess_resume": "on_sess_resume",
}

# Steps with a button of their own: a cut-off one goes on through that button's
# handler, which knows its branch, its locks and what follows it.
_BUTTON_STEPS = frozenset({
    InstanceOrigin.PLAN, InstanceOrigin.BUILD, InstanceOrigin.REVIEW_PLAN,
    InstanceOrigin.APPLY_REVISIONS, InstanceOrigin.REVIEW_CODE,
    InstanceOrigin.COMMIT, InstanceOrigin.DONE,
})


async def on_cut_off_step(ctx: RequestContext, inst: Instance) -> None:
    """Carry on one step outside a chain that a restart cut off.

    Released by the restart queue, under the channel lock. A step goes on in its
    own branch and worktree, and not as a message in the main checkout.
    """
    ctx.cut_off_id = inst.id
    source = ctx.store.get_instance(inst.parent_id) if inst.parent_id else None
    if inst.origin in _BUTTON_STEPS and source:
        await handle_callback(ctx, inst.origin.value, source.id)
    elif inst.origin == InstanceOrigin.RESOLVE_MERGE and source:
        await _on_resolve_merge(ctx, source.id, None)
    elif inst.origin == InstanceOrigin.RELEASE and not inst.branch:
        await on_cut_off_release(ctx, inst)
    else:
        await _on_retry(ctx, inst, None)


_MODE_ACTIONS = {"mode_explore": "explore", "mode_plan": "plan", "mode_build": "build"}


async def handle_callback(
    ctx: RequestContext,
    action: str,
    instance_id: str,
    source_msg_id: str | None = None,
) -> bool | None:
    """Dispatch a button callback action. False only for a close that did not get
    through to the chat."""
    if action in _INSTANCE_ACTIONS:
        inst = ctx.store.get_instance(instance_id)
        if not inst:
            await ctx.messenger.send_text(ctx.channel_id, "Instance not found.")
            return
        await _INSTANCE_ACTIONS[action](ctx, inst, source_msg_id)

    elif action in _WORKFLOW_ACTIONS:
        step = getattr(workflows, _WORKFLOW_ACTIONS[action])
        await step(ctx, instance_id, source_msg_id)

    elif action == "done":
        inst = ctx.store.get_instance(instance_id)
        if inst:
            _clear_chain_on_manual_finalize(ctx.store, inst.session_id, "Done button")
        await workflows.on_done(ctx, instance_id, source_msg_id)

    elif action in _MODE_ACTIONS:
        await _on_mode(ctx, _MODE_ACTIONS[action], instance_id, source_msg_id)

    elif action == recap.CLOSE_ACTION:
        return await recap.on_close_tap(ctx, instance_id, source_msg_id, at=ctx.tapped_at)

    elif action == "missed_kind":
        await missed.on_missed_kind(ctx, instance_id, source_msg_id)

    elif action == "share":
        await on_share(ctx, instance_id)

    elif action == "resolve_merge":
        await _on_resolve_merge(ctx, instance_id, source_msg_id)

    elif action == "resolve_cancel":
        await _on_resolve_cancel(ctx, instance_id, source_msg_id)

    elif action == "wait":
        if source_msg_id:
            await ctx.messenger.edit_text(
                ctx.channel_id, source_msg_id, "Waiting... process is still running.",
            )
        else:
            await ctx.messenger.send_text(ctx.channel_id, "Waiting... process is still running.")

    elif action == "new":
        await on_new(ctx)

    else:
        # The platform layer acknowledged the tap before dispatching here, so
        # falling off the end of this chain produces a button that visibly
        # does nothing. Name the action instead: it is almost always a
        # button left over from an older build of the bot.
        log.warning("Unhandled button action %r (instance=%s)", action, instance_id)
        await ctx.messenger.send_text(
            ctx.channel_id,
            f"That button (`{action}`) isn't wired up in this version of the bot.",
            silent=True,
        )
