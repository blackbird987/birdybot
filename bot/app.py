"""Bot orchestrator — starts Discord bot with shared state."""

from __future__ import annotations

import asyncio
import logging
import os
import signal
import sys
import time
from logging.handlers import RotatingFileHandler

from bot import (
    auto_update,
    autonomy,
    boot_recovery,
    config,
    reboot_requests,
    replay_queue,
    sd_watchdog,
    vault,
    way_back,
)
from bot.claude.auth_health import (
    REASON_NO_DIR,
    relogin_command,
    unusable_reason,
)
from bot.claude import memory as claude_memory
from bot.claude.runner import ClaudeRunner
from bot.claude import sandbox
from bot.claude.types import InstanceStatus
from bot.discord import by_itself, late_copies, reach, secret_door
from bot.engine import commands as engine_commands
from bot.engine import cut_off, notices, secret_scan, usage_brake
from bot.platform.base import NotificationService
from bot.platform.formatting import redact_secrets
from bot.platform.recording import send_line
from bot.platform.redact import RedactingFormatter
from bot.procutil import (
    clear_stop_request,
    detached_kwargs,
    harden_git_env,
    is_bot_process,
    is_process_alive,
    stop_was_requested,
)
from bot.restart_check import RestartCheck
from bot.scheduler import Scheduler
from bot.store import event_log, file_store, picture_store
from bot.store.state import StateStore, StateUnreadable

log = logging.getLogger(__name__)


def setup_logging() -> None:
    """Configure rotating file handler + console."""
    root = logging.getLogger()
    root.setLevel(getattr(logging, config.LOG_LEVEL, logging.INFO))

    fmt = RedactingFormatter(
        "%(asctime)s %(levelname)-7s %(name)s: %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
    )

    fh = RotatingFileHandler(
        str(config.LOG_FILE),
        maxBytes=10 * 1024 * 1024,
        backupCount=3,
        encoding="utf-8",
    )
    fh.setFormatter(fmt)
    root.addHandler(fh)

    # Console handler (skip if running headless via pythonw)
    if sys.stdout is not None:
        # Force UTF-8 on Windows console to avoid cp1252 encoding errors
        if hasattr(sys.stdout, "reconfigure"):
            sys.stdout.reconfigure(encoding="utf-8", errors="replace")
        ch = logging.StreamHandler(sys.stdout)
        ch.setFormatter(fmt)
        root.addHandler(ch)

    logging.getLogger("httpx").setLevel(logging.WARNING)
    logging.getLogger("httpcore").setLevel(logging.WARNING)
    logging.getLogger("discord").setLevel(logging.WARNING)


# Exit status when another copy of the bot already holds data/bot.pid.
# claude-bot.service lists it in RestartPreventExitStatus=, because a restart
# cannot fix it and can only repeat it: from 2026-12-07 to 2026-12-09 the
# service exited 0 here and Restart=always brought it back every ten seconds,
# about 17,900 times, against a copy a desktop launcher had started.
ALREADY_RUNNING_EXIT_CODE = 3

# Exit status when neither copy of the state can be read. Not in that list on
# purpose: a retry every ten seconds changes nothing on disk, and the bot is back
# by itself once somebody has put a readable file there.
STATE_UNREADABLE_EXIT_CODE = 4

# Exit status when the bot cannot get ready and never will. It was 0, or no exit at
# all: a bot that stayed up without Discord.
START_FAILED_EXIT_CODE = 5


def _acquire_pid_lock() -> bool:
    """Write PID file, refusing to start if another instance is alive.

    Liveness alone is not enough: after an unclean exit the PID file outlives
    the process, and the kernel eventually recycles that number onto something
    unrelated — at which point the bot would refuse to start forever with no
    second instance anywhere. So the PID must also still *look* like the bot.
    ``is_bot_process`` only says no on positive evidence, so an unreadable or
    ambiguous process is still treated as a live instance and we stand down.
    """
    pid_file = config.DATA_DIR / "bot.pid"
    if pid_file.exists():
        try:
            old_pid = int(pid_file.read_text().strip())
            if old_pid != os.getpid() and is_process_alive(old_pid):
                # No `root` here on purpose: a false "not ours" would start a
                # second instance, so only the argv evidence is used. botctl
                # can afford the stricter check because its failure mode is
                # refusing to signal.
                if is_bot_process(old_pid):
                    log.error(
                        "Another bot instance is running (PID %d). Exiting "
                        "with status %d, which claude-bot.service does not "
                        "restart on.", old_pid, ALREADY_RUNNING_EXIT_CODE,
                    )
                    return False
                log.info(
                    "PID file holds %d, but that process is not this bot "
                    "(recycled PID) — taking over", old_pid
                )
            else:
                log.info("Stale PID file (PID %d no longer running), taking over", old_pid)
        except (ValueError, OSError):
            pass  # Corrupt PID file, overwrite it

    pid_file.write_text(str(os.getpid()), encoding="utf-8")
    # A stop request belongs to the process it was aimed at. Anything still
    # here was left by a caller that died mid-stop, and letting it survive
    # would turn the next emergency kill into a permanent one.
    clear_stop_request(config.DATA_DIR)
    # The one line that marks where a boot begins. The health check has always
    # looked for it and it had never been written, so the check could not tell
    # this run's startup from the previous run's and judged a clean boot by
    # ten hours of unrelated runtime.
    log.info("Acquired PID lock (PID %d)", os.getpid())
    return True


def _start_event_log() -> None:
    """Begin logging thread events. The bot runs without the log if this fails."""
    if not config.EVENT_LOG_ENABLED:
        return
    try:
        event_log.start(config.EVENT_LOG_FILE)
        picture_store.start(config.PICTURES_DIR)
        file_store.start(config.FILES_DIR)
    except Exception:
        log.exception("Event log could not start, running without it")


def _release_pid_lock() -> None:
    """Remove PID file on clean shutdown."""
    pid_file = config.DATA_DIR / "bot.pid"
    try:
        if pid_file.exists() and pid_file.read_text().strip() == str(os.getpid()):
            pid_file.unlink()
    except OSError:
        pass


def _write_reboot_msg_and_relaunch(reboot_data: dict) -> None:
    """Leave the next process its reboot note, then spawn the relauncher.

    The one place both restart paths (the coalesced `/reboot` executor and the
    Windows Ctrl+Break handler) write ``REBOOT_MSG_FILE`` and start
    ``scripts/relaunch.py``. The relauncher stands down under the systemd unit,
    whose ``Restart=always`` brings the bot back instead. A failure to write
    the note is logged and does not stop the relaunch; a failure to spawn the
    relauncher raises, so the caller decides whether that aborts the reboot.
    """
    import json
    import subprocess

    try:
        config.REBOOT_MSG_FILE.write_text(json.dumps(reboot_data), encoding="utf-8")
    except Exception:
        log.warning("Failed to write reboot message file", exc_info=True)
    launcher = config.CHECKOUT_ROOT / "scripts" / "relaunch.py"
    subprocess.Popen(
        [sys.executable, str(launcher), str(config.CHECKOUT_ROOT)],
        **detached_kwargs(),
    )


async def _execute_pending_reboots(
    runner, stop_event: asyncio.Event, check: RestartCheck | None = None,
) -> None:
    """Called by runner when idle + reboots pending. Runs at most once."""
    # First of all, because it takes a while. Who asked is read after it, and from
    # there to the stop there is no await: a request that joins is never lost.
    if check is not None and not await check():
        runner._reboot_executing = False
        return
    reboots = runner.pending_reboots()
    if not reboots:
        runner._reboot_executing = False
        return
    if check is not None and runner.is_busy and not runner.is_stopping:
        log.info("Something started during the start check, the reboot waits for it")
        runner._reboot_executing = False
        runner._start_drain_timer(soft=runner._drain_timer_soft)
        return

    try:
        # Reboot notification removed: control room embed already shows
        # drain/reboot state, and ephemeral ack is sent by the button handler.
        # Sending messages here created orphaned clutter in control rooms
        # since _deploy_status_msgs is lost on restart.

        log.info("Executing coalesced reboot (%d requests merged)", len(reboots))
        note = reboot_requests.note_of([*reboot_requests.undelivered(), *reboots])
        if check is not None and check.doubt:
            note["message"] = (note["message"] + "; " if note["message"] else "") + (
                "the start check could not run: " + check.doubt.splitlines()[-1][:200])
        way_back.remember_who_asked(
            [a["channel_id"] for a in reboot_requests.resumes(note)])
        _write_reboot_msg_and_relaunch(note)
        runner.clear_reboots()
        # No await since the line above: a message arriving from here on is
        # queued for the next process, not started and then killed.
        runner.hold_new_work(planned=True)
        stop_event.set()
    except Exception:
        if way_back.active() and runner.is_stopping:
            # Runs were ended for this. They go on after a start, and the unit
            # starts the bot again whatever became of the note.
            log.exception("The reboot note failed, restarting without it")
            runner.clear_reboots()
            runner.hold_new_work(planned=True)
            stop_event.set()
            return
        log.exception("Reboot executor failed, resetting for retry")
        # Ends the drain, so what was queued meanwhile replays in this process.
        runner.clear_reboots()
        runner._reboot_executing = False


async def _tell_schedule_result(store, notifier, instance, changed: bool) -> None:
    """A schedule failed, or found something new: a notice, and The Ark."""
    subject = instance.schedule_id or instance.id
    about = {"name": instance.repo_name, "repo": instance.repo_name, "happening": instance.id}
    if instance.status == InstanceStatus.FAILED:
        error = redact_secrets(instance.error or 'Unknown error')
        await notices.tell(
            store, "schedule_failed", subject, f"{notices.plain(instance.prompt, 60)}: {error}", **about,
            send=lambda: notifier.broadcast(
                f"**Scheduled task failed**\n{instance.display_id()}: {error}",
                ttl=15,
            ))
        return
    # One that was stopped says nothing about whether it works again.
    if instance.status == InstanceStatus.COMPLETED:
        notices.clear(store, "schedule_failed", subject)
    if changed:
        summary = redact_secrets(instance.summary or 'No summary')
        await notices.tell(
            store, "schedule_news", subject, summary, **about,
            send=lambda: notifier.broadcast(
                f"{instance.display_id()} (scheduled)\n{summary}",
                silent=True, ttl=15,
            ))


async def run() -> int | None:
    """Main async entry point."""
    setup_logging()
    log.info("Starting Claude Bot...")

    # Before anything can shell out to git. See harden_git_env() -- without
    # this a missing credential is a 30s timeout with no cause in the log.
    harden_git_env()

    # How many accounts exist but can't authenticate right now.  A count, not a
    # table: surfacing these in The Ark is reconcile_account_health()'s job
    # below, which reads disk after the runner is up and so also catches
    # accounts that went out (or came back) while the bot was down.
    degraded = 0

    if config.CLAUDE_ACCOUNTS:
        configured_count = len(config.CLAUDE_ACCOUNTS)
        log.info(
            "Claude accounts configured: %d (%s)",
            configured_count,
            ", ".join(config.CLAUDE_ACCOUNTS),
        )
        # Structurally-invalid entries (missing dir) are pruned for good --
        # nothing can rehabilitate them without an .env edit + restart anyway.
        # Logged-out entries are NOT pruned: the runner skips them per-run and
        # rejoins them the moment credentials reappear, so a `/login` heals
        # rotation without a reboot.
        valid: list[str] = []
        for acct in config.CLAUDE_ACCOUNTS:
            reason = unusable_reason(acct)
            if reason == REASON_NO_DIR:
                log.error(
                    "CLAUDE_ACCOUNTS entry dropped: %s (%s). "
                    "See docs/design/multi-account.md.",
                    acct,
                    reason,
                )
                continue
            valid.append(acct)
            if reason:
                degraded += 1
                # WARNING, not ERROR: a sidelined account is a *handled*
                # condition -- rotation carries on without it and it rejoins on
                # its own after a login. Logging it at ERROR meant a signed-out
                # backup account made every startup read as a failed startup,
                # which is also how the aggregate line below already treats it.
                log.warning(
                    "CLAUDE_ACCOUNTS entry sidelined: %s (%s). It stays in "
                    "rotation config and rejoins automatically after login -- "
                    "run: %s",
                    acct,
                    reason,
                    relogin_command(acct),
                )
        # Through the setter, not a bare assignment: dropping an entry can move
        # the primary account, and the projects root and CLAUDE_CONFIG_DIR pin
        # are both derived from it.
        config.set_accounts(valid)
        usable = len(valid) - degraded
        if usable != configured_count:
            log.warning(
                "Multi-account failover degraded: %d of %d accounts usable",
                usable,
                configured_count,
            )

    if not config.CLAUDE_ACCOUNTS:
        log.warning(
            "CLAUDE_ACCOUNTS unset or all invalid -- running single-account "
            "from default ~/.claude. Failover is DISABLED. "
            "See docs/design/multi-account.md."
        )

    if not _acquire_pid_lock():
        return ALREADY_RUNNING_EXIT_CODE

    start_time = time.time()
    stop_event = asyncio.Event()

    # systemd's watchdog, armed as early as possible: its timer runs from
    # service start, so a slow but healthy startup still has to ping inside
    # WatchdogSec, and a hang anywhere in startup is caught too. Inert unless
    # the unit sets WatchdogSec=. The health check binds
    # `discord_bot` late, which is why it is declared here and not where
    # Discord starts. See docs/design/sd-watchdog.md.
    discord_bot = None
    is_reachable = sd_watchdog.DownGate(
        lambda: _discord_is_down(discord_bot), config.SD_WATCHDOG_DOWN_GRACE_SECS)
    # Only under the launcher: without one a restart is all a deadline could do.
    # A bot that works without Discord is no start that can time out any more, and
    # a slow moment when Discord is back must not end what runs.
    is_in_time = sd_watchdog.StartDeadline(
        lambda: not way_back.active() or (
            discord_bot is not None and (
                discord_bot._ready_event.is_set() or _works_without_discord(discord_bot))),
        lambda: bool(way_back.attempt().get("outside")) or (
            discord_bot is not None and discord_bot._runner.is_busy),
        config.START_DEADLINE_SECS)
    sd_watchdog_task = asyncio.create_task(sd_watchdog.watchdog_loop(
        lambda: is_reachable() and is_in_time()))

    # Initialize shared store
    try:
        store = StateStore(
            state_file=config.STATE_FILE,
            results_dir=config.RESULTS_DIR,
            retention_days=config.INSTANCE_RETENTION_DAYS,
            max_retained=config.INSTANCE_MAX_RETAINED,
        )
    except StateUnreadable as exc:
        log.critical(
            "Not starting: the saved state in %s cannot be read, and no copy of it can. %s. "
            "Nothing was changed. Put a readable copy back as %s, or move both files away "
            "to start with nothing.",
            config.STATE_FILE.parent, exc, config.STATE_FILE.name,
        )
        sd_watchdog_task.cancel()
        _release_pid_lock()
        return STATE_UNREADABLE_EXIT_CODE

    _start_event_log()

    boot_recovery.audit_repo_portability(store)

    orphans = store.mark_orphans()
    boot_recovery.recover_sandboxed_worktrees()
    boot_recovery.recover_peer_questions(store)
    # Stays None on a clean restart and on every non-Linux host — read much
    # later, when the orphan messages go out, so it must always be bound.
    oom_reason: str | None = None
    if orphans:
        log.warning("Marked %d orphaned instances as failed", len(orphans))
        # Ask *why* we restarted, but only when sessions actually died with us —
        # on a clean restart there is nobody to tell, and the journal read isn't
        # free. Every interruption used to collapse to "interrupted by bot
        # restart", which is how the machine running out of memory twice in one
        # night (2026-08-17, 01:09 and 02:34) presented as a bot bug and took a
        # full forensic session to pin down. One question at startup replaces
        # that whole investigation.
        oom_reason = claude_memory.previous_run_was_oom_killed()
        if oom_reason:
            log.error(
                "Previous run ended in an OOM kill — %s. %d session(s) died "
                "with it.", oom_reason, len(orphans),
            )
            claude_memory.write_oom_marker(config.DATA_DIR, oom_reason)

    archive_count = store.archive_old()
    if archive_count:
        log.info("Archived %d old instances", archive_count)

    # Sweep stale title-gen jsonls so /session pickers don't list "[Temp]…"
    # entries from prior runs that crashed before per-call cleanup ran.
    try:
        from bot.discord.titles import cleanup_stale_temp_jsonls
        removed = cleanup_stale_temp_jsonls()
        if removed:
            log.info("Cleaned %d stale title-gen jsonl(s)", removed)
    except Exception:
        log.warning("Stale title-gen cleanup failed at startup", exc_info=True)

    # Restore provider from state (overrides env var if explicitly switched at runtime)
    if store.active_provider and store.active_provider != config.PROVIDER:
        try:
            config.set_provider(store.active_provider)
            log.info("Restored provider from state: %s", store.active_provider)
        except RuntimeError as exc:
            log.warning("Could not restore provider '%s': %s", store.active_provider, exc)

    # Initialize shared runner
    runner = ClaudeRunner(store=store)
    # Usage pacing reads the plan's real figures, which live in bot.engine.
    from bot.engine import plan_usage
    runner.set_usage_reader(plan_usage.reading_for_pacing)

    # Bring the account alert table in line with what's actually on disk right
    # now: announce accounts that went out while we were down, and retire
    # sidelines on accounts that were signed back in.  Needs the runner (it
    # owns those rules), so it can't move up next to the store.
    try:
        runner.reconcile_account_health()
    except Exception:
        log.warning("Account health reconcile failed at startup", exc_info=True)

    try:
        cli_version = await runner.check_cli()
        log.info("Claude CLI version: %s", cli_version)
    except RuntimeError as e:
        log.error("Claude CLI self-test failed: %s", e)
        cli_version = f"FAILED: {e}"

    # Initialize engine module state
    engine_commands.init(start_time, cli_version, shutdown_fn=lambda: stop_event.set())

    # Capture deploy state baselines for all repos, then register the deploy
    # config each repo implies.
    from bot.engine.deploy import auto_register_deploy_configs, capture_boot_baselines
    capture_boot_baselines(store, str(config.CHECKOUT_ROOT))
    auto_register_deploy_configs(store)

    # Emergency signal handler for Windows Ctrl+Break (SIGBREAK): save state
    # and relaunch, so a bot broken into from a console comes back online.
    #
    # It is deliberately NOT registered for SIGTERM. The graceful handler
    # further down has always owned SIGTERM (it is registered later and
    # replaced this one from the day this was added), and on Linux the
    # restart after a SIGTERM is the systemd unit's job (`Restart=always`).
    def _emergency_reboot_handler(signum, frame):
        # A caller that means "stop" leaves a sentinel; consult it before
        # anything else, since this runs as a signal handler.
        if stop_was_requested(config.DATA_DIR):
            log.warning("Caught signal %s, deliberate stop, not relaunching", signum)
            store.save(wait=True)
            _release_pid_lock()
            os._exit(0)

        log.warning("Caught signal %s, emergency reboot", signum)
        # No channel and no resume prompt: the note only makes the next
        # process announce that it is back. (This used to record a running
        # instance's first *message* id as the channel to resume, which
        # nothing could resume into.)
        try:
            _write_reboot_msg_and_relaunch({"message": "recovered from an interrupt signal"})
        except Exception:
            log.exception("Emergency relaunch could not be spawned")
        store.save(wait=True)
        _release_pid_lock()
        os._exit(1)

    if hasattr(signal, "SIGBREAK"):
        signal.signal(signal.SIGBREAK, _emergency_reboot_handler)

    # Notification service
    notifier = NotificationService()

    # Reboot coalescing: register idle callback that executes pending reboots
    # after all tasks finish. Multiple autopilots requesting reboots produce
    # a single reboot instead of racing.
    # Before one of them the version that takes over is looked at.
    restart_check = RestartCheck(store, runner, lambda: discord_bot)
    runner.set_restart_check(restart_check)
    runner.set_on_idle_reboot(
        lambda: _execute_pending_reboots(runner, stop_event, restart_check))

    # Schedule result callback
    async def on_schedule_result(instance, result, changed):
        secret_scan.schedule(instance.session_id, None, notifier, store)
        await _tell_schedule_result(store, notifier, instance, changed)

    # Self-wake callback: resumes a thread's session for a thread-bound wake.
    # `discord_bot` is assigned later in this function; the closure binds it
    # late (only ever called at runtime on the 30s tick, well after startup).
    waking: set[str] = set()

    async def on_self_wake(channel_id: str, prompt: str, *, owner_started: bool = False) -> str:
        return await _self_wake(
            discord_bot, runner, waking, channel_id, prompt, owner_started=owner_started)

    def _watch_messenger():
        # Late-bound like on_self_wake above: discord_bot is assigned further
        # down this function, and this is only ever called on the 30s tick.
        if discord_bot is None or not discord_bot._ready_event.is_set():
            return None
        return discord_bot.messenger

    def _timer_released(channel_id: str) -> None:
        # A spawn wave that waits for this thread counts its clocks from here.
        if discord_bot is not None:
            discord_bot._stamp_brake_time(channel_id, "brake_released_at")

    scheduler = Scheduler(
        store, runner, on_result=on_schedule_result, on_wake=on_self_wake,
        messenger_getter=_watch_messenger, on_released=_timer_released,
    )
    scheduler.recalculate_next_runs()

    # Declared nudges are reconciled after recalculate_next_runs (which skips
    # labelled rows) so the config, not the generic missed-run recovery, owns
    # their clock. Reconciling every boot is what makes editing config/nudges.json
    # the only step needed to change what the bot sends unprompted.
    from bot.engine import nudges as _nudges
    try:
        _nudge_summary = _nudges.reconcile(store, config.NUDGES_FILE)
        if any(_nudge_summary.get(k) for k in
               ("created", "updated", "removed", "error")):
            log.info("Nudges reconciled: %s", _nudge_summary)
    except Exception:
        # Never let a nudge config fault stop the bot from booting; reconcile()
        # already swallows config errors, so reaching here means a real bug.
        log.exception("Nudge reconciliation failed")

    app_inbox = None   # what the own app sends, once there is one

    # Background tasks
    async def auto_save_loop():
        tick = 0
        while True:
            await asyncio.sleep(60)
            tick += 1
            try:
                # Prune accumulated terminal instances every ~30 min so
                # state.json stays small and saves stay cheap.
                if tick % 30 == 0:
                    pruned = store.archive_old()
                    if pruned:
                        log.info("Auto-pruned %d old instances", pruned)
                # Refresh the .bak backup here (not on every hot-path save).
                store.save_if_dirty(backup=True)
            except Exception:
                log.exception("Auto-save failed")
            # Each on its own: a disk that is full or a notice that fails must not
            # hold up what the owner closed or renamed in the app.
            if app_inbox is not None:
                try:
                    app_inbox.tick()
                except Exception:
                    log.exception("The app's work of this minute failed")
            boot_recovery.still_alive()
            notices.look_again(store)
            try:
                # Until it lands: at the start The Ark may not be there yet.
                await boot_recovery.post_state_notice(store, discord_bot)
                await boot_recovery.post_way_back_notice(discord_bot)
            except Exception:
                log.exception("Could not post what the start left to say")

    # Signal handling
    loop = asyncio.get_running_loop()

    def signal_handler(sig, frame):
        log.info("Received signal %s, shutting down...", sig)
        # Wakes the loop too: a bare set() is only seen at the next thing that happens,
        # and without Discord that can take seconds.
        loop.call_soon_threadsafe(stop_event.set)

    signal.signal(signal.SIGINT, signal_handler)
    signal.signal(signal.SIGTERM, signal_handler)

    # What the reboot left waiting goes into the queue the bot releases from.
    # Before Discord starts, because from then on an entry can be released and a
    # new waiting prompt can overwrite the old ones. In this order, because the
    # buttons among the imported entries count too.
    restart = replay_queue.import_restart_entries()
    # What was running gets its entry behind those, for the same reasons.
    cut = {i.id for i in store.list_instances(all_=True) if i.cut_off == "waiting"}
    ended = cut_off.plan(store)
    notices.look_again(store, started=True)
    ran = cut | {i.id for i in orphans}
    boot_recovery.tell_was_away(
        store, ran=len(ran), lost=len(ran - (cut - {i.id for i in ended})), known=bool(oom_reason))
    drain_callback_channel_ids = replay_queue.waiting_button_channels()

    # What had to be on disk before Discord starts is. From here on a save must not
    # hold up the loop (docs/design/state-saves.md).
    store.start_writer()

    # Start platform tasks
    platform_tasks = []

    # --- Discord ---
    # Only the client. It connects further down, in the background, and everything
    # until then works without it (docs/design/discord-away.md).
    if config.DISCORD_ENABLED:
        try:
            discord_bot = _make_discord(store, runner)
            reach.install(discord_bot)
            discord_bot._late_copies = late_copies.LateCopies(discord_bot)
            discord_bot._late_copies.start()
            discord_bot._scheduler = scheduler
            # Before anything can be held in this process, or it would take that
            # marker for one the last process left.
            discord_bot._leftover_holds = await asyncio.to_thread(vault.take_hold_markers)
            secret_door.keep_unasked_holds(store, discord_bot._leftover_holds)
            discord_bot.start_local()
            platform_tasks.append(("discord", discord_bot))
        except Exception:
            log.exception("Failed to start Discord platform")

    if not platform_tasks:
        log.error("No platforms started successfully!")
        return START_FAILED_EXIT_CODE

    # Cooldown retry loop — auto-retries instances that hit usage limits
    _cooldown_retrying: set[str] = set()
    # Monotonic time of the last release, boxed so the nested loop can rebind it.
    _cooldown_last_release: list[float] = [float("-inf")]
    _cooldown_pull_logged: set[str] = set()

    async def cooldown_loop():
        from datetime import datetime as dt, timezone as tz_mod
        from bot.engine import lifecycle
        while True:
            await asyncio.sleep(60)
            try:
                now = dt.now(tz_mod.utc)
                all_instances = store.list_instances(all_=True)

                # Build a fast lookup: session_id -> [completed instances by created_at desc]
                # to avoid O(n²) search for each cooldown instance
                completed_by_session: dict[str, list] = {}
                for s in all_instances:
                    if s.status == InstanceStatus.COMPLETED and s.session_id:
                        if s.session_id not in completed_by_session:
                            completed_by_session[s.session_id] = []
                        completed_by_session[s.session_id].append(s)
                # Sort by created_at descending so most recent is first
                for sids in completed_by_session.values():
                    sids.sort(key=lambda x: x.created_at or "", reverse=True)

                # Asked once per pass, not per instance: it purges expired
                # cooldowns and re-probes credentials, and eighteen parked
                # instances asking the same question eighteen times is the
                # same answer at eighteen times the cost.
                accounts_free = runner.has_spawnable_account()

                # Due retries are collected, ranked and released one at a
                # time, never all at once: on 2026-10-15 the whole backlog
                # started in the minute each window reopened, and the window
                # was gone 3 to 9 minutes later. See cooldown_retry_rank.
                due: list[tuple[int, str, object]] = []
                parked: set[str] = set()
                for inst in all_instances:
                    if not inst.cooldown_retry_at or not inst.cooldown_channel_id:
                        continue
                    parked.add(inst.id)
                    if inst.id in _cooldown_retrying:
                        continue
                    if lifecycle.cooldown_retry_is_due(
                        inst.cooldown_retry_at, now, accounts_free,
                    ):
                        if inst.id not in _cooldown_pull_logged and not lifecycle.cooldown_retry_is_due(
                            inst.cooldown_retry_at, now, accounts_free=False,
                        ):
                            # Once per instance: a retry now waits its turn
                            # behind the stagger and is seen every pass.
                            _cooldown_pull_logged.add(inst.id)
                            log.info(
                                "Pulling cooldown retry for %s forward from %s "
                                "(an account is available again)",
                                inst.id, inst.cooldown_retry_at,
                            )
                        # Skip if session already has completed work after this instance
                        # (e.g. user switched accounts and finished the task manually)
                        # O(1) lookup via pre-built dict instead of O(n) scan per instance
                        # Not for a run a chain waits for: what came after it
                        # is a message the owner typed, and the chain still
                        # stands at its step.
                        completed_after = (
                            inst.session_id
                            and inst.session_id in completed_by_session
                            and completed_by_session[inst.session_id]
                            and (completed_by_session[inst.session_id][0].created_at or "") > (inst.created_at or "")
                            and not store.chain_waiting_for(inst.id)
                        )
                        if completed_after:
                            log.info("Skipping stale cooldown retry for %s — session %s already completed",
                                     inst.id, inst.session_id)
                            store.drop_planned_retry(inst)
                            continue

                        rank = lifecycle.cooldown_retry_rank(inst)
                        if rank is None:
                            await _drop_cooldown_retry(store, inst, discord_bot)
                            continue
                        # Before the pick, so a held retry never stands in
                        # front of one the owner is waiting for.
                        if await _brake_holds_retry(store, inst):
                            continue
                        due.append((rank, inst.created_at or "", inst))

                # Forget retries that left the queue some other way (dropped,
                # stale, killed, answered by hand).
                _cooldown_pull_logged.intersection_update(parked)
                due.sort(key=lambda d: (d[0], d[1]))
                # Kept, not dropped: the next pass asks again, and so does the
                # retry itself right before it clears its plan.
                if due and discord_bot and not await by_itself.may_start(discord_bot):
                    due.clear()
                if due and (
                    time.monotonic() - _cooldown_last_release[0]
                    >= config.COOLDOWN_RETRY_STAGGER_SECS
                ) and await runner.usage_slot_free(due[0][2]) and (
                    # The owner may have retried or cancelled it by hand while
                    # the usage was being read.
                    due[0][2].cooldown_retry_at
                ):
                    inst = due[0][2]
                    if len(due) > 1:
                        log.info(
                            "Releasing cooldown retry %s; %d more waiting, "
                            "one every %ds", inst.id, len(due) - 1,
                            config.COOLDOWN_RETRY_STAGGER_SECS,
                        )
                    _cooldown_last_release[0] = time.monotonic()
                    _cooldown_retrying.add(inst.id)
                    _cooldown_pull_logged.discard(inst.id)
                    if discord_bot:
                        # A child's report is not late for the hours or days it
                        # waited for the limit (or for the weekly brake after it).
                        discord_bot._stamp_brake_time(
                            inst.cooldown_channel_id, "brake_released_at")
                    asyncio.create_task(
                        _do_cooldown_retry(store, runner, inst, discord_bot, _cooldown_retrying)
                    )
            except Exception:
                log.exception("Cooldown loop error")

    # Start background tasks (store refs to prevent GC)
    _bg_tasks = [
        sd_watchdog_task,
        asyncio.create_task(auto_save_loop()),
        asyncio.create_task(cooldown_loop()),
        asyncio.create_task(autonomy.autonomy_loop(store, runner, discord_bot)),
    ]
    if config.AUTO_UPDATE:
        _bg_tasks.append(asyncio.create_task(
            auto_update.auto_update_loop(stop_event, runner, notifier),
        ))
    if discord_bot:
        from bot.discord.account_alerts import run_account_alert_notifier
        _bg_tasks.append(asyncio.create_task(
            run_account_alert_notifier(discord_bot, stop_event),
        ))
        from bot.discord.resource_alerts import run_resource_check
        _bg_tasks.append(asyncio.create_task(
            run_resource_check(discord_bot),
        ))
        if config.PEER_ENABLED:
            from bot.discord.peer_link import run_peer_publisher, run_peer_reader
            _bg_tasks.append(asyncio.create_task(
                run_peer_publisher(discord_bot, stop_event),
            ))
            _bg_tasks.append(asyncio.create_task(
                run_peer_reader(discord_bot, stop_event),
            ))
    # A sign-in that the end of the last process cut off (docs/design/multi-account.md).
    from bot.services import account_login
    _bg_tasks.append(asyncio.create_task(asyncio.to_thread(account_login.clear_leftovers)))
    app_server = None
    # What the restart cut off was started again, or will not be.
    resumed = asyncio.Event()
    if discord_bot:
        # Opens no port before the owner pairs a device (docs/design/app-server.md).
        try:
            from bot.app_server import service as app_service
            from bot.discord.app_inbox import AppInbox
            app_inbox = AppInbox(discord_bot)
            app_server = discord_bot._app_server = app_service.for_bot(
                discord_bot, store, runner, app_inbox, discord_bot._alert_owner, resumed=resumed.is_set)
            app_inbox.source = app_server.source
            _bg_tasks.append(asyncio.create_task(app_server.run()))
        except Exception as exc:
            log.warning("App: the server could not be made (%s)", type(exc).__name__)
    if config.LOG_TRIAGE_ENABLED and discord_bot:
        from bot.discord.log_triage import run_triage_service
        _bg_tasks.append(asyncio.create_task(
            run_triage_service(discord_bot, stop_event),
        ))
    scheduler.start()

    boot_recovery.log_orphan_git(store, runner)

    async def _connect() -> None:
        try:
            await _start_discord(store, runner, notifier, stop_event, bot=discord_bot)
        except Exception:
            log.exception("Failed to start Discord platform")
            discord_bot._start_failed.set()
            stop_event.set()
            return
        log.info(
            "Bot ready — PC: %s, CLI: %s, platforms: %s",
            config.PC_NAME, cli_version,
            ", ".join(name for name, _ in platform_tasks),
        )

    log.info("The app and the sessions can go on, Discord is being connected")
    _bg_tasks.append(asyncio.create_task(_connect()))
    _bg_tasks.append(asyncio.create_task(way_back.watch(
        discord_bot._ready_event.is_set,
        lambda: discord_bot.is_ready() and not discord_bot.is_closed())))

    # Nothing from here on holds up the start: what only tells something waits for
    # Discord in a task of its own, what starts work waits by `by_itself`.
    def _in_background(what: str, work) -> None:
        async def run_it() -> None:
            try:
                await work
            except Exception:
                log.exception("%s failed", what)
        _bg_tasks.append(asyncio.create_task(run_it()))

    # Announce the restart and resume the thread that asked for it, if a
    # reboot note was left behind.
    _in_background("Announcing the restart", boot_recovery.announce_reboot(notifier, discord_bot))

    # Fleet ship: drain post-deploy verify prompts left pending by a
    # self-managed deploy (which reboots this process mid-pipeline) or a
    # crash between deploy and verify. Entries persist in platform_state.
    if discord_bot:
        _fleet_bot = discord_bot

        async def _drain_fleet_verify() -> None:
            await by_itself.wait(_fleet_bot, "fleet_verify_drain")
            from bot.discord import fleet
            n = await fleet.drain_pending_verify(_fleet_bot)
            if n:
                log.info("Fleet ship: dispatched %d post-deploy verify prompts", n)
        asyncio.create_task(_drain_fleet_verify())

    # Collect session_ids that will be auto-resumed (chain resume or drain
    # callback) so orphan cleanup can skip those threads
    auto_resuming_sessions: set[str] = set()
    all_chains = store.get_all_autopilot_chains()
    if all_chains:
        auto_resuming_sessions.update(all_chains.keys())

    # Resume autopilot chains that were interrupted by the restart
    if discord_bot:
        asyncio.create_task(
            boot_recovery.resume_interrupted_chains(
                store, discord_bot, drain_callback_channel_ids, started=resumed.set)
        ).add_done_callback(lambda _: resumed.set())

    # Update thinking messages for orphaned instances (interrupted by restart).
    # Skips instances that will be auto-resumed to avoid confusing
    # "interrupted" → immediate restart sequence.
    _in_background("Updating the cards of the last process", boot_recovery.cleanup_orphan_messages(
        notifier, list({i.id: i for i in (*orphans, *ended)}.values()),
        auto_resuming_sessions, drain_callback_channel_ids,
        interrupt_reason=oom_reason,
    ))

    _in_background("The notice about memory", boot_recovery.post_oom_notice(
        discord_bot, orphans, oom_reason))
    # Kept first and tried again every minute by the loop that saves the state.
    _in_background("The notice about the state", boot_recovery.post_state_notice(store, discord_bot))
    _in_background("The notice about the version", boot_recovery.post_way_back_notice(discord_bot))

    # The "Queued" cards of prompts that were waiting behind a busy thread:
    # say which will still run and which are lost.
    if discord_bot:
        asyncio.create_task(boot_recovery.restore_pending_prompts(
            discord_bot, restart.imported, restart.leftovers,
        ))

    # Wait for shutdown
    await stop_event.wait()
    start_failed = discord_bot is not None and discord_bot._start_failed.is_set()
    if not start_failed:
        way_back.planned_stop()
    # A signal or an update gets here without a reboot drain before it.
    runner.hold_new_work()

    # Graceful shutdown
    log.info("Shutting down...")
    scheduler.stop()
    # Before the drain: an open page asks every few seconds and would go on.
    if app_server is not None:
        await app_server.stop()

    # Drain active queries before tearing down platforms.
    # After kill_all(), the run_instance coroutines process the killed-process
    # result through the normal finalize + send_result flow (platforms still up).
    if runner.is_busy:
        log.info(
            "Waiting for %d active tasks to finish (30s timeout)...",
            runner.active_task_count,
        )
        drained = await runner.wait_until_idle(timeout=30)
        if not drained:
            log.warning(
                "Drain timed out; killing %d remaining processes",
                runner.active_count,
            )
            await runner.kill_all()
            # Give run_instance coroutines time to finalize + deliver results
            drained = await runner.wait_until_idle(timeout=10)
            if not drained:
                runner.force_clear_tasks()

    store.save()
    # Waits for it, off the loop: a stuck disk costs the timeout, not the shutdown.
    # What Discord still saves while it closes is written at once.
    await asyncio.to_thread(store.stop_writer, 10.0)

    if discord_bot:
        try:
            await discord_bot.close()
        except Exception:
            log.exception("Error shutting down Discord")

    # After Discord, so the last messages are in it. Off the loop: a stuck disk
    # costs the timeout, not the shutdown.
    picture_store.stop()
    file_store.stop()
    await asyncio.to_thread(event_log.stop, 5.0)
    if not start_failed:
        await asyncio.to_thread(way_back.copy_state, config.STATE_FILE)
    _release_pid_lock()
    log.info("Shutdown complete")
    return START_FAILED_EXIT_CODE if start_failed else None


async def _self_wake(
    discord_bot, runner, waking: set[str], channel_id: str, prompt: str,
    *, owner_started: bool = False,
) -> str:
    """Resume a thread's session for a due wake, and say how that went.

    "busy" makes the scheduler try again a minute later, "done" and "drop" settle
    the wake. *waking* holds the threads a wake is starting in right now.
    """
    if discord_bot is None:
        return "drop"          # Discord disabled, nothing will ever resume it
    # Not ready yet (bot still connecting / forum map not loaded). A persisted
    # overdue wake can come due on the first tick before this is true: re-arm
    # rather than drop it, since thread_to_project returns None for ALL
    # channels until the map loads (indistinguishable from "thread gone").
    # Without Discord it waits a while and then goes ahead (by_itself).
    if not await by_itself.may_start(discord_bot):
        return "busy"
    lookup = discord_bot._forums.thread_to_project(channel_id)
    if lookup is None:
        log.info("Self-wake: thread %s gone, dropping", channel_id)
        return "drop"          # dead/merged/closed thread, don't resurface
    if not lookup[1].session_id:
        # Thread is alive but has no session bound. Used to be lumped in
        # with "gone" and dropped, which is how three overnight runs
        # finished their work and then vanished in silence (2026-08-27).
        # A wake body is written to stand on its own ("read the log tail,
        # report the numbers"), so dispatching cold into the right thread
        # beats saying nothing: _replay_to_thread starts a fresh session
        # there. The bind fixes above make this a rare last resort.
        log.warning(
            "Self-wake: thread %s is alive but sessionless, dispatching "
            "cold rather than dropping", channel_id,
        )
    # Mid-turn, or a chain that is between two of its steps: then only the thread's
    # lock is held, and waiting for it kept the wake in flight until the chain ended.
    # The last one is a second wake of this thread that has not reached the lock yet.
    if (runner.active_instance_for_channel(channel_id)
            or engine_commands._get_channel_lock(str(channel_id)).locked()
            or channel_id in waking):
        return "busy"
    waking.add(channel_id)
    try:
        # A fired wake runs unattended. Append the end-of-turn protocol so this
        # turn knows to finish with [TURN_COMPLETE] or schedule a fresh wake,
        # otherwise check_wake_request auto-nudges it. (The nudge prompt already
        # says this; the extra copy is harmless reinforcement.)
        ok = await discord_bot._replay_to_thread(
            channel_id, prompt + config.UNATTENDED_TURN_PROTOCOL,
            source="wake", owner_started=owner_started)
    finally:
        waking.discard(channel_id)
    return "done" if ok else "drop"


async def _drop_cooldown_retry(store, inst, discord_bot):
    """Unpark a retry that is not worth a resume (lifecycle.cooldown_retry_rank).

    The thread is told, in one line, so it does not just sit there asleep.
    """
    channel_id = inst.cooldown_channel_id
    store.drop_planned_retry(inst)
    log.info("Dropped cooldown retry %s (automatic nudge, not worth a resume)", inst.id)
    if not channel_id or not discord_bot:
        return
    try:
        ch = discord_bot.get_channel(int(channel_id))
        if ch:
            await send_line(
                ch,
                "This thread was waiting to re-run an automatic follow-up "
                "after the usage limit. I skipped it to save usage; reply "
                "here if you want it to continue.",
                silent=True,
            )
    except Exception:
        log.debug("Could not post the dropped-retry note for %s", inst.id, exc_info=True)


async def _brake_holds_retry(store, inst) -> bool:
    """Does the weekly brake keep this due retry parked? The next pass asks again.

    Only the retry of a turn nobody waited for. One a chain waits for goes on,
    because a chain that started is never stopped.
    """
    if not inst.unattended or store.chain_waiting_for(inst.id):
        return False
    return not await usage_brake.may_start_unattended(store, f"retry {inst.id}")


async def _do_cooldown_retry(store, runner, inst, discord_bot, retrying_set):
    """Auto-retry an instance after usage-limit cooldown expires.

    Holds the per-channel lock for the entire retry, and for the rest of the
    chain that waits for it, so a concurrent text/button on the same thread
    can't double-spawn against the same session (root cause of the t-3501
    duplicate-build incident).
    """
    from bot import chain_again
    from bot.engine.commands import _get_channel_lock

    try:
        channel_id = inst.cooldown_channel_id
        if not channel_id or not discord_bot:
            log.warning("No channel/bot for cooldown retry %s — clearing", inst.id)
            await chain_again.retry_failed(discord_bot, store, inst)
            return

        lock = _get_channel_lock(str(channel_id))
        async with lock:
            await _do_cooldown_retry_locked(
                store, runner, inst, discord_bot, channel_id,
            )

    except Exception:
        log.exception("Cooldown retry failed for %s", inst.id)
        await chain_again.retry_failed(discord_bot, store, inst)
    finally:
        retrying_set.discard(inst.id)


async def _do_cooldown_retry_locked(store, runner, inst, discord_bot, channel_id):
    """Inner cooldown retry body, run while holding the channel lock."""
    from bot import chain_again
    from bot.engine import lifecycle, limit_wait, nothing_new

    if not inst.cooldown_retry_at:
        log.info("Retry of %s was taken away while it waited for its thread", inst.id)
        return
    if limit_wait.drop_orphan(store, inst):
        return
    if not reach.there() and not await by_itself.may_start(discord_bot):
        # It can have waited long for the lock. The planned retry stays.
        log.info("Retry of %s waits, there is no way out", inst.id)
        return

    # Wake the thread (cancel sleep, set active tag)
    discord_bot._cancel_sleep(channel_id)
    try:
        ch = discord_bot.get_channel(int(channel_id))
        if ch:
            asyncio.create_task(discord_bot._clear_thread_sleeping(ch))
            asyncio.create_task(discord_bot._set_thread_active_tag(ch, True))
    except Exception:
        pass

    if store.chain_waiting_for(inst.id):
        # The step itself again and not its prompt, so its answer is read. Only
        # this run moves the chain: a message typed in the same session that hit
        # the same limit is an ordinary retry. No release lock around it, the
        # release step takes that one itself.
        await chain_again.after_limit(discord_bot, store, inst, channel_id)
        return

    # Build RequestContext from discord bot (like scheduler does)
    lookup = discord_bot._forums.thread_to_project(channel_id)
    t_info = lookup[1] if lookup else None
    repo_name = lookup[0].repo_name if lookup else inst.repo_name
    ctx = discord_bot._ctx(channel_id, thread_info=t_info, repo_name=repo_name)
    # Wire the session callbacks so the session this retry produces gets
    # registered onto the thread.  Without this the retry ran through
    # lifecycle.run_instance, which never binds — so even a *successful* retry
    # left the thread sessionless and unable to be resumed by a self-wake.
    # Same omission that was fixed for post-reboot replays (_replay_to_thread).
    if t_info is not None:
        discord_bot._forums.attach_session_callbacks(ctx, t_info, channel_id)
    # Mark this as an unattended turn: nobody typed it, so lifecycle's
    # end-of-turn protocol applies (finish with [TURN_COMPLETE] or schedule a
    # wake, else get auto-nudged rather than silently stranding the thread).
    ctx.source = "cooldown"

    # Create new instance from original
    new_inst = store.clone_instance_for_rerun(
        inst,
        origin_platform=inst.origin_platform,
        effort=inst.effort,
        model=inst.model,
    )
    new_inst.cooldown_retries = inst.cooldown_retries  # Carry count forward
    new_inst.vault_eligible = inst.vault_eligible and not ctx.thread_has_guest
    sandbox.stamp_guest(new_inst, ctx, source=inst)
    # If the prior turn was running in a worktree (build / build-derived),
    # the cooldown can interrupt mid-edit. The resumed agent often thinks
    # the task is already done — leaving uncommitted edits stranded. Nudge
    # it to check git state first so the autopilot's no-commits guard never
    # has to fire.
    if inst.worktree_path and "[Cooldown retry note]" in (inst.prompt or ""):
        new_inst.prompt = inst.prompt  # already carries the note
    elif inst.worktree_path:
        new_inst.prompt = (
            (inst.prompt or "") +
            "\n\n[Cooldown retry note] Your prior turn was interrupted "
            "by a usage-limit cooldown. Before doing anything else, run "
            "`git status` in the worktree. If there are uncommitted edits "
            "from the previous turn, finish the work and commit (with "
            "`git log -1 --oneline` to confirm) before saying you're done."
        )
    else:
        # Non-worktree retry: this turn runs unattended, so append the
        # end-of-turn protocol (finish with [TURN_COMPLETE] or schedule a
        # wake). Worktree retries are excluded — they can't self-wake and get
        # the commit-focused note above instead; they're also excluded from the
        # nudge path by the instance.branch gate in check_wake_request.
        # Once: a retry that hits the limit again is cloned from a prompt
        # that already carries it.
        prompt = inst.prompt or ""
        if config.UNATTENDED_TURN_PROTOCOL not in prompt:
            prompt += config.UNATTENDED_TURN_PROTOCOL
        new_inst.prompt = prompt
    store.update_instance(new_inst)

    # Clear cooldown on the original instance. On disk before the new run starts, or
    # a crash would run it a second time.
    store.drop_planned_retry(inst)
    store.save(wait=True)

    with event_log.of_run(new_inst.id if nothing_new.may_be(new_inst) else None):
        escaped = ctx.messenger.escape(new_inst.display_id())
        handle = await lifecycle.first_card(
            ctx, new_inst, f"⏳ {escaped} auto-retrying after cooldown...")

        log.info("Cooldown retry: %s → %s in channel %s", inst.id, new_inst.id, channel_id)
        try:
            # A retried release takes the release lock a fresh one holds.
            async with ctx.runner.rerun_lock_scope(new_inst):
                await lifecycle.run_instance(ctx, new_inst, handle=handle)

            # Backstop: run_instance never binds, so if the interrupted turn was
            # cut off before it produced a session_id at all, this retry's session
            # is the only one the thread will ever see.  finalize_run has already
            # written the authoritative id onto the instance by now.  Fill-only and
            # worktree-excluded: the rule lives in backfill_thread_session, shared
            # with /retry, the Retry button and continue-on-pay-per-use.
            await lifecycle.backfill_thread_session(ctx, new_inst)
        finally:
            await discord_bot._after_turn(ctx, channel_id)


def _discord_is_down(bot) -> bool:
    """True when this Discord client will not come back without a restart.

    Closed, or its start task ended: the token is wrong, or the gateway closed
    for good. In both cases `_run_discord` has already logged and returned, and
    nothing in the process will ever try again. A client that is merely
    reconnecting is neither, one that `connection.run` makes ready for its next
    try (`_trying`) only looks closed, and None (not started yet, or Discord
    disabled) is not down either.
    """
    if bot is None or getattr(bot, "_trying", False) is True:
        return False
    task = getattr(bot, "_start_task", None)
    return bot.is_closed() or (task is not None and task.done())


def _works_without_discord(bot) -> bool:
    """Kept from Discord by something outside, and at work all the same."""
    return bool(way_back.attempt().get("outside")) and (
        bot._runner.is_busy or reach.away_secs() >= by_itself.AFTER_SECS)


def _make_discord(store, runner):
    """The client, with the map of its threads loaded. It connects to nothing yet."""
    from bot.discord.bot import ClaudeBot

    return ClaudeBot(
        store=store,
        runner=runner,
        guild_id=config.DISCORD_GUILD_ID,
        lobby_channel_id=config.DISCORD_LOBBY_CHANNEL_ID,
        category_id=config.DISCORD_CATEGORY_ID,
        category_name=config.DISCORD_CATEGORY_NAME,
        discord_user_id=config.DISCORD_USER_ID,
    )


async def _start_discord(store, runner, notifier, stop_event, *, bot=None):
    """Connect to Discord, however long that takes, and return once it is ready."""
    if bot is None:
        bot = _make_discord(store, runner)
    bot._notifier = notifier

    def _register() -> None:
        if bot._lobby_channel_id:
            notifier.register(bot.messenger, str(bot._lobby_channel_id))

    # Already now, so what the bot tells meanwhile goes the usual way.
    _register()

    # Start in background task (discord.py's start() blocks)
    async def _run_discord():
        try:
            await bot.start(config.DISCORD_BOT_TOKEN)
        except Exception as exc:
            log.exception("Discord bot crashed")
            if way_back.is_outside(exc):
                way_back.outside("Discord cannot be reached")
            elif way_back.active() and not bot._ready_event.is_set():
                bot._start_failed.set()

    # Kept on the bot, not fire-and-forget: asyncio holds only a weak reference
    # to a task, and _discord_is_down reads this one to tell a client that
    # gave up from one that is reconnecting.
    bot._start_task = asyncio.create_task(_run_discord())

    # Wait for on_ready to finish (auto-provisions category/lobby)
    failed = asyncio.create_task(bot._start_failed.wait())
    ready = asyncio.create_task(bot._ready_event.wait())
    await asyncio.wait({ready, failed}, return_when=asyncio.FIRST_COMPLETED)
    if not ready.done():
        ready.cancel()
    if failed.done():
        raise RuntimeError("the bot could not get ready")
    # From here on the bot is running, and it stops the way it always does.
    failed.add_done_callback(lambda _: stop_event.set())
    bot._start_failed_task = failed

    # Once more: The Ark may have been made in on_ready.
    _register()

    # Startup auth sync — pull credentials from Discord if local auth is broken
    try:
        from bot.services.auth_sync import startup_auth_check
        await startup_auth_check(bot)
    except Exception:
        log.exception("Startup auth check failed (non-fatal)")

    return bot
