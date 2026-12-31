"""What a tap does, apart from where it was made.

A button in Discord and one in the own app both end here, so neither has a copy
of what the other does. Each function has two halves. The first one claims: it
looks at what is true now and takes it, with no await, so of two taps one wins and
the other hears that it is too late. ``Tap.after`` is the rest of the work, for
when the place the tap was made in has shown what came of it.

Deploys, the other machine's question and a held message have theirs next to the
rest of their code: ``deploy_flow.start_deploy``, ``peer_turns.tap`` and
``secret_door.resolve_hold``.
"""

from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import datetime, timezone
from functools import partial
from typing import TYPE_CHECKING, Any, Literal

from bot import auto_update, replay_queue, vault
from bot.claude.auth_health import account_dirs, account_label, clear_cache
from bot.claude.types import LIMIT_CANCELLED
from bot.discord import account_alerts
from bot.engine import cut_off, limit_wait, waiting
from bot.services.auth_sync import AccountStatus, collect_account_statuses

if TYPE_CHECKING:
    from bot.discord.bot import ClaudeBot

log = logging.getLogger(__name__)

RESOLVED = "This prompt was already resolved."
VAULT_FAILED = "The secret vault file can't be read, so nothing changed."


@dataclass(frozen=True)
class Tap:
    """What came of a tap. ``text`` is a sentence for the one who made it."""

    state: Literal["done", "stale", "refused"]
    text: str
    after: Callable[[], Awaitable[Any]] | None = None
    # What it was about (an entry of the queue file, a request), for its card in
    # Discord. Never empty when a key or a parent was settled.
    entry: dict | None = None

    @property
    def done(self) -> bool:
        return self.state == "done"


# --- A start that waits in the queue file --------------------------------------


def held_start(bot: ClaudeBot, action: str, qid: str) -> Tap:
    """``usage_run``, ``usage_queue`` or ``usage_cancel`` on a held start."""
    if action == "usage_cancel":
        return _cancel_held(bot, qid)
    if action == "usage_queue":
        return _queue_held(qid)
    return _run_held(bot, qid)


def _cancel_held(bot: ClaudeBot, qid: str) -> Tap:
    entry = replay_queue.take(qid)
    if entry is None:
        return Tap("stale", RESOLVED)
    parent = None
    if entry.get("source") in ("spawn_dispatch", "parent_reply"):
        # The weekly brake held a child's turn. Without it the child never
        # reports, so its wave must hear that it is not coming.
        parent = bot._stamp_brake_time(entry["channel_id"], "held_cancelled_at")
    if entry.get("continues"):
        # Without its entry nothing would ever carry this run on, and it would be
        # shown as busy until the next start put it back in the queue.
        cut_off.stop(bot._store, bot._store.get_instance(entry["continues"]),
                     "its start was cancelled", told=cut_off.CANCELLED_TEXT)
    from bot.discord.attachments import unlink_image_paths
    unlink_image_paths(entry.get("image_paths", []), site="cancel")

    async def tell_the_wave() -> None:
        from bot.discord import orchestrator
        await orchestrator.evaluate_wave_now(bot, parent)

    return Tap("done", "Cancelled.", tell_the_wave if parent else None, entry)


def _queue_held(qid: str) -> Tap:
    entry = replay_queue.mark(qid, status="queued")
    if entry is None:
        return Tap("stale", RESOLVED)
    from bot.discord.interactions import action_label
    from bot.discord.usage_notifier import next_window_end_utc
    # Which button was queued, so stacked entries can be told apart.
    label = f"{action_label(entry.get('action', ''))} queued" if entry.get("type") == "callback" else "Queued"
    unlock = int(next_window_end_utc().timestamp())
    return Tap("done", f"⏸ {label}, will run at <t:{unlock}:t>.", None, entry)


def _run_held(bot: ClaudeBot, qid: str) -> Tap:
    if bot._runner.holds(by_person=True) and any(
        e.get("qid") == qid and replay_queue.is_brake(e) for e in replay_queue.read_queue()
    ):
        # The bot is stopping and would refuse this start. The entry is safe in
        # the file.
        return Tap("refused", "The bot is about to restart. Try it again after that.")
    entry = replay_queue.take(qid)
    if entry is None:
        return Tap("stale", RESOLVED)
    # Taking it ended the reaper's exemption for its uploads, and Discord is asked
    # a few things before the replay. Restart their clock before any of that, or a
    # sweep can delete a picture this tap promised to look at.
    from bot.discord.attachments import refresh_image_retention
    refresh_image_retention(entry.get("image_paths", []))

    channel_id = entry["channel_id"]
    # Held by the weekly brake: this tap starts this one piece of work, whatever
    # the brake says, and is no consent for the usage gate.
    held = replay_queue.waits_for_brake(entry)
    if held:
        log.info("Usage brake: Run now on %s in %s", qid, channel_id)
        bot._stamp_brake_time(channel_id, "brake_released_at")
    else:
        _quiet_the_gate(bot, channel_id)
    return Tap("done", "Running now…", partial(_replay, bot, entry, held), entry)


def _quiet_the_gate(bot: ClaudeBot, channel_id: str) -> None:
    """One "now" is consent for this thread until the window ends."""
    from bot.discord.usage_notifier import next_window_end_utc
    bot._usage_gate_bypass[channel_id] = next_window_end_utc()


async def _replay(bot: ClaudeBot, entry: dict, held: bool) -> None:
    try:
        await bot._run_entry(entry, owner_started=held)
    except Exception:
        # Nobody waits for this. Without it Run now would just do nothing.
        log.exception("Run Now replay failed for %s", entry["channel_id"])


# --- A run parked until its limit resets ---------------------------------------


def parked_run(bot: ClaudeBot, instance_id: str, *, start: bool) -> Tap:
    """Start it now, or cancel it. ``cooldown_loop`` in ``app.py`` is what starts
    one, here only its time moves, so a chain goes on as after any other limit.

    After a cancel, a chain that waited for it stays at its step with its steps
    kept, and the thread says so."""
    store = bot._store
    inst = store.get_instance(instance_id)
    if not (inst and inst.cooldown_retry_at):
        return Tap("stale", "No pending auto-retry.")
    if start:
        inst.cooldown_retry_at = datetime.now(timezone.utc).isoformat()
        inst.unattended = False   # asked for by the owner, so the brake is not about it
        _quiet_the_gate(bot, str(inst.cooldown_channel_id))
        store.update_instance(inst)
        return Tap("done", "Starting within a minute.")
    channel_id = str(inst.cooldown_channel_id or inst.channel_id)
    chain = store.chain_waiting_for(inst.id)
    if chain is None:
        store.drop_planned_retry(inst)
        return Tap("done", "Auto-retry cancelled.")
    limit_wait.park(store, chain, LIMIT_CANCELLED)
    return Tap("done", "Auto-retry cancelled.", partial(
        limit_wait.tell, bot.messenger, store, channel_id, chain))


# --- A session that waits for the ones it started ------------------------------


def resume_parent(bot: ClaudeBot, token: str, channel_id: str) -> Tap:
    """Hand a parent what its helpers came back with. It is no word of the owner's,
    so the count of what one message may start goes on."""
    from bot.discord.orchestrator import pop_resume_payload, resume_card
    card = resume_card(bot, token)
    prompt = pop_resume_payload(bot, token)
    waiting.notify_changed()
    if prompt is None:
        return Tap("stale", "Resume payload expired or already consumed.")
    return Tap("done", "Going on.", partial(
        bot._replay_to_thread, channel_id, prompt, source="callback_resume"), {"msg_id": card})


# --- A key a session asked for -------------------------------------------------


def key_request(
    bot: ClaudeBot, token: str, *, allow: bool, user_id: int, user_name: str,
) -> Tap:
    """Allow or Deny. The token outlives a restart. Names only, never a value."""
    try:
        req = vault.pop_request(token)
        granted = bool(req and allow and vault.grant(req["name"], req["repo"]))
    except vault.VaultUnavailable:
        return Tap("refused", VAULT_FAILED)
    waiting.notify_changed()
    if req is None:
        return Tap("stale", "That request is gone.")
    name, repo = req["name"], req["repo"]
    if not allow:
        return Tap("done", f"Denied: {repo} does not get `{name}`.", None, req)
    if not granted:
        return Tap("stale", f"`{name}` no longer exists.")
    chain = bot._store.get_autopilot_chain_meta(req.get("session_id"))
    if chain and chain.get("status") in ("running", "paused"):
        return Tap("done", f"Allowed: {repo} can use `{name}`, from its next session on.", None, req)
    return Tap("done", f"Allowed: {repo} can use `{name}`.", partial(
        bot._replay_to_thread, req["channel_id"],
        f"The owner allowed your request: ${name} is now in your environment. Carry on.",
        repo_name=repo, source="secret_allow", is_owner=True,
        user_id=str(user_id), user_name=user_name,
    ), req)


# --- An update of the bot ------------------------------------------------------


async def apply_update(bot: ClaudeBot, sha: str) -> auto_update.ApplyOutcome:
    """Land exactly the commit a card showed. ``finish_update`` is for after the
    outcome is shown, because it asks for the restart."""
    if bot._notifier is None:
        return auto_update.ApplyOutcome(
            "The bot is still starting. Try again in a moment.", keep_buttons=True)
    try:
        return await auto_update.apply_update(bot._runner, bot._notifier, sha)
    except Exception:
        log.exception("Auto-update: apply failed")
        return auto_update.ApplyOutcome(
            "The update could not be applied. Check the log.", keep_buttons=True)


async def finish_update(bot: ClaudeBot, outcome: auto_update.ApplyOutcome) -> None:
    await auto_update.finish_update(
        bot._runner, bot._notifier, outcome.n_commits, outcome.latest_msg)


def leave_update(bot: ClaudeBot, sha: str) -> Tap:
    """Off the lists for a day. The card in Discord keeps its Apply button."""
    if not auto_update.leave_for_later(bot._store, sha, time.time() + waiting.DAY):
        return Tap("stale", "This update was replaced by a newer one.")
    waiting.notify_changed()
    return Tap("done", "Left for later. Apply stays on this card.")


# --- A second session from the same conversation -------------------------------


@dataclass(frozen=True)
class Branched:
    thread_id: str
    # Opens the conversation in the new thread.
    after: Callable[[], Awaitable[None]]


async def branch_session(
    bot: ClaudeBot, instance_id: str, *, at_message: str | None, from_channel: str,
    access, user_id: int, user_name: str,
) -> Branched | str:
    """Copy a session up to one of its messages and open a thread for the copy.
    A sentence is why it did not work.

    The copy lives in the project dir of the repo's CURRENT path, so ``--resume``
    works also when the repo was moved since the instance froze its own.
    """
    from bot import config
    from bot.claude.session_fork import (
        encode_project_path, fork_session, get_last_assistant_uuid,
    )
    from bot.engine import sessions as sessions_mod
    from bot.engine import workflows

    inst = bot._store.get_instance(instance_id)
    if not inst:
        return "Instance not found."
    if not inst.session_id:
        return "Can't branch: this instance has no session."
    repo_name = inst.repo_name or ""
    repo_path = (bot._store.list_repos().get(repo_name) if repo_name else None) or inst.repo_path
    if not repo_path:
        return "Can't branch: no repo path for this session."

    dest_dir = config.CLAUDE_PROJECTS_DIR / encode_project_path(repo_path)
    src_path = dest_dir / f"{inst.session_id}.jsonl"
    if not src_path.exists():
        # Encoded differently, or under another account's projects root.
        found = await asyncio.to_thread(sessions_mod.find_session_file, inst.session_id)
        if not found:
            return "Can't branch: source session file not found."
        src_path = found
        # Beside its source: a session is pinned to the account that started it,
        # and under the primary one --resume would miss the copy.
        dest_dir = src_path.parent

    target = inst.jsonl_uuid_by_msg_id.get(at_message) if at_message else None
    if not target:
        target = await asyncio.to_thread(get_last_assistant_uuid, src_path)
        if not target:
            return "Can't branch: no fork point recorded."
    forked = await asyncio.to_thread(fork_session, src_path, target, dest_dir)
    if not forked:
        return "Branch failed. The log has the details."
    session_id = forked[0]
    log.info("Branched session %s -> %s at uuid %s", inst.session_id[:8], session_id[:8], target[:8])

    # 60 characters and the emoji stay well under Discord's 100 for a name.
    base = (inst.summary or inst.prompt or "branched session").strip()
    topic = f"\U0001f33f {(base.splitlines()[0] if base else 'branched')[:60]}"
    creator = None if access.is_owner else str(user_id)
    thread = await bot._forums.get_or_create_session_thread(
        repo_name or "_default", session_id, topic, origin="branch",
        user_id=creator, user_name=user_name if creator else None,
    )
    if not thread:
        return "Branch failed: couldn't create the thread."
    thread_id = str(thread.id)
    lookup = bot._forums.thread_to_project(thread_id)
    info = lookup[1] if lookup else None
    if info is not None:
        info.branched_from = from_channel
        bot._forums.save_forum_map()
    asyncio.create_task(bot._send_redirect(thread))
    ctx = bot._ctx(
        thread_id, session_id=session_id, repo_name=repo_name or None,
        thread_info=info, access_result=access, by_person=True,
    )
    ctx.user_id = str(user_id)
    ctx.user_name = user_name
    return Branched(thread_id, partial(workflows.on_sess_resume, ctx, session_id, source_msg_id=None))


# --- A Claude account ----------------------------------------------------------


async def account_statuses(bot: ClaudeBot) -> list[AccountStatus]:
    """How each account is, by the table The Ark reads: a login that Claude turned
    away looks fine in its file."""
    cooldowns = dict(getattr(bot._runner, "_account_cooldowns", {}) or {})
    try:
        sidelined = bot._store.sidelined_account_reasons()
    except Exception:
        sidelined = {}
    return await collect_account_statuses(account_dirs(), cooldowns, sidelined)


def check_accounts(bot: ClaudeBot) -> None:
    """Read the files again, as every start of a run does. It moves no run to another account."""
    clear_cache()
    try:
        bot._runner.reconcile_account_health()
    except Exception as exc:
        log.warning("Accounts: the look at their files failed (%s)", type(exc).__name__)


def retry_account(bot: ClaudeBot, account_dir: str) -> Tap:
    """On the loop: it changes the maps the runner picks an account by."""
    label = account_label(account_dir)
    outcome = bot._runner.retry_account_now(account_dir)
    if outcome == "cleared":
        return Tap("done", f"`{label}` is back in rotation, so the next task will try it. If it's still blocked it "
                           f"drops straight back out, and nothing else is affected.")
    if outcome == "usage":
        return Tap("stale", f"`{label}` isn't sidelined: it's waiting out a real usage limit with a real reset time. "
                            f"Clearing that would only send the next task into the limit it's waiting for.")
    return Tap("stale", f"Nothing to clear: `{label}` is already in rotation.")


def snooze_account(bot: ClaudeBot, account_dir: str) -> Tap:
    label = account_label(account_dir)
    if bot._store.snooze_account_alert(account_dir, account_alerts.snooze_deadline()):
        return Tap("done", f"Muted for {account_alerts.SNOOZE_DAYS} days. `{label}` stays out of rotation until it "
                           f"works again, and the bot keeps working on the accounts that do.")
    return Tap("stale", f"Nothing to mute: `{label}` is already back in rotation.")
