"""Recurring task scheduler with smart diffing."""

from __future__ import annotations

import asyncio
import logging
from datetime import datetime, timedelta, timezone
from typing import TYPE_CHECKING, Callable

from bot import config
from bot.textutil import parse_iso_utc
from bot.claude.types import ORPHANED_MESSAGE, InstanceStatus, InstanceType, RunResult, Schedule
from bot.engine import schedules, usage_brake

if TYPE_CHECKING:
    from bot.claude.runner import ClaudeRunner
    from bot.claude.types import Instance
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


def _is_due(sched: Schedule) -> bool:
    due = parse_iso_utc(sched.next_run_at) if sched.enabled else None
    return due is not None and due <= datetime.now(timezone.utc)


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
        # Rows whose turn is going on, from before their task runs until their row
        # is settled. A plain schedule gets its next time only at the end, so
        # without this every tick would start it again.
        self._in_flight: dict[str, asyncio.Task] = {}
        self._waits_for_slot = False
        self._task: asyncio.Task | None = None
        self._running = False

    def start(self) -> None:
        if self._running:
            return
        self._running = True
        self._task = asyncio.create_task(self._loop())
        log.info("Scheduler started")

    def stop(self) -> None:
        """Start nothing more. What was started goes on.

        Those turns end like any other turn of a stopping bot: the shutdown waits
        for them, then ends their process, and they come back as cut off.
        Cancelling them here would settle a wake whose turn had not begun yet, and
        it would be gone.
        """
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
        """Start every due row, each as a task of its own.

        This used to await the whole turn. One wake with a long job held up every
        other wake, every schedule and the look at the watches for as long as that
        job took (docs/design/watches.md, "Every due row on its own").
        """
        # A reboot drain holds new work for after the restart. A due schedule
        # simply stays due and fires on the first tick after it, or after a
        # reboot that failed, so it needs no place in the restart queue.
        # Starting it here instead would keep the drain from ending.
        if self._runner.is_draining:
            return
        self._store.reload_if_changed()
        started = False
        for sid in [s.id for s in self._store.list_schedules()]:
            if self._due_row(sid) is None:
                continue
            if started:
                await asyncio.sleep(config.SCHEDULE_START_STAGGER_SECS)
            if await self._may_start(sid):
                # Read again, and no await from here: the checks took time, and in
                # that time the row can be gone, moved or a drain can have begun.
                sched = self._due_row(sid)
                if sched is None:
                    continue
                self._begin(sched)
                started = True

    def _due_row(self, sid: str) -> Schedule | None:
        """The row as it stands now, if it is to be started now."""
        if self._runner.is_draining or sid in self._in_flight:
            return None
        sched = self._store.get_schedule(sid)
        return sched if sched is not None and _is_due(sched) else None

    def running(self) -> frozenset[str]:
        """The rows that are on their way."""
        return frozenset(self._in_flight)

    def run_now(self, sid: str) -> bool:
        """The owner wants this schedule to run, whatever its time. No await, so two
        taps are one run. False when it is running already, or can't start.

        It takes nothing from the plan: only one that was due anyway is settled as its
        planned run, or it would go twice. A tap is never held by the weekly brake.
        """
        if self._runner.holds(by_person=True) or sid in self._in_flight or not schedules.exists(self._store, sid):
            return False
        sched = self._store.get_schedule(sid)
        by_hand = not _is_due(sched)
        if by_hand:
            schedules.note_running(self._store, sid)
        self._begin(sched, asked=True, by_hand=by_hand)
        return True

    def _begin(self, sched: Schedule, **how: bool) -> None:
        sid = sched.id
        task = asyncio.create_task(self._execute_schedule(sched, **how), name=f"schedule {sid}")
        self._in_flight[sid] = task
        task.add_done_callback(lambda t: self._ended(sid, t))

    async def _may_start(self, sid: str) -> bool:
        """Is there room for this due row? If not it stays due for a later tick."""
        sched = self._due_row(sid)
        if sched is None:
            return False
        # The owner's "Start now" is a tap, and a tap is never held.
        if sched.owner_started:
            return True
        # Near the weekly limit it stays due, and the first tick after
        # the brake lifts runs it (docs/design/weekly-brake.md).
        if not await usage_brake.may_start_unattended(self._store, f"schedule {sid}"):
            self._braked.add(sid)
            schedules.note_held(self._store, sched)
            return False
        if sid in self._braked:
            self._braked.discard(sid)
            if self._on_released is not None and sched.channel_id:
                self._on_released(sched.channel_id)
        free = await self._runner.usage_slot_free()
        if not free and not self._waits_for_slot:
            log.info("Schedule %s is due and waits for a free slot", sid)
        self._waits_for_slot = not free
        return free

    def _ended(self, sid: str, task: asyncio.Task) -> None:
        if self._in_flight.get(sid) is task:
            del self._in_flight[sid]
        if not task.cancelled() and task.exception() is not None:
            log.error("Schedule %s raised", sid, exc_info=task.exception())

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

    async def _execute_schedule(self, sched: Schedule, *, asked: bool = False, by_hand: bool = False) -> None:
        """``asked``: the owner tapped it. ``by_hand``: and it was not due."""
        # Thread-bound self-wake: resume the originating thread's session via
        # _replay_to_thread instead of spawning a fresh instance + Ark broadcast.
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
        instance.unattended = not asked

        instance.status = InstanceStatus.RUNNING
        self._store.update_instance(instance)

        # Counted as work from here, so a run that still waits for its slot is seen
        # by everything that asks whether the bot is idle.
        self._runner.begin_task(instance.id)
        try:
            await self._run_and_settle(sched, instance, by_hand)
        finally:
            self._runner.end_task(instance.id)

    async def _run_and_settle(self, sched: Schedule, instance: Instance, by_hand: bool) -> None:
        try:
            # Pass pinned context so scheduled tasks also get it
            result = await self._runner.run(instance, context=self._store.context)
        except Exception as exc:
            # Settled like a run that failed. Left as it was, the row stayed due and
            # started again at every tick.
            log.exception("Schedule %s: the run raised", sched.id)
            result = RunResult(is_error=True, error_message=str(exc) or type(exc).__name__)

        # Update instance
        instance.session_id = result.session_id
        instance.cost_usd = result.cost_usd
        instance.duration_ms = result.duration_ms
        instance.finished_at = datetime.now(timezone.utc).isoformat()

        if result.interrupted:
            # The bot is stopping. The row stays due, so the next start runs it. One
            # that was asked for is not due, and the list says that it was cut off.
            instance.mark_cut_off(planned=self._runner.stop_is_planned)
            instance.status = InstanceStatus.FAILED
            instance.error = ORPHANED_MESSAGE
            self._store.update_instance(instance, critical=True)
            return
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
        if instance.summary and sched.last_summary and not by_hand:
            changed = instance.summary != sched.last_summary

        # On the row as it is now: the file is read again at every tick, so writing
        # the row this run began with would undo an edit, or bring back a schedule
        # that was deleted meanwhile.
        current = self._store.get_schedule(sched.id)
        if current is not None:
            now = datetime.now(timezone.utc)
            if not by_hand:
                schedules.settle(self._store, current, instance.summary, now)
            elif instance.summary:
                current.last_summary = instance.summary
                self._store.update_schedule(current)
            schedules.note_ran(
                self._store, current.id, ok=not result.is_error, by_hand=by_hand, at=now.timestamp(),
                said=(instance.error if result.is_error else instance.summary) or "")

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
            # The row as it is now, see _run_and_settle. A new wake of the same
            # thread has replaced this one, and then there is nothing to settle.
            sched = self._store.get_schedule(sched.id)
            if sched is None:
                pass
            elif rearm_secs is not None:
                now = datetime.now(timezone.utc)
                sched.last_run_at = now.isoformat()
                nxt = None
                if sched.label and rearm_secs == sched.interval_secs:
                    # A declared nudge follows its own weekdays and wall
                    # clock; stepping by the interval would fire a mon-fri
                    # nudge on Saturday.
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
        on_the_clock = schedules.at_start(self._store, now)
        for sched in self._store.list_schedules():
            if not sched.is_recurring or not sched.interval_secs or sched.id in on_the_clock:
                continue
            if sched.label:
                # Declared nudge: bot.engine.nudges anchors these to a wall
                # clock time. The generic recovery below ("missed a run, go in
                # 30s") would fire an evening nudge at whatever hour the bot
                # restarted, so leave them alone.
                continue
            if sched.last_run_at:
                last = schedules.counts_from(self._store, sched)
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
