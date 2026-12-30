"""Every due schedule and wake runs as a task of its own.

On 30 December 2026 the wake of one project's night work ran for two hours, and two
wakes of other threads, due in that time, waited for it to end. So did every watch.
Pins: one long turn holds up nothing else, nothing starts twice, a wake for a thread
whose chain holds the lock answers "busy", and a row that was deleted or edited
during its run stays that way (docs/design/watches.md).

Runs the real scheduler and store on stub runners, all files in a temp folder.

Run: python scripts/test_scheduler_tasks.py   (exit 0 on pass)
"""

from __future__ import annotations

import _bootstrap  # noqa: F401  -- relaunches under .venv if deps are missing

import asyncio
import shutil
import sys
import tempfile
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from bot import app, config  # noqa: E402
from bot.claude.types import InstanceStatus, RunResult  # noqa: E402
from bot.engine import usage_brake  # noqa: E402
from bot.engine.cmd_state import _get_channel_lock  # noqa: E402
from bot.scheduler import Scheduler  # noqa: E402
from bot.store.state import StateStore  # noqa: E402

_failures: list[str] = []
_TMP = Path(tempfile.mkdtemp(prefix="scheduler_tasks_test_"))
PAST = (datetime.now(timezone.utc) - timedelta(minutes=5)).isoformat()


def check(label: str, cond: object, detail: object = "") -> None:
    print(f"  {'PASS' if cond else 'FAIL'}: {label}" + (f"  ({detail})" if detail and not cond else ""))
    if not cond:
        _failures.append(label)


async def _open_brake(_store, _what):
    return True


class Runner:
    """Counts what is at work and lets a test decide when a run ends."""

    def __init__(self) -> None:
        self.is_draining = False
        self.stop_is_planned = False
        self.slots = 99
        self.active: set[str] = set()
        self.runs: list = []
        self.gate = asyncio.Event()
        self.result = RunResult(session_id="s", result_text="done")

    async def usage_slot_free(self, instance=None) -> bool:
        return self.slots > 0

    def begin_task(self, iid, **_kw) -> None:
        self.active.add(iid)

    def end_task(self, iid) -> None:
        self.active.discard(iid)

    async def run(self, instance, context=None, **_kw):
        self.runs.append(instance)
        await self.gate.wait()
        if isinstance(self.result, Exception):
            raise self.result
        return self.result


def world(name: str, **kw):
    folder = _TMP / name
    folder.mkdir()
    store = StateStore(folder / "state.json", folder / "results")
    store.add_repo("Repo", str(folder))
    runner = Runner()
    return store, runner, Scheduler(store, runner, **kw)


async def settle() -> None:
    for _ in range(20):
        await asyncio.sleep(0)


async def two_wakes() -> None:
    print("two wakes due in the same look")
    started: list[str] = []
    gates = {"101": asyncio.Event(), "102": asyncio.Event()}

    async def on_wake(channel_id, _prompt, *, owner_started=False):
        started.append(channel_id)
        await gates[channel_id].wait()
        return "done"

    store, _runner, sched = world("wakes", on_wake=on_wake)
    store.add_wake("look", "101", PAST)
    store.add_wake("look", "102", PAST)
    await asyncio.wait_for(sched._check_schedules(), 5)
    await settle()
    check("both start while the first one's turn goes on", started == ["101", "102"], started)
    for _ in range(3):
        await sched._check_schedules()
        await settle()
    check("and neither a second time", len(started) == 2, started)
    gates["102"].set()
    await settle()
    check("one that ends is settled on its own",
          not store.one_shot_wakes("102") and store.one_shot_wakes("101"))
    gates["101"].set()
    await settle()
    check("nothing is left on its way", not sched._in_flight and not store.firing_wakes)


async def a_long_schedule() -> None:
    print("a schedule with a long run")
    results: list = []

    async def on_result(inst, _result, _changed):
        results.append(inst)

    store, runner, sched = world("long", on_result=on_result)
    first = store.add_schedule("nightly", interval_secs=3600)
    first.next_run_at = PAST
    await sched._check_schedules()
    await settle()
    check("counts as work, so a restart waits for it", len(runner.active) == 1)
    other = store.add_schedule("hourly", interval_secs=3600)
    other.next_run_at = PAST
    await sched._check_schedules()
    await settle()
    check("another one starts next to it, and it does not start again",
          [r.schedule_id for r in runner.runs] == [first.id, other.id],
          [r.schedule_id for r in runner.runs])

    store.delete_schedule(first.id)
    edited = store.get_schedule(other.id)
    edited.prompt = "hourly, edited"
    # What reload_if_changed does: the same row as another object.
    store._schedules[other.id] = type(edited).from_dict(edited.to_dict())
    runner.gate.set()
    await settle()
    check("one deleted during its run stays deleted", store.get_schedule(first.id) is None)
    now = store.get_schedule(other.id)
    check("one edited during its run keeps the edit", now.prompt == "hourly, edited")
    check("and gets its next time", now.last_run_at and now.next_run_at > PAST)
    check("both report", len(results) == 2 and not runner.active)


async def a_wake_replaced_during_its_turn() -> None:
    print("a wake whose turn sets the next one")

    async def on_wake(channel_id, _prompt, *, owner_started=False):
        store.add_wake("again", channel_id, "2099-01-01T00:00:00+00:00")
        return "busy"

    store, _runner, sched = world("replaced", on_wake=on_wake)
    store.add_wake("look", "101", PAST)
    await sched._check_schedules()
    await settle()
    left = store.one_shot_wakes("101")
    check("only the new one is left", [w.prompt for w in left] == ["again"], left)


async def held_back() -> None:
    print("what holds a due row")
    store, runner, sched = world("held")
    row = store.add_schedule("nightly", interval_secs=3600)
    row.next_run_at = PAST
    runner.slots = 0
    await sched._check_schedules()
    check("no free slot: it stays due", not runner.runs and store.get_schedule(row.id).next_run_at == PAST)
    runner.slots = 1
    runner.is_draining = True
    await sched._check_schedules()
    check("a waiting restart: it stays due", not runner.runs)
    runner.is_draining = False

    async def drain_begins(_store, _what):
        runner.is_draining = True
        return True

    usage_brake.may_start_unattended = drain_begins
    await sched._check_schedules()
    await settle()
    check("a restart asked for during the checks: it stays due", not runner.runs)
    usage_brake.may_start_unattended = _open_brake
    runner.is_draining = False
    await sched._check_schedules()
    await settle()
    check("and it starts at the first look after that", len(runner.runs) == 1)
    runner.gate.set()
    await settle()


async def bad_endings() -> None:
    print("runs that do not end well")
    store, runner, sched = world("raises")
    row = store.add_schedule("nightly", interval_secs=3600)
    row.next_run_at = PAST
    runner.result = RuntimeError("no room")
    runner.gate.set()
    await sched._check_schedules()
    await settle()
    inst = runner.runs[0]
    check("a run that raises is failed, not working for ever",
          inst.status == InstanceStatus.FAILED and "no room" in inst.error and not runner.active)
    check("and does not start again at every look", store.get_schedule(row.id).next_run_at > PAST)

    store, runner, sched = world("stopped")
    row = store.add_schedule("nightly", interval_secs=3600)
    row.next_run_at = PAST
    await sched._check_schedules()
    await settle()
    sched.stop()
    await settle()
    check("a stop leaves the run to the shutdown", len(runner.active) == 1)
    runner.result = RunResult(interrupted=True, is_error=True)
    runner.gate.set()
    await settle()
    inst = runner.runs[0]
    check("which writes it down as cut off",
          inst.cut_off == "stopped" and inst.status == InstanceStatus.FAILED and not runner.active)
    check("and the row stays due for the next start", store.get_schedule(row.id).next_run_at == PAST)


async def the_thread_is_taken() -> None:
    print("a wake for a thread that is taken")
    started: list[str] = []
    gate = asyncio.Event()

    async def replay(channel_id, _prompt, **kw):
        started.append((channel_id, kw["source"]))
        await gate.wait()
        return True

    ready = asyncio.Event()
    ready.set()
    bot = SimpleNamespace(
        _ready_event=ready, _replay_to_thread=replay,
        _forums=SimpleNamespace(
            forum_projects={"x": 1},
            thread_to_project=lambda c: (None, SimpleNamespace(session_id="s"))))
    busy: dict[str, str] = {}
    runner = SimpleNamespace(active_instance_for_channel=busy.get)
    waking: set[str] = set()

    async def wake(channel):
        return await app._self_wake(bot, runner, waking, channel, "look")

    async with _get_channel_lock("90000000001"):
        check("a chain between two steps holds only the lock: busy",
              await asyncio.wait_for(wake("90000000001"), 5) == "busy" and not started)
    busy["90000000001"] = "q-1"
    check("a turn that goes on: busy", await wake("90000000001") == "busy")
    busy.clear()
    first = asyncio.create_task(wake("90000000001"))
    await settle()
    check("free: it starts", started == [("90000000001", "wake")], started)
    check("a second wake that comes before the first has the lock: busy",
          await asyncio.wait_for(wake("90000000001"), 5) == "busy" and len(started) == 1)
    gate.set()
    check("and the first is done", await first == "done" and not waking)


async def main() -> int:
    config.SCHEDULE_START_STAGGER_SECS = 0
    usage_brake.may_start_unattended = _open_brake
    for case in (two_wakes, a_long_schedule, a_wake_replaced_during_its_turn, held_back,
                 bad_endings, the_thread_is_taken):
        await case()
    print(f"\n{len(_failures)} failure(s)" if _failures else "\nall passed")
    return 1 if _failures else 0


if __name__ == "__main__":
    try:
        code = asyncio.run(main())
    finally:
        shutil.rmtree(_TMP, ignore_errors=True)
    sys.exit(code)
