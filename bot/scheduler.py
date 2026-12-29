"""Recurring task scheduler with smart diffing."""

from __future__ import annotations

import asyncio
import logging
from datetime import datetime, timedelta, timezone
from typing import TYPE_CHECKING, Callable

from bot.textutil import parse_iso_utc
from bot.claude.types import InstanceStatus, InstanceType, Schedule
from bot.engine import usage_brake

if TYPE_CHECKING:
    from bot.claude.runner import ClaudeRunner
    from bot.store.state import StateStore

log = logging.getLogger(__name__)


def _step_from(due_iso: str | None, interval_secs: int,
               now: datetime) -> datetime:
    """Next fire time, stepped in whole intervals from ``due_iso``.

    Advancing from the row's own due time (rather than from ``now``) is what
    keeps a wall-clock anchor: a 16:00 daily nudge that actually fired at
    16:00:24 must next fire at 16:00, not 16:00:24. Whole intervals are skipped
    until the result is in the future, so downtime collapses to a single fire
    rather than a burst. Falls back to ``now + interval`` when the row has no
    usable due time.
    """
    if not due_iso or interval_secs <= 0:
        return now + timedelta(seconds=max(interval_secs, 1))
    nxt = parse_iso_utc(due_iso)
    if nxt is None:
        return now + timedelta(seconds=interval_secs)
    step = timedelta(seconds=interval_secs)
    if nxt <= now:
        # Integer arithmetic rather than a while loop: a row left over from a
        # months-long gap would otherwise spin thousands of iterations.
        missed = int((now - nxt) / step) + 1
        nxt += step * missed
    return nxt


class Scheduler:
    """Manages scheduled/recurring tasks on an asyncio loop."""

    def __init__(
        self,
        store: StateStore,
        runner: ClaudeRunner,
        on_result: Callable | None = None,
        on_wake: Callable | None = None,
        messenger_getter: Callable | None = None,
        on_released: Callable | None = None,
    ) -> None:
        self._store = store
        self._runner = runner
        self._on_result = on_result  # async callback(instance, result, changed)
        # () -> Messenger | None, resolved lazily because the Discord client is
        # built after the scheduler. Only the watch heartbeat needs it; a None
        # return means "no chat surface", and watches still fire without one.
        self._messenger_getter = messenger_getter
        # async callback(channel_id, prompt, owner_started=) -> str for self-wakes;
        # returns "busy" (re-arm), "drop"/"done" (consume). See _execute_schedule.
        self._on_wake = on_wake
        # callback(channel_id): the weekly brake held this thread's timer and lets
        # it go now. A spawn wave counts its clocks again from here.
        self._on_released = on_released
        self._braked: set[str] = set()
        self._task: asyncio.Task | None = None
        self._running = False

    def start(self) -> None:
        if self._running:
            return
        self._running = True
        self._task = asyncio.create_task(self._loop())
        log.info("Scheduler started")

    def stop(self) -> None:
        self._running = False
        if self._task:
            self._task.cancel()
            self._task = None
        log.info("Scheduler stopped")

    async def _loop(self) -> None:
        """Check schedules every 30 seconds."""
        while self._running:
            try:
                await self._check_schedules()
            except Exception:
                log.exception("Scheduler error")
            try:
                await self._check_watches()
            except Exception:
                log.exception("Watch poll error")
            await asyncio.sleep(30)

    async def _check_schedules(self) -> None:
        # A reboot drain holds new work for after the restart. A due schedule
        # simply stays due and fires on the first tick after it, or after a
        # reboot that failed, so it needs no place in the restart queue.
        # Starting it here instead would keep the drain from ending.
        if self._runner.is_draining:
            return
        self._store.reload_if_changed()
        now = datetime.now(timezone.utc)
        for sched in self._store.list_schedules():
            if not sched.next_run_at:
                continue
            next_run = parse_iso_utc(sched.next_run_at)
            if next_run is None:
                continue

            if now >= next_run:
                # Near the weekly limit it stays due, and the first tick after
                # the brake lifts runs it (docs/design/weekly-brake.md).
                # The owner's "Start now" is a tap, and a tap is never held.
                if not sched.owner_started and not await usage_brake.may_start_unattended(
                        self._store, f"schedule {sched.id}"):
                    self._braked.add(sched.id)
                    continue
                if sched.id in self._braked:
                    self._braked.discard(sched.id)
                    if self._on_released is not None and sched.channel_id:
                        self._on_released(sched.channel_id)
                await self._execute_schedule(sched)

    async def _check_watches(self) -> None:
        """Poll event-triggered self-wakes (see bot/engine/watches.py).

        Runs AFTER _check_schedules on the same tick, so a watch that trips
        here is picked up as a due wake on the next tick — under a minute
        between the job exiting and the session resuming, with no second
        polling loop in the process.
        """
        from bot.engine import watches

        if not self._store.list_watches():
            return
        messenger = None
        if self._messenger_getter is not None:
            try:
                messenger = self._messenger_getter()
            except Exception:
                log.debug("watch messenger lookup failed", exc_info=True)
        await watches.poll_watches(self._store, messenger)

    async def _execute_schedule(self, sched: Schedule) -> None:
        # Thread-bound self-wake: resume the originating thread's session via
        # _replay_to_thread instead of spawning a fresh instance + Ark broadcast.
        # Awaited inline (like the normal scheduled-task path below awaits
        # runner.run), so wakes are processed one at a time per tick. That's an
        # intentional tradeoff: polling re-checks are non-urgent, and inlining
        # avoids re-firing a still-in-flight wake on the next 30s tick. It never
        # blocks user chat — Discord message handlers run off the event loop,
        # independent of this scheduler task.
        if sched.resume_thread and sched.channel_id:
            await self._fire_wake(sched)
            return

        log.info("Executing schedule %s: %s", sched.id, sched.prompt[:60])

        # Create instance
        instance = self._store.create_instance(
            instance_type=InstanceType.SCHEDULED,
            prompt=sched.prompt,
            mode=sched.mode,
            schedule_id=sched.id,
        )
        # Override repo from schedule
        instance.repo_name = sched.repo_name
        instance.repo_path = sched.repo_path
        instance.effort = self._store.effort
        # /schedule is owner only, so what runs here is the owner's.
        instance.vault_eligible = True
        instance.unattended = True

        instance.status = InstanceStatus.RUNNING
        self._store.update_instance(instance)

        # Run (pass pinned context so scheduled tasks also get it)
        result = await self._runner.run(instance, context=self._store.context)

        # Update instance
        instance.session_id = result.session_id
        instance.cost_usd = result.cost_usd
        instance.duration_ms = result.duration_ms
        instance.finished_at = datetime.now(timezone.utc).isoformat()

        if result.is_error:
            instance.status = InstanceStatus.FAILED
            instance.error = result.error_message or result.result_text
        else:
            instance.status = InstanceStatus.COMPLETED

        self._store.update_instance(instance)

        # Track cost
        if result.cost_usd:
            self._store.add_cost(result.cost_usd)

        # Smart diffing: compare to last run
        changed = True
        if instance.summary and sched.last_summary:
            changed = instance.summary != sched.last_summary

        # Update schedule
        sched.last_run_at = datetime.now(timezone.utc).isoformat()
        sched.last_summary = instance.summary

        if sched.is_recurring and sched.interval_secs:
            sched.next_run_at = (
                datetime.now(timezone.utc) + timedelta(seconds=sched.interval_secs)
            ).isoformat()
        else:
            # One-shot: disable
            sched.enabled = False
            sched.next_run_at = None

        self._store.update_schedule(sched)

        # Notify
        if self._on_result:
            try:
                await self._on_result(instance, result, changed)
            except Exception:
                log.exception("Schedule result callback error")

    async def _fire_wake(self, sched: Schedule) -> None:
        """Fire a thread-bound self-wake via the on_wake callback.

        on_wake resumes the thread's session. It returns "busy" if a turn is
        already active there, in which case we re-arm 60s out rather than
        interleaving with a live exchange. Any other outcome (handled, dropped,
        or an exception) settles the fire. The try/finally guarantees the
        schedule is always settled, so a throwing callback can't leave it
        enabled and retrying every 30s.

        Two shapes settle differently:

        * One-shot (``is_recurring`` False), the ordinary self-wake. Deleted
          rather than disabled so they don't accumulate in state.json; note the
          resumed turn may have already superseded this row via add_wake, so
          delete_schedule tolerates a missing id.
        * Recurring, a declared nudge (see bot.engine.nudges). Re-armed and
          kept, because it is config, not ephemera. The next fire is stepped
          from the row's own due time, not from now, so a nudge written for
          16:00 stays at 16:00 instead of drifting later by however long the
          scheduler tick and the resumed turn took. Whole intervals are skipped
          until the result is in the future, so a bot that was down for three
          days sends one message on the way back up, not three.
        """
        log.info("Firing self-wake %s -> thread %s", sched.id, sched.channel_id)
        rearm_secs: int | None = None
        self._store.firing_wakes.add(sched.id)
        try:
            if self._on_wake is not None:
                outcome = await self._on_wake(
                    sched.channel_id, sched.prompt, owner_started=sched.owner_started)
                if outcome == "busy":
                    rearm_secs = 60
                elif sched.is_recurring and sched.interval_secs:
                    rearm_secs = sched.interval_secs
        except Exception:
            log.exception("Self-wake callback error for %s", sched.id)
            if sched.is_recurring and sched.interval_secs:
                rearm_secs = sched.interval_secs
        finally:
            self._store.firing_wakes.discard(sched.id)
            if rearm_secs is not None:
                now = datetime.now(timezone.utc)
                sched.last_run_at = now.isoformat()
                nxt = None
                if sched.label and rearm_secs == sched.interval_secs:
                    # A declared nudge follows its own weekdays and wall
                    # clock; stepping by the interval would fire a mon-fri
                    # nudge on Saturday.
                    from bot import config
                    from bot.engine import nudges
                    nxt = nudges.next_fire(config.NUDGES_FILE, sched.label, now)
                if nxt is None:
                    nxt = _step_from(sched.next_run_at, rearm_secs, now)
                sched.next_run_at = nxt.isoformat()
                self._store.update_schedule(sched)
            else:
                self._store.delete_schedule(sched.id)

    def recalculate_next_runs(self) -> None:
        """On startup, recalculate next run times from last execution."""
        now = datetime.now(timezone.utc)
        for sched in self._store.list_schedules():
            if not sched.is_recurring or not sched.interval_secs:
                continue
            if sched.label:
                # Declared nudge: bot.engine.nudges anchors these to a wall
                # clock time. The generic recovery below ("missed a run, go in
                # 30s") would fire an evening nudge at whatever hour the bot
                # restarted, so leave them alone.
                continue
            if sched.last_run_at:
                last = parse_iso_utc(sched.last_run_at)
                if last is None:
                    sched.next_run_at = (now + timedelta(seconds=30)).isoformat()
                else:
                    next_run = last + timedelta(seconds=sched.interval_secs)
                    # If we missed runs, schedule for now
                    if next_run < now:
                        next_run = now + timedelta(seconds=30)
                    sched.next_run_at = next_run.isoformat()
            elif not sched.next_run_at:
                sched.next_run_at = (
                    now + timedelta(seconds=sched.interval_secs)
                ).isoformat()
            self._store.update_schedule(sched)
