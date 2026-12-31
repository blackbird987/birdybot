"""The owner's own schedules: a pause, a time on the clock, and "Run now".

Pins: a paused one does not run, also after a restart and under the release before
this one, and resuming catches up on nothing; "every day at 08:00" stays at 08:00
after a long run, over both changes of the clock and after a spell under that older
release; "Run now" is one run however often it is tapped and takes nothing from the
plan (docs/design/watches.md, "The owner's schedules").

Runs the real scheduler and store on a stub runner, all files in a temp folder. The
older release runs as its own code from its tag, on an invented state.

Run: python scripts/test_schedules.py   (exit 0 on pass)
"""

from __future__ import annotations

import _bootstrap  # noqa: F401  -- relaunches under .venv if deps are missing

import asyncio
import os
import shutil
import subprocess
import sys
import tempfile
import traceback
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from bot import app, config  # noqa: E402
from bot.claude.types import RunResult  # noqa: E402
from bot.engine import notices, schedules, settings_cmds, usage_brake  # noqa: E402
from bot.engine.schedules import When  # noqa: E402
from bot.scheduler import Scheduler  # noqa: E402
from bot.store.state import StateStore  # noqa: E402

# The last release that knows no pause and no clock.
BEFORE = "v0.102.78"
FAILS: list[str] = []
TMP = Path(tempfile.mkdtemp(prefix="schedules_test_"))


def check(ok: object, label: str, detail: object = "") -> None:
    print(f"  {'PASS' if ok else 'FAIL'}  {label}{'' if ok else f'  {detail}'}")
    if not ok:
        FAILS.append(label)


def utc(*parts: int) -> datetime:
    return datetime(*parts, tzinfo=timezone.utc)


def now() -> datetime:
    return datetime.now(timezone.utc)


def at(iso: str | None) -> datetime:
    return datetime.fromisoformat(iso or "1970-01-01T00:00:00+00:00")


def wall(iso: str | None) -> str:
    return at(iso).astimezone(schedules.quiet.owner_tz()).strftime("%H:%M")


class Runner:
    def __init__(self) -> None:
        self.is_draining = self.stop_is_planned = self.restarting = False
        self.runs: list = []
        self.gate = asyncio.Event()
        self.result = RunResult(session_id="s", result_text="three new tides")

    def holds(self, *, by_person: bool) -> bool:
        return self.restarting if by_person else self.is_draining

    async def usage_slot_free(self, instance=None) -> bool:
        return True

    def begin_task(self, iid, **_kw) -> None: ...
    def end_task(self, iid) -> None: ...

    async def run(self, instance, context=None, **_kw):
        self.runs.append(instance)
        await self.gate.wait()
        instance.summary = self.result.result_text or None
        return self.result


class World:
    def __init__(self, name: str, **kw) -> None:
        self.folder = TMP / name
        self.folder.mkdir()
        self.store = StateStore(self.folder / "state.json", self.folder / "results")
        self.store.add_repo("harbor", str(self.folder))
        self.store.add_repo("tides", str(self.folder / "tides"))
        self.runner = Runner()
        self.scheduler = Scheduler(self.store, self.runner, **kw)

    def add(self, when: When, prompt: str = "Look at the tides", **kw):
        return schedules.add(self.store, prompt, when, repo=("harbor", str(self.folder)), mode="explore", **kw)

    def row(self, sid: str):
        return self.store.get_schedule(sid)

    def due(self, sid: str, ago: timedelta = timedelta(minutes=5)) -> None:
        row, when = self.row(sid), (now() - ago).isoformat()
        row.next_run_at = when
        self.store.update_schedule(row)
        if schedules.of(self.store, sid).at:
            schedules.put(self.store, sid, next=when)

    def restart(self) -> None:
        """What a start of the bot does: read the file, then set the times."""
        self.store.save(wait=True)
        self.store = StateStore(self.folder / "state.json", self.folder / "results")
        self.runner = Runner()
        self.scheduler = Scheduler(self.store, self.runner)
        self.scheduler.recalculate_next_runs()

    async def look(self) -> None:
        await self.scheduler._check_schedules()
        await settle()

    async def end(self, result: RunResult | None = None) -> None:
        self.runner.result = result or self.runner.result
        self.runner.gate.set()
        await settle()
        self.runner.gate.clear()


async def settle() -> None:
    for _ in range(20):
        await asyncio.sleep(0)


async def test_adding() -> None:
    print("\nA new one")
    w = World("adding")
    row = schedules.add(w.store, "Look at the tides\nand the wind", When(hours=6),
                        repo=("tides", str(w.folder / "tides")), mode="build", by="device-1")
    check((row.repo_name, row.mode, row.interval_secs) == ("tides", "build", 6 * 3600), "goes in the project it is given, not the active one")
    check(schedules.of(w.store, row.id).by == "device-1" and schedules.name(row) == "Look at the tides", "with who made it, and its first line for a name")
    daily = w.add(When(at="08:00"))
    check(wall(daily.next_run_at) == "08:00" and at(daily.next_run_at) - now() <= timedelta(hours=25), "every day at a time: the first one is the next such moment", daily.next_run_at)
    weekly = w.add(When(at="08:00", days=("mon", "thu")))
    check(at(weekly.next_run_at).astimezone(schedules.quiet.owner_tz()).weekday() in (0, 3) and weekly.interval_secs == 604_800, "on days: only on those")
    old = w.store.add_schedule("typed", interval_secs=3600)
    check(old.repo_name == "harbor", "the one that is typed still takes the active project")
    once = w.add(When(once=now() + timedelta(hours=2)))
    check(not once.is_recurring and once.next_run_at == once.run_at, "once at a moment")


async def test_pause() -> None:
    print("\nA pause")
    w = World("pause")
    row, daily = w.add(When(hours=6)), w.add(When(at="08:00"))
    for one in (row, daily):
        w.due(one.id)
        schedules.pause(w.store, w.row(one.id))
    await w.look()
    check(not w.runner.runs, "it does not start, also when it was due")
    w.restart()
    await w.look()
    check(not w.runner.runs and not w.store.list_schedules(), "nor after a restart")
    check([r.id for r, record in schedules.listed(w.store) if record.paused] == [row.id, daily.id], "and it is still in the list, as paused")
    for one in (row, daily):
        check(schedules.resume(w.store, w.row(one.id), now()), f"{one.id} goes on again")
    await w.look()
    check(not w.runner.runs, "which catches up on nothing")
    check(timedelta(hours=5, minutes=59) < at(w.row(row.id).next_run_at) - now() <= timedelta(hours=6), "an interval counts from now")
    check(wall(w.row(daily.id).next_run_at) == "08:00" and at(w.row(daily.id).next_run_at) > now(), "one on the clock waits for its hour")
    record = schedules.of(w.store, row.id)
    check(not record.paused, "and the record says so too", record)
    # It ran long ago. A start of the bot counts from there, but not to before the pause.
    ran = w.row(row.id)
    ran.last_run_at = (now() - timedelta(days=3)).isoformat()
    w.store.update_schedule(ran)
    w.restart()
    await w.look()
    check(not w.runner.runs and at(w.row(row.id).next_run_at) - now() > timedelta(hours=5), "a restart after it catches up on nothing either", w.row(row.id).next_run_at)

    late = w.add(When(once=now() + timedelta(hours=1)))
    schedules.pause(w.store, w.row(late.id))
    w.due(late.id)
    check(not schedules.resume(w.store, w.row(late.id), now()) and schedules.is_paused(w.store, w.row(late.id)), "one whose only moment is over asks for a new one")
    fresh = now() + timedelta(hours=3)
    check(schedules.resume(w.store, w.row(late.id), now(), fresh) and at(w.row(late.id).next_run_at) == fresh, "and takes it")

    w.due(late.id)
    await w.look()
    schedules.pause(w.store, w.row(late.id))
    await w.end()
    check(late.id not in [r.id for r in schedules.own(w.store)] and schedules.of(w.store, late.id) == schedules.NONE, "one that was paused while it ran its only time is over")
    schedules.delete(w.store, row.id)
    check(w.row(row.id) is None and schedules.of(w.store, row.id) == schedules.NONE, "deleted: its record goes along")


async def test_clock() -> None:
    print("\nA time on the clock")
    w = World("clock")
    row = w.add(When(at="08:00"))
    w.due(row.id)
    await w.look()
    await w.end()
    check(len(w.runner.runs) == 1 and wall(w.row(row.id).next_run_at) == "08:00", "after a run it is at its hour again", w.row(row.id).next_run_at)

    zone, config.OWNER_TZ = config.OWNER_TZ, "Europe/Amsterdam"
    try:
        record = schedules.of(w.store, row.id)
        for label, began, wanted in (
            ("a run of twenty minutes", utc(2027, 1, 11, 7, 20), utc(2027, 1, 12, 7)),
            ("the clock goes forward", utc(2027, 3, 27, 7, 20), utc(2027, 3, 28, 6)),
            ("the clock goes back", utc(2027, 10, 30, 6, 20), utc(2027, 10, 31, 7)),
        ):
            check(schedules.next_time(w.row(row.id), record, began) == wanted, f"{label}: 08:00 the next day",
                  schedules.next_time(w.row(row.id), record, began))
        days = schedules.on_the_clock("08:00", ("mon",), utc(2027, 3, 22, 8))
        check(days == utc(2027, 3, 29, 6), "every week over a change of the clock", days)

        async def start(moment: datetime, *, planned: datetime, ran: datetime | None, stored: datetime | None = None, **more) -> datetime:
            one = w.row(row.id)
            one.next_run_at = (stored or planned).isoformat()
            one.last_run_at = ran.isoformat() if ran else None
            w.store.update_schedule(one)
            schedules.put(w.store, row.id, **{"next": planned.isoformat(), "held": False, **more})
            schedules.at_start(w.store, moment)
            return at(w.row(row.id).next_run_at)

        due, before = utc(2027, 1, 11, 7), utc(2027, 1, 10, 7, 1)
        check(await start(utc(2027, 1, 11, 10), planned=due, ran=before) == due, "missed by three hours: it runs after the start")
        check(await start(utc(2027, 1, 11, 20), planned=due, ran=before) == utc(2027, 1, 12, 7), "missed by thirteen: it waits for the next one")
        check(await start(utc(2027, 1, 12, 10), planned=due, ran=before) == utc(2027, 1, 12, 7), "missed twice: once, for the last one")
        check(await start(utc(2027, 1, 11, 20), planned=due, ran=before, held=True) == due, "kept by the brake: it stays due, however long")
        check(await start(utc(2027, 1, 11, 10), planned=utc(2027, 1, 12, 7), ran=None) == utc(2027, 1, 12, 7), "made after its hour: not today any more")
        check(await start(utc(2027, 1, 11, 10), planned=due, ran=utc(2027, 1, 11, 7, 20), stored=utc(2027, 1, 12, 7, 20)) == utc(2027, 1, 12, 7),
              "moved by an older version: it is at its hour again")
    finally:
        config.OWNER_TZ = zone

    broken = w.add(When(at="08:00"))
    schedules.put(w.store, broken.id, at="25:99")
    w.restart()
    check(at(w.row(broken.id).next_run_at) > now(), "a time that can't be read does not stop a start")


async def test_held() -> None:
    print("\nHeld by the weekly brake")
    w = World("held")
    row = w.add(When(at="08:00"))
    w.due(row.id, timedelta(hours=1))
    due = w.row(row.id).next_run_at

    async def shut(_store, _what):
        return False

    usage_brake.may_start_unattended = shut
    await w.look()
    check(not w.runner.runs and schedules.of(w.store, row.id).held, "it waits, and that is written down")
    w.restart()
    check(w.row(row.id).next_run_at == due, "it stays due over a restart")
    check(w.scheduler.run_now(row.id), "a tap goes ahead")
    await settle()
    usage_brake.may_start_unattended = open_brake
    await w.look()
    await w.end()
    await w.look()
    check(len(w.runner.runs) == 1, "as its planned run: one, not two", len(w.runner.runs))
    record = schedules.of(w.store, row.id)
    check(not record.held and not record.by_hand and at(w.row(row.id).next_run_at) > now(), "and its next time is planned", record)
    check(not w.runner.runs[0].unattended, "a person asked for it, so nothing later holds it")


async def test_run_now() -> None:
    print("\nRun now")
    news: list = []

    async def on_result(inst, _result, changed):
        news.append(changed)

    w = World("now", on_result=on_result)
    row = w.add(When(at="08:00"))
    planned, ran = w.row(row.id).next_run_at, w.row(row.id).last_run_at
    check(w.scheduler.run_now(row.id) and not w.scheduler.run_now(row.id), "two taps")
    await settle()
    check(len(w.runner.runs) == 1 and w.scheduler.running() == {row.id}, "are one run")
    await w.end()
    now_row, record = w.row(row.id), schedules.of(w.store, row.id)
    check((now_row.next_run_at, now_row.last_run_at) == (planned, ran), "the planned time stands")
    last = schedules.last(now_row, record, running=False)
    check(last and (last.how, last.said, last.by_hand) == ("ok", "three new tides", True), "and it says how it went", last)
    w.scheduler.run_now(row.id)
    await settle()
    await w.end()
    check(news == [True, True], "with an answer every time, also the same one", news)
    w.restart()
    check(w.row(row.id).next_run_at == planned, "also after a restart")
    check(schedules.last(w.row(row.id), schedules.of(w.store, row.id), running=False).said == "three new tides", "which keeps what it said")

    schedules.pause(w.store, w.row(row.id))
    check(w.scheduler.run_now(row.id), "a paused one runs too")
    await settle()
    await w.end(RunResult(is_error=True, error_message="The harbor is closed", session_id="s"))
    record = schedules.of(w.store, row.id)
    check(record.paused and not w.row(row.id).enabled and record.how == "failed" and "closed" in record.said, "and stays paused", record)

    w.runner.restarting = True
    check(not w.scheduler.run_now(row.id), "nothing starts in a bot that stops")
    w.runner.restarting = False
    w.runner.is_draining = True
    check(w.scheduler.run_now(row.id), "but it does while a restart only waits, as every tap")
    await settle()
    w.restart()
    last = schedules.last(w.row(row.id), schedules.of(w.store, row.id), running=False)
    check(last.how == "cut" and not w.runner.runs, "one that a restart cuts off says so, and does not start again by itself", last)
    wake = w.store.add_wake("look", "900000000000000001", now().isoformat())
    check(not w.scheduler.run_now(wake.id) and not w.scheduler.run_now("sch-999"), "a wake or one that is gone: no")


async def test_notice() -> None:
    print("\nThe notice of one that failed")
    w = World("notice")

    async def on_result(inst, _result, changed):
        await app._tell_schedule_result(w.store, SimpleNamespace(broadcast=said), inst, changed)

    async def said(*_a, **_kw):
        return None

    w.scheduler._on_result = on_result
    row = w.add(When(hours=6))
    w.due(row.id)
    await w.look()
    await w.end(RunResult(is_error=True, error_message="The harbor is closed", session_id="s"))
    standing = lambda: "schedule_failed" in {n.kind.name for n in notices.read(w.store).values()}  # noqa: E731
    check(standing(), "it stands")
    schedules.pause(w.store, w.row(row.id))
    notices.look_again(w.store)
    check(standing(), "also when the schedule is paused")
    w.scheduler.run_now(row.id)
    await settle()
    check(standing(), "and while it runs again")
    await w.end()
    check(standing(), "and when that failed too")
    w.scheduler.run_now(row.id)
    await settle()
    await w.end(RunResult(session_id="s", result_text="It is open"))
    check(not standing(), "it goes with a run that went well")
    w.scheduler.run_now(row.id)
    await settle()
    await w.end(RunResult(is_error=True, error_message="Closed", session_id="s"))
    schedules.delete(w.store, row.id)
    check(not standing(), "and with the schedule")


async def test_typed() -> None:
    print("\n/schedule in Discord")
    w = World("typed")
    said: list[str] = []

    class Messenger:
        async def send_text(self, _cid, text, **_kw):
            said.append(text)
            return "1"

        def markdown_to_markup(self, text):
            return text

        def escape(self, text):
            return text

    ctx = SimpleNamespace(store=w.store, channel_id="1", messenger=Messenger(), platform="discord")
    row = w.add(When(at="08:00"))
    schedules.pause(w.store, w.row(row.id))
    await settings_cmds.on_schedule(ctx, "list")
    check("paused" in said[-1] and "08:00" in said[-1], "the list shows a paused one, with its time", said)
    await settings_cmds.on_schedule(ctx, f"delete {row.id}")
    check(w.row(row.id) is None and schedules.of(w.store, row.id) == schedules.NONE, "and delete takes the record along", said[-1])


OLDER = """
import asyncio, sys
from pathlib import Path
from bot.claude.types import RunResult
from bot.engine import usage_brake
from bot.scheduler import Scheduler
from bot.store.state import StateStore
from bot import config
config.SCHEDULE_START_STAGGER_SECS = 0
async def free(*_a): return True
usage_brake.may_start_unattended = free
class Runner:
    is_draining = stop_is_planned = False
    async def usage_slot_free(self, *_a): return True
    def begin_task(self, *_a, **_k): pass
    def end_task(self, *_a): pass
    async def run(self, instance, **_k):
        print("ran", instance.schedule_id)
        return RunResult(session_id="s", result_text="done")
async def main():
    path = Path(sys.argv[1])
    store = StateStore(path, path.parent / "results")
    sched = Scheduler(store, Runner())
    sched.recalculate_next_runs()
    await sched._check_schedules()
    for _ in range(50): await asyncio.sleep(0)
    store.save(wait=True)
asyncio.run(main())
"""


async def test_previous_version() -> None:
    print(f"\nThe release before ({BEFORE}) on this state")
    tar = subprocess.run(["git", "-C", str(ROOT), "archive", BEFORE, "bot"], capture_output=True, check=False)
    if tar.returncode:
        check(False, f"needs the tag {BEFORE} (git fetch --tags)", tar.stderr.decode()[:200])
        return
    code = TMP / "code"
    code.mkdir()
    subprocess.run(["tar", "-x", "-C", str(code)], input=tar.stdout, check=True)
    w = World("older")
    paused, daily = w.add(When(at="08:00")), w.add(When(at="08:00"))
    for one in (paused, daily):
        w.due(one.id)
    schedules.pause(w.store, w.row(paused.id))
    w.store.save(wait=True)
    ran = subprocess.run([sys.executable, "-c", OLDER, str(w.folder / "state.json")], cwd=code, capture_output=True, text=True,
                         env=os.environ | {"PYTHONPATH": str(code), "BOT_SCRATCH_DATA_DIR": str(w.folder)}, check=False)
    check(ran.returncode == 0 and ran.stdout.split() == ["ran", daily.id], "leaves the paused one alone, and runs the other", ran.stdout + ran.stderr[-600:])
    w.store = StateStore(w.folder / "state.json", w.folder / "results")
    stepped = w.row(daily.id).next_run_at
    check(schedules.is_paused(w.store, w.row(paused.id)), "it is still paused after that")
    w.restart()
    # An older version counts a day from the end of the run, so not from 08:00.
    check(wall(w.row(daily.id).next_run_at) == "08:00" and at(w.row(daily.id).next_run_at) > now(), "and the other is at 08:00 again", (stepped, w.row(daily.id).next_run_at))


async def open_brake(_store, _what):
    return True


async def main() -> int:
    config.SCHEDULE_START_STAGGER_SECS = 0
    usage_brake.may_start_unattended = open_brake
    for test in (test_adding, test_pause, test_clock, test_held, test_run_now, test_notice, test_typed, test_previous_version):
        try:
            await test()
        except Exception:
            traceback.print_exc()
            check(False, f"{test.__name__} ran to its end")
    print(f"\n{'All checks passed.' if not FAILS else f'FAILED: {len(FAILS)}'}")
    return bool(FAILS)


if __name__ == "__main__":
    try:
        code = asyncio.run(main())
    finally:
        shutil.rmtree(TMP, ignore_errors=True)
    sys.exit(code)
