"""Harness: the owner's schedules in the own app, on the bot's side
(``bot/discord/app_schedules.py``), and "Run again" on the notice of one that failed.

    python scripts/test_app_schedules.py

What a pause, a clock time and a run by hand do to the plan is in
``test_schedules.py``, and the scheduler and its stub runner come from there. Here is
what a tap may do and what the page is told. No live bot, no Discord, no session.
"""

from __future__ import annotations

import _bootstrap  # noqa: F401

import asyncio
import json
import logging
import shutil
import sys
import time
import traceback
from datetime import datetime, timedelta, timezone

import test_app_inbox as base
import test_schedules as plan
from test_app_closing import world
from test_app_inbox import KEY, TMP, check, new_id, patched, refused, running, settle

from bot import config
from bot.app_server.bot_settings import AtTime, Every, NewSchedule, Once
from bot.app_server.inbox import NotSent
from bot.claude.types import RunResult
from bot.engine import notices, quiet, schedules, usage_brake
from bot.scheduler import Scheduler

FAILS = base.FAILS
TEXT = "Read the log of the night.\nSay what is odd."
EVERY_DAY = NewSchedule("harbor", TEXT, AtTime("08:00", ()), False)


def with_scheduler(name: str):  # noqa: ANN201
    """The bot of the other app tests, with the real scheduler on a runner that runs nothing."""
    bot, inbox, _ = world()
    if "harbor" not in bot._store.list_repos():
        folder = TMP / f"harbor-{name}"
        folder.mkdir()
        bot._store.add_repo("harbor", str(folder))
    bot._scheduler = Scheduler(bot._store, plan.Runner())
    return bot, inbox, bot._scheduler._runner


async def shown(inbox):  # noqa: ANN001, ANN201
    return (await inbox.bot_settings()).schedules


async def why(work) -> str:  # noqa: ANN001
    try:
        await work
    except NotSent as exc:
        return str(exc)
    return "it went through"


async def at_the_gate() -> None:
    """Everything that was started has come as far as it can while the runner holds its
    run. ``settle`` would wait for that run as well, to the end of its patience."""
    while tasks := asyncio.all_tasks() - {asyncio.current_task()}:
        if not (await asyncio.wait(tasks, timeout=2, return_when=asyncio.FIRST_COMPLETED))[0]:
            return


def soon(**ahead: int) -> str:
    return (datetime.now(quiet.owner_tz()) + timedelta(**ahead)).strftime("%Y-%m-%dT%H:%M")


async def test_adding() -> None:
    print("\nA new one")
    async with running():
        bot, inbox, _ = with_scheduler("adding")
        store = bot._store
        check(await shown(inbox) == (), "nothing yet")
        tap = new_id()
        await inbox.add_schedule(tap, EVERY_DAY, "device-1")
        await inbox.add_schedule(tap, EVERY_DAY, "device-1")
        rows = await shown(inbox)
        check(len(rows) == 1 and (rows[0].name, rows[0].text, rows[0].repo) == ("Read the log of the night.", TEXT, "harbor"), "one tap is one schedule", rows)
        check(rows[0].when == AtTime("08:00", ()) and not rows[0].change_files and plan.wall(store.get_schedule(rows[0].id).next_run_at) == "08:00", "at that time, and it may only read")
        check(time.time() - quiet.owner_seen(store) < 5, "the owner counts as being there")
        check(store.get_schedule(rows[0].id).repo_path == store.list_repos()["harbor"], "in the project that was picked, whatever is active")
        await inbox.add_schedule(new_id(), NewSchedule("harbor", "Count the crates", Every(6 * 3600), True), "device-2")
        await inbox.add_schedule(new_id(), NewSchedule("harbor", "Look once", Once(once := soon(days=2)), False), "device-2")
        by = {row.name: row for row in await shown(inbox)}
        check(by["Count the crates"].when == Every(6 * 3600) and by["Count the crates"].change_files, "every six hours, and it may change files")
        check(by["Look once"].when == Once(once), "and once, on the owner's clock", by["Look once"])
        check(inbox.schedules_of(["device-2"]) == ("Count the crates", "Look once") and inbox.schedules_of(["device-3"]) == (), "which device made which")

        before = json.dumps(store.get_platform_state("discord"), default=str)
        check(await refused(inbox.add_schedule(one := new_id(), NewSchedule("harbor", f"Use {KEY}", Every(3600), False), "d")) == "bad_request", "no key in it")
        check(KEY not in await why(inbox.add_schedule(new_id(), NewSchedule("harbor", f"Use {KEY}", Every(3600), False), "d")), "and the refusal does not repeat it")
        check(await refused(inbox.add_schedule(new_id(), NewSchedule("harbor", "x", Once(soon(hours=-3)), False), "d")) == "bad_request", "no moment that is over")
        check(await refused(inbox.add_schedule(new_id(), NewSchedule("attic", "x", Every(3600), False), "d")) == "stale", "no project that is not there")
        check(len(await shown(inbox)) == 3 and store.get_app_send(one) is None and json.dumps(store.get_platform_state("discord"), default=str) == before, "none of those left anything")


async def test_taps() -> None:
    print("\nPause, on again, run now, delete")
    async with running():
        bot, inbox, runner = with_scheduler("taps")
        store = bot._store
        await inbox.add_schedule(new_id(), EVERY_DAY, "device-1")
        sid = (await shown(inbox))[0].id
        await inbox.on_schedule(new_id(), sid, "pause")
        row = (await shown(inbox))[0]
        check(row.paused and row.next is None and not store.get_schedule(sid).enabled, "paused, in the store as well", row)
        check(inbox.schedules_of(["device-1"]) == (), "and it is no longer one that goes on")
        await inbox.on_schedule(new_id(), sid, "resume")
        row = (await shown(inbox))[0]
        check(not row.paused and row.next > time.time() and plan.wall(store.get_schedule(sid).next_run_at) == "08:00", "on again, at its time")

        planned = store.get_schedule(sid).next_run_at
        tap = new_id()
        for t in (tap, tap, new_id()):
            await inbox.on_schedule(t, sid, "run_now")
        await at_the_gate()
        check(len(runner.runs) == 1 and (await shown(inbox))[0].running, "three taps are one run")
        check(not runner.runs[0].unattended and runner.runs[0].mode == "explore", "that a person asked for, and that may only read")
        runner.result = RunResult(session_id="s", result_text=f"All quiet, with {KEY}")
        runner.gate.set()
        await settle()
        row = (await shown(inbox))[0]
        check(row.last.how == "ok" and row.last.by_hand and "All quiet" in row.last.said and KEY not in row.last.said, "it says what came of it, without a key", row.last)
        check(store.get_schedule(sid).next_run_at == planned, "and the plan stands")

        runner.restarting = True
        check(await refused(inbox.on_schedule(one := new_id(), sid, "run_now")) == "unavailable" and store.get_app_send(one) is None, "a bot that stops starts nothing, and says so")
        runner.restarting = False

        await inbox.on_schedule(new_id(), sid, "delete")
        check(await shown(inbox) == () and store.get_schedule(sid) is None, "deleted")
        check(await refused(inbox.on_schedule(new_id(), sid, "delete")) == f"no: {None}", "twice is no trouble")
        check(await refused(inbox.on_schedule(new_id(), sid, "run_now")) == "stale", "nothing else can be done to it")


async def test_once() -> None:
    print("\nOne for one moment")
    async with running():
        bot, inbox, runner = with_scheduler("once")
        store = bot._store
        await inbox.add_schedule(new_id(), NewSchedule("harbor", "Look once", Once(soon(hours=5)), False), "d")
        sid = (await shown(inbox))[0].id
        await inbox.on_schedule(new_id(), sid, "pause")
        check(not (await shown(inbox))[0].over, "paused before its moment")
        row = store.get_schedule(sid)
        row.run_at = row.next_run_at = (datetime.now(timezone.utc) - timedelta(hours=1)).isoformat()
        store.update_schedule(row)
        check((await shown(inbox))[0].over, "and its moment goes by")
        check(await refused(inbox.on_schedule(new_id(), sid, "resume")) == "bad_request" and (await shown(inbox))[0].paused, "going on takes a new one")
        check(await refused(inbox.on_schedule(new_id(), sid, "resume", soon(hours=-1))) == "bad_request", "that is still to come")
        await inbox.on_schedule(new_id(), sid, "resume", again := soon(days=1))
        check((now := (await shown(inbox))[0]).when == Once(again) and not now.paused and not now.over, "and then it is on", now)


async def test_what_is_not_theirs() -> None:
    print("\nNudges, wakes and the brake")
    async with running():
        bot, inbox, _ = with_scheduler("others")
        store = bot._store
        wake = store.add_wake("look", "900000000000000001", datetime.now(timezone.utc).isoformat())
        nudge = store.add_schedule("Light the lanterns", interval_secs=7 * 86_400, mode="explore")
        nudge.label = "lanterns"
        store.update_schedule(nudge)
        now = await inbox.bot_settings()
        check(now.schedules == () and [n.text for n in now.nudges] == ["Light the lanterns"], "a nudge stands apart, and a wake nowhere", now)
        for sid in (wake.id, nudge.id):
            got = [await refused(inbox.on_schedule(new_id(), sid, a)) for a in ("pause", "run_now")]
            await inbox.on_schedule(new_id(), sid, "delete")
            check(got == ["stale"] * 2 and store.get_schedule(sid).enabled, "and nothing can be done to it here")

        await inbox.add_schedule(new_id(), EVERY_DAY, "d")
        sid = (await shown(inbox))[0].id
        row = store.get_schedule(sid)
        row.next_run_at = (datetime.now(timezone.utc) - timedelta(minutes=5)).isoformat()
        store.update_schedule(row)
        holds = usage_brake.holding_now(store)
        with patched(config, USAGE_BRAKE_ENABLED=True), patched(usage_brake, holding_now=lambda _s: holds._replace(holding=True)):
            check((await shown(inbox))[0].held, "due, and kept by the brake")
        check(not holds.holding and not (await shown(inbox))[0].held, "and not without one")


async def test_run_again() -> None:
    print("\nRun again, on the notice")
    async with running():
        bot, inbox, runner = with_scheduler("again")
        store = bot._store
        await inbox.add_schedule(new_id(), EVERY_DAY, "d")
        sid = (await shown(inbox))[0].id
        tell = lambda: notices.keep(store, "schedule_failed", sid, "The harbor is closed", name="Read the log", repo="harbor")  # noqa: E731
        tell()
        key = f"notice:schedule_failed:{sid}"
        stamp = lambda: notices.read(store)[key].stamp  # noqa: E731
        check(inbox.desk().schedules == {sid: False}, "it can be run")
        check(await refused(inbox.item(new_id(), key, "run_again", "another")) == "stale" and not runner.runs, "not about what was not shown")
        await inbox.on_schedule(new_id(), sid, "pause")
        await inbox.item(tap := new_id(), key, "run_again", stamp())
        await inbox.item(tap, key, "run_again", stamp())
        await at_the_gate()
        check(len(runner.runs) == 1 and key in notices.read(store), "a paused one runs once, and what it is about stands")
        check(inbox.desk().schedules == {sid: True} and await refused(inbox.item(new_id(), key, "run_again", stamp())) == "stale", "not again while it runs")
        runner.gate.set()
        await settle()
        check((await shown(inbox))[0].paused, "and it is still paused")
        await inbox.item(new_id(), key, "got_it", stamp())
        check(key not in notices.read(store), "Got it takes it away as ever")

        tell()
        store.delete_schedule(sid)
        check(await refused(inbox.item(new_id(), key, "run_again", stamp())) == "stale", "not of a schedule that is gone")
        await inbox.item(new_id(), key, "got_it", stamp())
        check(key not in notices.read(store), "and that notice can go")


async def test_log() -> None:
    print("\nThe log")
    lines: list[str] = []
    handler = logging.Handler()
    handler.emit = lambda record: lines.append(record.getMessage())
    root = logging.getLogger("bot")
    root.addHandler(handler)
    level = root.level
    root.setLevel(logging.DEBUG)
    try:
        async with running():
            _, inbox, _ = with_scheduler("log")
            await inbox.add_schedule(new_id(), EVERY_DAY, "device-1")
            await inbox.on_schedule(new_id(), (await shown(inbox))[0].id, "pause")
    finally:
        root.removeHandler(handler)
        root.setLevel(level)
    check(lines and not any("log of the night" in line or "device-1" in line for line in lines), "says what was done and not what the text is", lines)


async def main() -> int:
    for test in (test_adding, test_taps, test_once, test_what_is_not_theirs, test_run_again, test_log):
        try:
            await test()
        except Exception:
            traceback.print_exc()
            check(False, f"{test.__name__} ran to its end")
    print(f"\n{'FAIL: ' + ', '.join(FAILS) if FAILS else 'all passed'}")
    return 1 if FAILS else 0


if __name__ == "__main__":
    try:
        code = asyncio.run(main())
    finally:
        shutil.rmtree(TMP, ignore_errors=True)
        shutil.rmtree(plan.TMP, ignore_errors=True)
    sys.exit(code)
