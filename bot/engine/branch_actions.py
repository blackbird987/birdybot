"""Merge, discard and /branches, and the cards a finished branch action leaves behind."""

from __future__ import annotations

import asyncio
import contextlib
import logging
from collections.abc import Callable, Iterator
from datetime import datetime, timezone
from pathlib import Path

from bot import config
from bot.claude.types import Instance, InstanceOrigin, InstanceStatus, KillOutcome
from bot.engine import workflows
from bot.engine.directives.choices import offer_labels_for
from bot.platform.base import RequestContext
from bot.platform.formatting import (
    action_button_specs,
)

from bot.claude.runner import (
    ClaudeRunner, DiscardOutcome, orphaned_releases,
)
from bot.engine.cmd_state import _clear_chain_on_manual_finalize
from bot.engine.resolver import _resolver_in_flight

log = logging.getLogger(__name__)


# --- One merge or discard per instance at a time ---

# A merge takes seconds (stash, merge, tag, two pushes) and the card showed
# nothing meanwhile, so the user tapped Merge again. Each extra tap queued on
# the repo lock and then merged, deployed and rewrote the card a second time.
# Instance id -> the repo and branch it had when the action began. A merge
# clears the instance's branch before it is over.
_BRANCH_ACTIONS_IN_FLIGHT: dict[str, tuple[str, str]] = {}
# The same pairs for actions that were accepted and have yet to claim a slot.
_ANNOUNCED: list[tuple[str, str]] = []


@contextlib.contextmanager
def branch_action_slot(inst: Instance) -> Iterator[bool]:
    """Claim the instance's one merge/discard slot; yields False if it is taken."""
    if inst.id in _BRANCH_ACTIONS_IN_FLIGHT:
        yield False
        return
    _BRANCH_ACTIONS_IN_FLIGHT[inst.id] = (inst.repo_name or "", inst.branch or "")
    try:
        yield True
    finally:
        _BRANCH_ACTIONS_IN_FLIGHT.pop(inst.id, None)


def announce_branch_action(inst: Instance) -> Callable[[], None]:
    """Count a merge or discard as in flight before it gets to its slot. The
    own app answers at once and opens the thread first, and a second tap in
    between must not be offered or taken. Call the result when it is over."""
    pair = (inst.repo_name or "", inst.branch or "")
    _ANNOUNCED.append(pair)
    return lambda: _ANNOUNCED.remove(pair)


def branches_in_flight() -> frozenset[tuple[str, str]]:
    """``(repo, branch)`` of every merge and discard that is going on. Several
    instances share a branch, so whoever asks about one compares on this."""
    return frozenset(pair for pair in (*_BRANCH_ACTIONS_IN_FLIGHT.values(), *_ANNOUNCED) if pair[1])


async def show_branch_progress(
    ctx: RequestContext, source_msg_id: str | None, text: str,
) -> None:
    """Swap the tapped card for a progress line and take its buttons away.

    The buttons going is what stops a second tap; the line is what tells the
    user the first one landed. The outcome replaces it when the action ends.
    """
    if not source_msg_id:
        return
    try:
        await ctx.messenger.edit_text(ctx.channel_id, source_msg_id, text, None)
    except Exception:
        log.debug("Could not show branch progress on %s", source_msg_id, exc_info=True)


def merge_progress_text(inst: Instance) -> str:
    return f"⏳ Merging `{inst.branch}` into `{inst.original_branch}`…"


def discard_progress_text(inst: Instance) -> str:
    return f"⏳ Discarding `{inst.branch}`…"


def already_running_text(inst: Instance) -> str:
    return f"A merge or discard of {inst.display_id()} is already running."


# --- /merge ---

async def on_merge(ctx: RequestContext, text: str) -> None:
    text = text.strip()
    if not text:
        await ctx.messenger.send_text(ctx.channel_id, "Usage: /merge <id|name>")
        return

    inst = ctx.store.get_instance(text)
    if not inst:
        await ctx.messenger.send_text(ctx.channel_id, f"Instance '{text}' not found.")
        return

    with branch_action_slot(inst) as claimed:
        if not claimed:
            await ctx.messenger.send_text(ctx.channel_id, already_running_text(inst))
            return
        text, _ = await workflows.merge_from_user(ctx, inst, owner_approved=ctx.is_owner)
    await ctx.messenger.send_text(ctx.channel_id, text)


# --- /discard ---

async def on_discard(ctx: RequestContext, text: str) -> None:
    text = text.strip()
    if not text:
        await ctx.messenger.send_text(ctx.channel_id, "Usage: /discard <id|name>")
        return

    inst = ctx.store.get_instance(text)
    if not inst:
        await ctx.messenger.send_text(ctx.channel_id, f"Instance '{text}' not found.")
        return

    with branch_action_slot(inst) as claimed:
        if not claimed:
            await ctx.messenger.send_text(ctx.channel_id, already_running_text(inst))
            return
        if not inst.branch:
            outcome = await ctx.runner.discard_branch(inst)  # "Already discarded (...)"
            await _finish_resolved_branch(ctx, inst, outcome.message, None)
            return
        outcome = await perform_discard(ctx, inst, "/discard")
    await ctx.messenger.send_text(ctx.channel_id, outcome.message)


async def perform_discard(ctx: RequestContext, inst: Instance, op: str) -> DiscardOutcome:
    """Discard a build branch: the one path behind /discard and the Discard button.

    Stops a merge-conflict resolver still working in the worktree, ends any
    chain on the session, deletes the worktree and branch, and only when the
    branch is really gone drops the pending merge and the branch refs on every
    instance. A discard that was skipped or that git refused leaves all of that
    in place, so Merge and Discard keep working on the branch that survived.
    The two callers were near-copies that disagreed on the resolver, the chain
    and the failure test, which was a search for "failed" in the message.
    """
    # Clear resolver_id BEFORE awaiting the kill so the outer
    # _on_resolve_merge wait_for sees "externally handled" the moment it
    # resumes, and the resolver cannot race the branch teardown.
    live_resolver = _resolver_in_flight(ctx, inst.id)
    if live_resolver:
        ctx.store.set_pending_merge_resolver(inst.id, None)
        killed = await ctx.runner.kill_and_wait(live_resolver, timeout=10)
        if killed == KillOutcome.FORCE_CLEARED:
            resolver_inst = ctx.store.get_instance(live_resolver)
            if resolver_inst and resolver_inst.status == InstanceStatus.RUNNING:
                resolver_inst.status = InstanceStatus.KILLED
                resolver_inst.finished_at = datetime.now(timezone.utc).isoformat()
                ctx.store.update_instance(resolver_inst, critical=True)
    _clear_chain_on_manual_finalize(ctx.store, inst.session_id, op)
    branch_name = inst.branch  # Save before discard clears it
    outcome = await ctx.runner.discard_branch(inst)
    ctx.store.update_instance(inst)
    if not outcome.failed:
        ctx.store.clear_pending_merge(inst.id)
        if branch_name and not outcome.preserved_branch:
            workflows.clear_stale_branches(ctx.store, branch_name)
    return outcome


# --- /branches ---

async def on_branches(ctx: RequestContext) -> None:
    """List unmerged bot-managed branches across all repos."""
    repos = ctx.store.list_repos()
    if not repos:
        await ctx.messenger.send_text(ctx.channel_id, "No repos configured.")
        return

    # Collect branches and worktrees tracked by ANY instance
    active_branches: set[str] = set()
    active_worktrees: set[str] = set()
    for inst in ctx.store.list_instances(all_=True):
        if inst.branch:
            active_branches.add(inst.branch)
        if inst.worktree_path:
            active_worktrees.add(inst.worktree_path)

    lines: list[str] = []
    total_orphans = 0
    for repo_name, repo_path in repos.items():
        if not Path(repo_path).is_dir():
            continue
        # Orphan branches
        orphan_branches = ClaudeRunner.scan_orphan_branches(repo_path, active_branches)
        # Orphan worktrees
        orphan_wts = ClaudeRunner.scan_orphan_worktrees(repo_path, active_worktrees)
        # Release tags stranded outside the checked-out line. Same category
        # of leak as an orphaned branch (something the repo still lists as
        # existing that nothing can reach), but far quieter, because a tag
        # keeps its commits alive and `git tag` keeps printing the version
        # as though it shipped. Reported as a backlog here rather than on
        # every merge, where only the newest one is worth interrupting for.
        orphan_tags = (
            await asyncio.to_thread(orphaned_releases, repo_path)
            if config.RELEASE_ANCESTRY_CHECK else []
        )
        repo_orphans = len(orphan_branches) + len(orphan_wts) + len(orphan_tags)
        if repo_orphans:
            total_orphans += repo_orphans
            lines.append(f"**{repo_name}** ({repo_orphans} orphaned)")
            for b in orphan_branches[:10]:
                lines.append(f"  `{b}` (branch)")
            for w in orphan_wts[:10]:
                lines.append(f"  `{w}` (worktree)")
            for t in orphan_tags[:10]:
                lines.append(f"  `{t}` (release not in HEAD)")
            if len(orphan_tags) > 10:
                lines.append(f"  …and {len(orphan_tags) - 10} more release tags")

    if not lines:
        await ctx.messenger.send_text(
            ctx.channel_id,
            "No orphaned branches, worktrees or release tags found.",
        )
        return

    header = f"**Orphaned** ({total_orphans} total)\n\n"
    text = header + "\n".join(lines)
    markup = ctx.messenger.markdown_to_markup(text)
    await ctx.messenger.send_text(ctx.channel_id, markup)


# --- Post-merge/discard button cleanup ---

async def _strip_post_merge_buttons(
    ctx: RequestContext, inst: Instance, skip_msg_id: str | None = None,
) -> None:
    """Edit the result embed to remove Merge/Discard buttons after branch resolution.

    skip_msg_id: if the caller already edited this message (e.g. source_msg_id
    from a button click), skip it to avoid a double-edit race.
    """
    msg_ids = inst.message_ids.get(ctx.platform, [])
    if not msg_ids:
        return
    result_msg_id = msg_ids[-1]
    if result_msg_id == skip_msg_id:
        return  # Already handled by the caller's edit
    try:
        # Buttons only -- edit_text(text=None) leaves the body alone. It used
        # to re-render the message from format_result_md(), which on a result
        # posted inline meant replacing the last chunk of the actual answer
        # with a two-line summary card, and on a collapsed one threw away the
        # preview. Nothing about resolving a branch should rewrite what a
        # finished session said.
        buttons = action_button_specs(
            inst, choices=offer_labels_for(ctx.store, ctx.channel_id, inst.id, result_msg_id))
        await ctx.messenger.edit_text(ctx.channel_id, result_msg_id, None, buttons)
    except Exception:
        log.debug("Failed to strip buttons from %s result message", inst.id)


async def _finish_resolved_branch(
    ctx: RequestContext, inst: Instance, msg: str, source_msg_id: str | None,
) -> None:
    """Report a merge/discard against a branch that was already resolved.

    The Merge and Discard branches of the button dispatcher held byte-identical
    copies of this, which is the drift shape perform_kill was written to end:
    the history cleanup below was added to one of them first.
    """
    ctx.store.clear_pending_merge(inst.id)
    # History may still record the original branch -- clean it up so future
    # sessions don't see a stale "(branch: X)" line.
    try:
        from bot.store import history as history_mod
        stale = history_mod.get_branch_for_instance(inst.id)
        if stale:
            history_mod.clear_branch(stale)
    except Exception:
        pass
    await _show_outcome(ctx, source_msg_id, ctx.messenger.escape(msg), None)


async def _show_outcome(
    ctx: RequestContext, source_msg_id: str | None, escaped: str, buttons: list | None,
) -> None:
    """Put the outcome over the source message, or below when there is none or
    it is gone: a merge may never end without a word."""
    if source_msg_id:
        # ``is False``: only a platform that says so failed to edit.
        shown = await ctx.messenger.edit_text(ctx.channel_id, source_msg_id, escaped, buttons)
        if shown is not False:
            return
        log.info("Outcome posted anew: message %s could not be edited", source_msg_id)
    await ctx.messenger.send_text(ctx.channel_id, escaped, buttons)


async def _finish_branch_action(
    ctx: RequestContext, inst: Instance, escaped: str, source_msg_id: str | None,
    *, keep_open: bool = False, kept_buttons: list | None = None,
    on_card: bool = False, at: float | None = None,
) -> None:
    """Post the outcome of a merge/discard and tidy up if the branch is gone.

    `escaped` arrives ready to send because Merge appends an unescaped failure
    banner to it and Discard does not; everything after that point was the same
    thirteen lines in both branches. `keep_open` holds a post-Done thread open
    when the merge landed on a tree that must not ship (``merge_blocks_ship``):
    closing it would archive the only notice the user gets. `kept_buttons` go
    on the outcome when the branch survived: a failed merge's banner names Try
    Merge Again and Resolve, and the progress line took the old buttons away.

    `on_card`: tapped on an end card, so `source_msg_id` is the outcome's own
    line, not the result card. That line gets no buttons of the instance's
    (the end card still has them). An instance whose result card was left to
    the end card (`card_left_out`) has only a status line to strip, which
    must not gain any.

    `at`: when the owner tapped. With the branch gone and nothing else open,
    that is them closing the session. On an end card ``recap.branch_resolved``
    asks the same, because there the card decides whether it stays open.
    """
    from bot.engine import recap
    if inst.branch:
        buttons = kept_buttons
    elif on_card or not source_msg_id:
        buttons = None
    else:
        # Pass updated buttons when branch was resolved (strips Merge/Discard)
        buttons = action_button_specs(
            inst, choices=offer_labels_for(ctx.store, ctx.channel_id, inst.id, source_msg_id))
    await _show_outcome(ctx, source_msg_id, escaped, buttons)
    # Also strip buttons from the result embed if it's a different message
    if not inst.branch and not inst.card_left_out:
        await _strip_post_merge_buttons(ctx, inst, skip_msg_id=source_msg_id)
    if at is not None and not inst.branch and not keep_open:
        recap.owner_finished(ctx, at)
    # Close thread if this was a post-Done merge/discard (branch resolved)
    if inst.origin == InstanceOrigin.DONE and not inst.branch and not keep_open:
        # Through the end card's gate: a card with open items keeps it open.
        await recap.close_thread(
            ctx.store, ctx.messenger, ctx.channel_id, skip_mention=True,
        )
