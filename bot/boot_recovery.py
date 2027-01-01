"""What a fresh boot does about the previous process: the portability audit,
the reboot note, orphaned progress cards, interrupted chains and stale
pending-prompt embeds.

All of it is called once from ``bot.app.run``.
"""

from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import Callable
from pathlib import Path

from bot import chain_again, config, fsutil, paths, reboot_requests, replay_queue, way_back
from bot.claude import memory as claude_memory
from bot.claude import sandbox
from bot.claude.types import InstanceOrigin
from bot.discord import by_itself, reach
from bot.engine import cut_off, limit_wait, notices
from bot.engine.pending import PendingPrompt
from bot.engine.turn_lock import HELD
from bot.platform.base import ButtonSpec, NotificationService
from bot.platform.formatting import redact_secrets
from bot.platform.recording import went_out
from bot.store.state import StateStore
from bot.textutil import code_block, parse_iso_utc, quoted

log = logging.getLogger(__name__)


def audit_repo_portability(store: StateStore) -> None:
    """Warn about registered repos that only exist on this machine.

    The state file is shared between machines, so a repo registered outside
    every known root simply will not be there after the next reboot into the
    other OS.  Worse, it can be a *second checkout* of a repo whose history
    all sits under the shared copy — identical contents, different folder, so
    nothing looks wrong except that no conversation in it can ever resume.
    That cost a night of 16-minute retry loops before anyone noticed, and the
    whole diagnosis is one line the bot was in a position to print at boot.

    Log-only, deliberately: which copy is the right one is a judgement call,
    and silently re-pointing a repo is a far worse failure than saying so.
    """
    log.info("%s", paths.describe())
    repos = store.list_repos()
    if not repos:
        return
    stray = {n: p for n, p in repos.items() if not paths.is_portable(p)}
    if not stray:
        return
    for name, path in sorted(stray.items()):
        log.warning(
            "Repo %r is outside every known root (%s) — it will not resolve "
            "on another machine sharing this state file, and CLI history "
            "written elsewhere for the same project will not be found from "
            "here. Re-register it under a shared root, or add its root to "
            "data/%s.",
            name, path, paths.ROOTS_FILENAME,
        )
    log.warning(
        "Repo portability: %d of %d registered repos are machine-local",
        len(stray), len(repos),
    )


async def read_reboot_note(notifier: NotificationService) -> dict | None:
    """If a reboot_message.json was left by a previous process, read and return it.

    The caller handles broadcasting, optional thread resume, and file cleanup.
    """
    import json
    try:
        data = json.loads(config.REBOOT_MSG_FILE.read_text(encoding="utf-8"))
    except (FileNotFoundError, json.JSONDecodeError):
        return None

    log.info(
        "Read reboot message for %s channel %s (deferred)",
        data.get("platform"), data.get("channel_id"),
    )
    return data


async def _give_back(messenger, p: PendingPrompt) -> None:
    """A message the restart caught while its words were being changed. Neither the
    old words nor the new ones run by themselves, so the thread gets the old ones."""
    words = p.own.words if p.own else p.prompt_text
    text = "The bot restarted while you were changing this message, so it was not sent."
    if names := [str(a.get("name")) for a in (p.own.attachments if p.own else []) if a.get("name")]:
        text += f" Add what came with it again: {', '.join(names)}."
    if words:
        text += f" It said:\n{words}"
    try:
        if p.message_id:
            await messenger.edit_text(p.channel_id, p.message_id, "Not sent, see below.", None)
        await messenger.send_text(p.channel_id, text)
    except Exception:
        log.exception("Could not give back a message that was being changed")


async def restore_pending_prompts(
    discord_bot, imported: list[PendingPrompt], leftovers: list[PendingPrompt],
) -> None:
    """Say on each "Queued" card what the restart did to the prompt behind it.

    The runs those prompts waited for are gone. *imported* ones are in the restart
    queue and will run on their own; *leftovers* (button presses, see
    ``docs/design/drain-queue.md``) are lost. Nothing on disk remembers those, so
    a slow Discord connection is waited out: otherwise the card would say
    "Queued" for good.
    """
    if not imported and not leftovers:
        return
    await discord_bot._wait_for_ready("restore_pending_prompts")
    log.info("Updating %d kept and %d lost pending-prompt cards", len(imported), len(leftovers))

    async def _say(p: PendingPrompt, text: str) -> None:
        if not p.message_id:
            return
        try:
            await discord_bot.messenger.edit_text(p.channel_id, p.message_id, text, None)
        except Exception:
            log.debug("Could not edit stale pending embed %s", p.message_id)

    for p in leftovers:
        if p.state == HELD:
            await _give_back(discord_bot.messenger, p)
            continue
        await _say(p, "Lost on restart. Please tap the button again." if p.callback_action
                   else "Lost on restart. Please send your message again.")
    for p in imported:
        # Already released: its card says "Running now" and must keep saying it.
        waiting = {e.get("qid") for e in replay_queue.read_queue()}
        if replay_queue.pending_qid(p) in waiting:
            await _say(p, "Kept through the restart. Will run shortly.")


async def cleanup_orphan_messages(
    notifier: NotificationService,
    orphans: list,
    auto_resuming_sessions: set[str] | None = None,
    drain_callback_channel_ids: set[str] | None = None,
    interrupt_reason: str | None = None,
) -> None:
    """Update thinking messages for instances that were interrupted by a restart.

    Finds the last message sent by each orphaned instance and edits it to show
    the interrupted status, so users see a clean resolution instead of a stale
    'processing...' indicator.

    A run that goes on by itself says that instead (bot/engine/cut_off.py). Of the
    others, those in a thread that resumes something else are left alone, to avoid
    the confusing "interrupted" → immediate restart sequence.

    ``interrupt_reason`` names the cause when startup managed to establish one
    (currently: the previous run was OOM-killed). It lands in the thread the
    user is actually looking at, which is the difference between "something
    happened at 2 AM" and an answer.
    """
    if not orphans:
        return
    _resuming = auto_resuming_sessions or set()
    _drain_cbs = drain_callback_channel_ids or set()
    await reach.wait_there()
    from bot.engine import lifecycle
    from bot.platform.base import MessageHandle
    for inst in orphans:
        cut_text = (cut_off.GOES_ON_TEXT if inst.goes_on_by_itself
                    else cut_off.STOPPED_TEXT if cut_off.cut_twice(inst) else None)
        if not cut_text and inst.session_id and inst.session_id in _resuming:
            continue

        for platform, msg_ids in inst.message_ids.items():
            if not msg_ids or platform not in notifier._messengers:
                continue
            messenger, _ = notifier._messengers[platform]
            # The last message_id is typically the thinking/progress message
            last_msg_id = msg_ids[-1]
            try:
                # A first turn that died has no thread bound to its session.
                channel_id = inst.channel_id
                if not channel_id and inst.session_id and hasattr(messenger, 'find_channel_for_session'):
                    channel_id = messenger.find_channel_for_session(inst.session_id)
                if not cut_text and channel_id and channel_id in _drain_cbs:
                    continue
                if channel_id:
                    handle = MessageHandle(
                        platform=platform,
                        _data={"message_id": last_msg_id, "channel_id": channel_id},
                    )
                    try:
                        await lifecycle.edit_progress(
                            messenger, handle,
                            cut_text or
                            f"{inst.display_id()} interrupted by bot restart"
                            + (f" — {interrupt_reason}" if interrupt_reason else ""),
                            "interrupted", inst.id,
                        )
                        log.info("Updated orphan thinking msg for %s in %s:%s",
                                 inst.id, platform, channel_id)
                    except Exception:
                        log.debug("Could not edit orphan thinking msg for %s", inst.id)
            except Exception:
                log.debug("Orphan message cleanup failed for %s", inst.id, exc_info=True)


async def resume_interrupted_chains(
    store, discord_bot, drain_callback_channel_ids: set[str],
    *, started: Callable[[], None] = lambda: None,
) -> None:
    """Find autopilot chains that were interrupted by restart and resume them.

    It returns when the last of them ended, which can take hours. ``started`` is
    called when all of them are on their way.

    Skips sessions whose thread already has a callback entry in the drain queue
    (that callback will replay the equivalent work).  Text-only drain entries
    do NOT suppress chain resume — they answer a user message but don't
    continue the autopilot chain.

    A step that a stop or a crash cut off (``cut_off.chain_run``) runs again in
    its own branch, told that it carries on. The second time in a row it does
    not: the chain ends there and the thread says why. Every path here that
    drops a chain also ends its cut-off run, whose card says that it goes on.

    Brief delay lets the first queued message start first and take its lock.
    """
    from datetime import datetime, timedelta, timezone

    from bot.engine.chain_git import read_cut_off_release
    from bot.engine.cmd_state import _get_channel_lock
    from bot.engine.release_steps import cut_off_release_text
    from bot.engine.step_spawn import _notify_user

    await by_itself.wait(discord_bot, "resume_interrupted_chains")

    # Brief delay to let the first queued message start and take its lock
    await asyncio.sleep(5)

    all_chains = store.get_all_autopilot_chains()
    if not all_chains:
        return

    log.info("Found %d interrupted autopilot chains to resume", len(all_chains))
    # Stale-chain TTL: a queue older than this is presumed abandoned and
    # dropped. Long enough to cover an overnight pause (user steps away with
    # a needs_input pending), short enough to avoid resurrecting weeks-old
    # work after a long downtime.
    stale_chain_ttl = timedelta(hours=48)
    now = datetime.now(timezone.utc)
    ready: list[tuple] = []
    twice: list[tuple] = []
    for session_id, steps in all_chains.items():
        meta = store.get_autopilot_chain_meta(session_id) or {}
        status = meta.get("status")
        updated_at = meta.get("updated_at")

        lookup = discord_bot._forums.session_to_thread(session_id)
        run = cut_off.chain_run(store, session_id, lookup[0] if lookup else None)

        # Defensive: any chain without meta got dropped at load. If we still
        # see one here, something added a queue without going through
        # set_autopilot_chain — log and skip rather than guess intent.
        if not status:
            log.warning(
                "Skipping unmetered chain (post-load) for session %s — clearing",
                session_id,
            )
            store.clear_chain_state(session_id)
            cut_off.stop(store, run, "its chain has no state")
            continue

        # Paused chains are waiting on the user (needs_input, phantom, phase
        # gate). They MUST NOT resume on reboot — that's the bug this whole
        # field exists to prevent.
        if status == "paused":
            log.info(
                "Skipping paused autopilot chain for session %s (steps: %s)",
                session_id, steps,
            )
            continue

        # Stale running chains: crash happened too long ago to safely resume.
        if updated_at:
            ts = parse_iso_utc(updated_at)
            if ts is None:
                log.warning(
                    "Unparseable chain meta updated_at for session %s: %r — clearing",
                    session_id, updated_at,
                )
                store.clear_chain_state(session_id)
                cut_off.stop(store, run, "its chain has no readable time")
                continue
            if now - ts > stale_chain_ttl:
                log.warning(
                    "Dropping stale running chain for session %s (age %s, steps: %s)",
                    session_id, now - ts, steps,
                )
                store.clear_chain_state(session_id)
                cut_off.stop(store, run, "its chain is too old")
                continue

        if not lookup:
            log.warning(
                "No thread found for interrupted chain session %s — clearing",
                session_id,
            )
            store.clear_chain_state(session_id)
            cut_off.stop(store, run, "its thread is not known")
            continue

        thread_id, info = lookup

        # The bot stopped between a limit and the pause it asks for. The planned
        # retry is stored on the run, and the retry loop takes it up from there.
        if limit_wait.stopped_meanwhile(store, session_id, thread_id):
            continue

        # Skip sessions whose thread has a callback in the drain queue
        if thread_id in drain_callback_channel_ids:
            log.info(
                "Skipping chain resume for session %s — thread %s covered by drain queue callback",
                session_id, thread_id,
            )
            cut_off.stop(store, run, "a button press waits in its thread")
            continue

        if cut_off.cut_twice(run):
            twice.append((session_id, steps, thread_id, info, run))
            continue

        source = chain_again.step_source(store, session_id)
        if not source:
            log.warning(
                "No completed instance for interrupted chain session %s — clearing",
                session_id,
            )
            store.clear_chain_state(session_id)
            cut_off.stop(store, run, "its chain has no completed step")
            continue

        if run is None:
            # It was going on after a usage limit, and the bot stopped before a
            # new run was there to carry the stopped one on.
            run = store.get_instance(meta.get("stopped_run") or "")
        ready.append((session_id, steps, thread_id, info, source, run))

    async def _stop_one(session_id, steps, thread_id, info, run) -> None:
        """Say that this chain stops here, and leave what a tap can go on with."""
        label, _ = store.get_chain_kwargs(session_id)
        text = f"{label} stopped at {steps[0]}. {cut_off.STOPPED_TEXT}"
        paused = ""
        if steps[0] == "build" and store.get_chain_phases(session_id):
            # Continue runs this phase again. Cleared, the phases after it
            # would be lost with it.
            paused = "failed"
        elif run.origin == InstanceOrigin.RELEASE:
            found = await asyncio.to_thread(read_cut_off_release, run)
            merge_follows = "merge" in steps
            if found.state != "clean":
                text += "\n" + cut_off_release_text(
                    found, in_chain=True, merge_follows=merge_follows)
                # Said here, so the scan for a release without its tag
                # (worktrees.scan_orphan_release_commits) does not say it again.
                run.error = text
                store.update_instance(run)
            if found.state in ("dirty", "unknown"):
                paused = "release_cut_off"
            elif found.state != "clean" and merge_follows:
                paused = "release_untagged"
        if paused:
            store.set_autopilot_chain_status(session_id, "paused", reason=paused)
        else:
            store.clear_chain_state(session_id)
        store.save()
        log.warning("Chain for session %s was cut off at %s twice in a row; "
                    "not resuming it", session_id, steps[0])
        ctx = discord_bot._ctx(thread_id, session_id=session_id, thread_info=info)
        ctx.user_id = run.user_id
        try:
            await ctx.messenger.send_text(
                thread_id, text,
                [[ButtonSpec("Continue Autopilot", f"continue_autopilot:{run.id}")]]
                if paused else None, silent=True)
        except reach.DiscordAway:
            log.warning("Could not tell thread %s that its chain stopped", thread_id)
        await _notify_user(
            ctx, f"{label} stopped at {steps[0]} after a restart. Read the message above.")

    # Each chain runs in its own task. Awaited one after another, a single
    # chain that builds for twenty minutes held every other thread's chain
    # behind it. Admission (the run slots and the memory hold in the runner)
    # still decides how many spawn at once.
    async def _resume_one(session_id, steps, thread_id, info, source, run) -> None:
        log.info(
            "Resuming autopilot chain for session %s in thread %s (steps: %s)",
            session_id, thread_id, steps,
        )

        ctx = chain_again.step_ctx(discord_bot, thread_id, info, session_id, source)

        # Notify user that chain is resuming
        try:
            await ctx.messenger.send_text(
                thread_id, "Resuming interrupted chain...", silent=True,
            )
        except Exception:
            log.debug("Could not send chain resume notice to %s", thread_id)

        # Acquire channel lock to prevent racing with user messages
        lock = _get_channel_lock(thread_id)
        async with lock:
            # A /chain sent while this waited for the lock supersedes the
            # interrupted chain and clears its queue (directives/chain.py).
            # Re-running the steps read above would resurrect it. The new one can
            # have the same steps, and stand paused by now.
            meta = store.get_autopilot_chain_meta(session_id) or {}
            if (store.get_autopilot_chain(session_id) != steps
                    or meta.get("status") == "paused"):
                log.info(
                    "Chain for session %s changed while waiting for the "
                    "lock; not resuming it", session_id,
                )
                cut_off.stop(store, run, "its chain changed before its turn came")
                return
            await chain_again.run_step_again(
                discord_bot, ctx, session_id, source, run, dashboard=False)

    chains = asyncio.gather(
        *(_stop_one(*entry) for entry in twice),
        *(_resume_one(*entry) for entry in ready), return_exceptions=True,
    )
    started()
    outcomes = await chains
    for entry, outcome in zip(twice + ready, outcomes):
        if isinstance(outcome, BaseException):
            log.error(
                "Chain resume for session %s raised: %r", entry[0], outcome,
            )


def recover_peer_questions(store) -> None:
    """Close out a machine-link answer a dead process left, and its temporary export.

    Questions a dead process was still sending carry on when the reader starts.
    """
    if not config.PEER_ENABLED:
        return
    try:
        from bot import peer_export
        from bot.engine import peer_questions

        recovered = peer_questions.recover_after_restart(store)
        swept = peer_export.sweep_exports()
        if recovered or swept:
            log.info("Peer link: %d answer(s) marked failed, %d export(s) removed", recovered, swept)
    except Exception:
        log.exception("Peer link recovery failed")


def recover_sandboxed_worktrees() -> None:
    """Put back any worktree a dead process left on its private git directory.

    Runs before anything can start a session: it deletes run directories and
    moves worktrees, which a run started during startup would still be using.
    """
    try:
        problems = sandbox.recover_after_restart()
    except Exception:
        log.exception("Sandbox recovery failed")
        return
    for problem in problems:
        log.error("Sandbox recovery: %s", problem)


def log_orphan_git(store: StateStore, runner) -> None:
    """Warn about branches and worktrees no known instance accounts for."""
    known = store.list_instances(all_=True)
    active_branches = {inst.branch for inst in known if inst.branch}
    active_worktrees = {inst.worktree_path for inst in known if inst.worktree_path}
    for repo_name, repo_path in store.list_repos().items():
        if not Path(repo_path).is_dir():
            continue
        orphan_branches = runner.scan_orphan_branches(repo_path, active_branches)
        if orphan_branches:
            log.warning(
                "Repo '%s' has %d orphaned branches: %s",
                repo_name, len(orphan_branches),
                ", ".join(orphan_branches[:5]) + ("..." if len(orphan_branches) > 5 else ""),
            )
        orphan_wts = runner.scan_orphan_worktrees(repo_path, active_worktrees)
        if orphan_wts:
            log.warning(
                "Repo '%s' has %d orphaned worktrees: %s",
                repo_name, len(orphan_wts),
                ", ".join(orphan_wts[:5]) + ("..." if len(orphan_wts) > 5 else ""),
            )


async def announce_reboot(notifier: NotificationService, discord_bot) -> None:
    """Resume the threads the reboot note names, and say the bot is back.

    No-op on a boot that was not preceded by a reboot note. The resumes wait by
    themselves (``dispatch_resume``), what is only told waits for Discord.
    """
    reboot_data = await read_reboot_note(notifier)
    if not reboot_data:
        return

    # "Back online" always goes to The Ark (persistent, no TTL)
    reason = reboot_data.get("message", "")
    back_msg = f"✅ {config.PC_NAME} back online."
    if way_back.running_old():
        reboot_data = _news_instead(reboot_data)
        back_msg = (f"↩️ {config.PC_NAME} back online on the last good version: "
                    f"`{way_back.bad().get('identity', '')[:12]}` does not start.")
    if reason:
        back_msg += f" ({reason})"

    # Every thread that asked goes on with its own prompt.
    waiting = reboot_requests.resumes(reboot_data) if discord_bot else []
    for ask in waiting:
        asyncio.create_task(discord_bot.dispatch_resume(
            ask["channel_id"], ask["resume_prompt"], announce=None,
        ))
        log.info("Post-reboot resume waits for discord channel %s", ask["channel_id"])

    await reach.wait_there()
    # Wait for notifier to have at least one messenger registered
    for _ in range(60):
        if notifier._messengers:
            break
        await asyncio.sleep(1)
    await notifier.broadcast(back_msg)
    if waiting:
        # dispatch_resume takes each out of the note once Discord is ready.
        # Removing it here lost the prompts whenever this process never got that far.
        return

    try:
        config.REBOOT_MSG_FILE.unlink(missing_ok=True)
    except Exception:
        pass


_NEWS = "The restart you asked for did not bring your version live."


def _news_instead(note: dict) -> dict:
    """The resume prompts were written for the new version, which is not what runs.

    Each session gets that news with its own prompt quoted. On disk first:
    ``drop_from_note`` finds a prompt by its text.
    """
    bad = way_back.bad()
    asked = reboot_requests.asks(note)
    for ask in asked:
        prompt = ask["resume_prompt"]
        if not prompt or prompt.startswith(_NEWS):
            continue
        why = redact_secrets("\n".join(bad.get("lines") or [])) or "none found"
        ask["resume_prompt"] = (
            f"{_NEWS} Version {bad.get('identity', '')[:12]} in the main checkout does not start, "
            f"so the bot runs the last good one ({bad.get('good', '')[:12]}) from a copy. Nothing "
            f"in the checkout was changed. The last lines of the version that failed:\n\n{why}\n\n"
            "Find the cause and repair it in a new commit; the next planned restart then tries "
            "that version. Do not treat your change as live. For after the restart you had left "
            f"this for yourself, which does not apply yet:\n\n{quoted(prompt)}")
    news = reboot_requests.note_of(asked)
    news["message"] = note.get("message", "")
    try:
        fsutil.atomic_write_json(config.REBOOT_MSG_FILE, news)
    except OSError:
        log.exception("Could not write the news into the reboot note")
    return news


async def post_oom_notice(discord_bot, orphans: list, oom_reason: str | None) -> None:
    """One Ark notice for the whole outage, not one per dead session: an OOM kill
    takes every running session at once, so per-thread notices would say the
    same thing ten times over.

    The reason is taken from the marker as well as from this boot's own
    journal read, and that fallback is the marker's entire reason to exist.
    The orphans are marked failed by the *first* boot after the kill, so if
    that boot dies anywhere between marking them and getting here, the next
    one finds nothing orphaned, never asks the journal, and the outage is
    never reported at all. Cleared only once the notice has actually landed,
    for the same reason — clearing it first would turn one failed send into
    silence.
    """
    notice_reason = oom_reason or claude_memory.read_oom_marker(config.DATA_DIR)
    if discord_bot and notice_reason:
        notices.keep(
            discord_bot._store, "out_of_memory", "bot",
            f"{notice_reason[:1].upper()}{notice_reason[1:]}. Work in progress is still on the disk.",
            happening=notice_reason)
        await reach.wait_there()
        lobby_id = str(getattr(discord_bot, "_lobby_channel_id", "") or "")
        if lobby_id:
            # Zero is the normal count on the second-boot path above: the
            # sessions were already marked failed by the boot that died.
            took = (
                f", taking {len(orphans)} running session(s) with it"
                if orphans else ""
            )
            try:
                await discord_bot.messenger.send_text(
                    lobby_id,
                    f"⚠️ **The bot was killed for memory and has restarted.** "
                    # Not .capitalize() — that lowercases everything after the
                    # first letter, so the day this reason carries a figure the
                    # notice would read "13.9g".
                    f"{notice_reason[:1].upper()}{notice_reason[1:]}{took}.\n"
                    f"Any work in progress is still on disk — the branches and "
                    f"worktrees are untouched. Check `/status` and resume "
                    f"anything that matters.\n"
                    f"If this repeats, the machine is genuinely short on RAM: "
                    f"see the memory settings in `scripts/claude-bot.service` "
                    f"and `SESSION_MEM_KILL_MB`.",
                )
                claude_memory.clear_oom_marker(config.DATA_DIR)
            except Exception:
                log.exception("Could not post OOM notice to the Ark")


# The start and the 60 second loop both post it, and a send can take a while.
_state_notice_lock = asyncio.Lock()
# The loop that saves the state is one of the two, and must not hang with a send.
_NOTICE_SEND_SECS = 30
# Names in one notice. The log has all of them.
_LEFT_OUT_NAMED = 10


def state_notice_text(notice: dict) -> str:
    """What the start had to do to get a state, in one line for The Ark."""
    kept = ", ".join(f"`{name}`" for name in notice.get("kept") or [])
    left_out = notice.get("left_out") or []
    copy_at = notice.get("copy_at")
    if copy_at is None:
        text = "⚠️ Part of the saved state could not be read at the start."
    else:
        lost = "was missing" if notice.get("what") == "missing" else "could not be used"
        minutes = max(0, round((notice["at"] - copy_at) / 60))
        older = (f"{minutes} min" if minutes < 120 else
                 f"{minutes // 60} hours" if minutes < 2880 else f"{minutes // 1440} days")
        text = (f"⚠️ The saved state {lost} at the start, so I went back to the copy from "
                f"<t:{int(copy_at)}:f> ({older} before this start). "
                f"What happened in between is gone.")
    if left_out:
        names = ", ".join(f"{bad['kind']} {bad['id']}" for bad in left_out[:_LEFT_OUT_NAMED])
        if len(left_out) > _LEFT_OUT_NAMED:
            names += f" and {len(left_out) - _LEFT_OUT_NAMED} more"
        text += f" Left out because they do not read: {names}."
    if kept:
        text += f" The damaged file is kept as {kept}."
    return text


def _state_notice_plain(notice: dict) -> str:
    """The same for the app, without Discord's own way of writing a time."""
    left_out = len(notice.get("left_out") or [])
    if notice.get("copy_at") is None:
        text = "Part of the saved state could not be read at the start."
    else:
        minutes = max(0, round((notice["at"] - notice["copy_at"]) / 60))
        text = f"The saved state could not be used, so it went back to a copy from {_span(minutes)} earlier."
    return text + (f" {left_out} thing(s) could not be read and were left out." if left_out else "")


def _span(minutes: int) -> str:
    if minutes < 120:
        return "1 minute" if minutes == 1 else f"{minutes} minutes"
    return f"{minutes // 60} hours" if minutes < 2880 else f"{minutes // 1440} days"


def still_alive() -> None:
    """Every minute, so the next start knows how long the bot was away."""
    try:
        config.ALIVE_FILE.touch()
    except OSError:
        log.debug("Could not note that the bot runs", exc_info=True)


def tell_was_away(store: StateStore, *, ran: int, lost: int, known: bool) -> None:
    """After a stop nobody asked the bot for: how long, and what became of the work.

    Not when the owner is told another way (*known*, or an older version runs).
    Discord hears nothing here: its own cards say it per session. Never raises.
    """
    try:
        last = config.ALIVE_FILE.stat().st_mtime if config.ALIVE_FILE.exists() else None
        still_alive()
        if last is None or known or config.REBOOT_MSG_FILE.exists() or way_back.running_old():
            return
        minutes = round((time.time() - last) / 60)
        away = _span(minutes) if minutes > 0 else "less than a minute"
        if not ran:
            work = "Nothing was running."
        elif not lost:
            work = "What was running goes on."
        else:
            work = f"{ran} session(s) were at work, and {lost} of them did not go on."
        notices.keep(store, "was_away", "bot", f"It was away for {away}. {work}")
        log.info("The bot was away for %s, %d run(s) cut off, %d of them lost", away, ran, lost)
    except Exception:
        log.exception("Could not say how long the bot was away")


_way_back_lock = asyncio.Lock()


def way_back_text(bad: dict, packages: list[str], *, over: bool = False) -> str:
    """Which version did not start, why, what runs now and how to go on.

    *over*: nobody could be told while the old version ran, and by now another
    one took its place.
    """
    if bad.get("why") == "state":
        how = "It could not read the saved state, and the last good version can."
    else:
        how = f"It ended {bad.get('times', 0)} times before it had run well for ten minutes."
    text = (f"⚠️ **Version `{str(bad.get('identity', ''))[:12]}` does not start, so I went back "
            f"to `{str(bad.get('good', ''))[:12]}`.** {how}\n")
    lines = redact_secrets("\n".join(bad.get("lines") or [])).strip()
    if lines:
        text += code_block(lines[-900:])
    kept = f"`{Path(str(bad.get('aside', ''))).name}` in `data/way-back`"
    if bad.get("state") == "before":
        text += ("The last good version could not read the newest saved state, so it uses the one "
                 f"from before the restart. What came after that is missing. The newer one is kept in {kept}.")
    else:
        text += f"The saved state goes on as it was, with a copy in {kept}."
    if packages:
        more = f" and {len(packages) - 8} more" if len(packages) > 8 else ""
        text += f"\nInstalled packages are not put back, these differ: {', '.join(packages[:8])}{more}."
    if over:
        return text + "\nThat is over: the checkout has another version now, and that one runs."
    return text + ("\nNothing in the checkout was changed. Repair it there and restart as usual: "
                   "another version is tried again then.")


async def post_way_back_notice(discord_bot) -> None:
    """Tell The Ark and whoever asked for the restart that the old version runs.

    Kept on the disk until The Ark has it, like ``post_state_notice``.
    """
    if discord_bot is None or not way_back.active() or _way_back_lock.locked():
        return
    async with _way_back_lock:
        found = way_back.notice()
        if found and way_back.running_old():
            bad = str(found.get("identity", ""))
            notices.keep(
                discord_bot._store, "older_version", "bot",
                f"Version {bad[:12]} does not start, so {str(found.get('good', ''))[:12]} runs in its "
                "place. Another version is tried at the next restart.", happening=bad)
        lobby_id = str(getattr(discord_bot, "_lobby_channel_id", "") or "")
        if not found or not lobby_id:
            return
        text = way_back_text(found, await asyncio.to_thread(way_back.changed_packages),
                             over=not way_back.running_old())
        for place in dict.fromkeys([lobby_id, *way_back.who_asked()]):
            if place in found.get("told", []):
                continue
            sent = None
            try:
                async with asyncio.timeout(_NOTICE_SEND_SECS):
                    sent = await discord_bot.messenger.send_text(place, text)
            except Exception:
                log.exception("Could not say in %s that the old version runs", place)
            if went_out(sent):
                way_back.told(found, place)
            elif place == lobby_id:
                return      # no connection yet: all of it again in a minute
        way_back.all_told()


async def post_state_notice(store: StateStore, discord_bot) -> None:
    """Tell The Ark when the start had to go back to a copy of the state.

    The notice is in the state itself and goes only once a message is really there,
    so a start that cannot reach Discord leaves it to the 60 second loop or to the
    next start.
    """
    if discord_bot is None or not store.state_notice or _state_notice_lock.locked():
        return
    async with _state_notice_lock:
        notice = store.state_notice
        if notice:
            notices.keep(store, "state_copy", "bot", _state_notice_plain(notice),
                         happening=str(notice.get("at")))
        lobby_id = str(getattr(discord_bot, "_lobby_channel_id", "") or "")
        if not notice or not lobby_id:
            return
        try:
            async with asyncio.timeout(_NOTICE_SEND_SECS):
                sent = await discord_bot.messenger.send_text(lobby_id, state_notice_text(notice))
            if went_out(sent):
                store.clear_state_notice()
        except Exception:
            log.exception("Could not post the notice about the state to the Ark")
