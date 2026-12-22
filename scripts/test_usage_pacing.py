"""Usage pacing: sessions are started at a pace the plan can afford.

Background (2026-10-15). Every five-hour window ran out 9, 8, 4 and then 3
minutes after it opened. The cooldown loop released the whole parked backlog
(about sixteen sessions) in the minute each window reopened, each one resumed
a long conversation whose prompt cache had expired during the wait, and each
re-queued itself when it hit the wall again, so the backlog only grew.

Locks:
  1. pace_limit: session tiers, peak hours, the weekly figure never caps,
     never below one, no reading means no usage cap, a reading whose window
     has reset counts as zero, disabled means MAX_CONCURRENT.
  2. The runner holds a starting session while the pace limit is reached,
     lets exactly one waiter through per freed slot, abandons on Kill, and
     gives up after USAGE_PACE_MAX_WAIT_SECS.
  2b. The fast lane: a non-build run starts at once outside the cap while a
     fast-lane slot is free, in arrival order when it is full, and moves into
     the capped count after USAGE_PACE_LIGHT_TURNS assistant turns. Builds
     always queue for the cap.
  3. cooldown_retry_rank: nudges are dropped, typed messages go first, then
     workflow steps, then late child reports; the prefixes it keys on are the
     ones the bot actually writes.
  4. The cooldown loop in app.py releases one retry per pass, behind the
     stagger and the usage slot check, rather than one task per due retry.
  5. Pacing is off by default since 2026-11-02. With the shipped default the
     hold never waits, pace_limit returns MAX_CONCURRENT, usage_slot_free
     reports the real concurrency ceiling, and parked retries still release
     one per stagger interval. Locks 1 to 2b switch pacing on explicitly.

Run: python scripts/test_usage_pacing.py
Exit 0 = all pass, exit 1 = failures.
"""

from __future__ import annotations

import _bootstrap  # noqa: F401  -- relaunches under .venv if deps are missing

import ast
import asyncio
import logging
import re
import sys
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

from bot import config
from bot.claude import usage_pacing
from bot.claude.types import Instance, InstanceOrigin, InstanceStatus, InstanceType


def _inst(id_, prompt="x", origin=InstanceOrigin.DIRECT) -> Instance:
    return Instance(id=id_, name=id_, instance_type=InstanceType.QUERY,
                    status=InstanceStatus.RUNNING, prompt=prompt,
                    repo_name="r", repo_path="/tmp", origin=origin)

failures: list[str] = []


def check(cond: bool, msg: str) -> None:
    if not cond:
        failures.append(msg)


@dataclass
class Reading:
    session_pct: float | None = None
    session_resets_at: datetime | None = None
    week_pct: float | None = None
    week_resets_at: datetime | None = None
    has_data: bool = True


def _shipped(name: str) -> bool:
    """A flag's default as written in config.py, whatever .env says on this machine."""
    src = (Path(__file__).resolve().parents[1] / "bot" / "config.py").read_text(encoding="utf-8")
    match = re.search(rf'os\.getenv\(\s*"{name}",\s*"([^"]*)"', src)
    check(match is not None, f"config.py no longer reads {name} with a default")
    return bool(match) and match.group(1).lower() in ("1", "true", "yes")


# A Saturday, so peak hours never apply unless a test asks for them.
SAT = datetime(2026, 10, 17, 12, 0, tzinfo=timezone.utc)
# A Wednesday at 08:00 Pacific (15:00 UTC): inside the 5-11 peak.
WED_PEAK = datetime(2026, 10, 14, 15, 0, tzinfo=timezone.utc)
WED_OFF = datetime(2026, 10, 14, 22, 0, tzinfo=timezone.utc)


def test_pace_limit() -> None:
    saved_enabled = config.USAGE_PACE_ENABLED
    config.USAGE_PACE_ENABLED = True
    config.USAGE_PACE_SESSION_TIERS = "40:3,65:2,85:1"
    config.USAGE_PACE_PEAK_HOURS_PT = "5-11"
    config.USAGE_PACE_PEAK_CAP = 3
    later = SAT + timedelta(hours=3)
    week_end = SAT + timedelta(days=6)  # 1/7 of the week gone

    lim = lambda r, now=SAT: usage_pacing.pace_limit(r, now, 6)  # noqa: E731

    check(lim(None).limit == 6, "no reading must mean no usage cap")
    check(lim(Reading(session_pct=10, session_resets_at=later)).limit == 6,
          "low session usage must not cap")
    check(lim(Reading(session_pct=40, session_resets_at=later)).limit == 3,
          "40% session must cap at 3")
    check(lim(Reading(session_pct=70, session_resets_at=later)).limit == 2,
          "70% session must cap at 2")
    d = lim(Reading(session_pct=99, session_resets_at=later))
    check(d.limit == 1, "99% session must cap at 1")
    check("99%" in d.reason, f"the reason must name the figure, got {d.reason!r}")
    check(lim(Reading(session_pct=99, session_resets_at=SAT - timedelta(minutes=1))).limit == 6,
          "a session figure from a window that has already reset must count as zero")

    # The weekly limit is deliberately not paced (2026-10-27): 95% of the week
    # used a day into it must not hold anything back.
    d = lim(Reading(session_pct=10, session_resets_at=later,
                    week_pct=95, week_resets_at=week_end))
    check(d.limit == 6 and d.reason == "",
          f"weekly usage must never cap, got {d.limit} {d.reason!r}")
    d = lim(Reading(session_pct=70, session_resets_at=later,
                    week_pct=95, week_resets_at=week_end))
    check(d.limit == 2 and "session usage" in d.reason,
          f"only the session tier may cap, got {d.limit} {d.reason!r}")

    check(usage_pacing.is_peak(WED_PEAK), "Wednesday 08:00 Pacific must be peak")
    check(not usage_pacing.is_peak(WED_OFF), "Wednesday 15:00 Pacific must not be peak")
    check(not usage_pacing.is_peak(SAT), "Saturday must never be peak")
    check(lim(None, WED_PEAK).limit == 3, "peak hours must cap even with no reading")
    check(lim(None, WED_OFF).limit == 6, "off-peak with no reading must not cap")

    check(usage_pacing.pace_limit(Reading(session_pct=99), SAT, 0).limit == 1,
          "the cap must never drop below one")
    config.USAGE_PACE_SESSION_TIERS = "50:0"
    check(lim(Reading(session_pct=99)).limit == 1,
          "a tier configured to zero must still leave one session running")
    config.USAGE_PACE_SESSION_TIERS = "garbage,40:3"
    check(lim(Reading(session_pct=45)).limit == 3, "a bad tier pair must be skipped, not fatal")
    config.USAGE_PACE_SESSION_TIERS = "40:3,65:2,85:1"

    config.USAGE_PACE_ENABLED = False
    check(lim(Reading(session_pct=99), WED_PEAK).limit == 6,
          "disabled pacing must return MAX_CONCURRENT")
    config.USAGE_PACE_ENABLED = saved_enabled


def _runner(reading):
    from bot.claude.runner import ClaudeRunner

    runner = ClaudeRunner(store=None)

    async def reader(_account):
        return reading[0]

    runner.set_usage_reader(reader)
    return runner


async def test_runner_hold() -> None:
    saved = (config.CLAUDE_ACCOUNTS, config.MAX_CONCURRENT,
             config.USAGE_PACE_POLL_SECS, config.USAGE_PACE_MAX_WAIT_SECS,
             config.USAGE_PACE_PEAK_HOURS_PT, config.USAGE_PACE_LIGHT_SLOTS,
             config.USAGE_PACE_ENABLED)
    config.USAGE_PACE_ENABLED = True
    # The capped lane on its own; test_fast_lane covers the other one.
    config.USAGE_PACE_LIGHT_SLOTS = 0
    config.CLAUDE_ACCOUNTS = []
    config.MAX_CONCURRENT = 6
    config.USAGE_PACE_POLL_SECS = 0.01
    config.USAGE_PACE_PEAK_HOURS_PT = ""  # wall-clock independent
    try:
        reading = [Reading(session_pct=99)]
        runner = _runner(reading)
        notes: list[str] = []

        async def progress(head, body):
            notes.append(head)

        inst = _inst("t-1")
        await asyncio.wait_for(runner._await_usage_headroom(inst, progress), 1)
        check(not notes, "an empty house must not hold anyone")

        # One running at the 1-cap: two waiters, one slot frees, one goes.
        runner._paced_running[None] = 1
        released: list[str] = []

        async def waiter(name):
            i = _inst(name)
            await runner._await_usage_headroom(i, progress)
            runner._paced_running[None] += 1  # what run() does, with no await between
            released.append(name)

        tasks = [asyncio.create_task(waiter("a")), asyncio.create_task(waiter("b"))]
        await asyncio.sleep(0.05)
        check(not released, "nobody may pass while the 1-cap is full")
        check("Waiting for usage headroom" in notes, "a held session must say why")
        runner._paced_running[None] -= 1
        await asyncio.sleep(0.05)
        check(len(released) == 1, f"one freed slot must release exactly one, got {released}")
        reading[0] = None  # figures gone: no usage cap at all
        await asyncio.wait_for(asyncio.gather(*tasks), 1)
        check(len(released) == 2, "losing the reading must release the rest")

        # Kill while held.
        reading[0] = Reading(session_pct=99)
        runner._paced_running[None] = 5
        k = _inst("t-kill")
        task = asyncio.create_task(runner._await_usage_headroom(k, None))
        await asyncio.sleep(0.03)
        runner._intentional_kills.add("t-kill")
        await asyncio.wait_for(task, 1)

        # Bounded wait.
        config.USAGE_PACE_MAX_WAIT_SECS = 0.05
        t = _inst("t-timeout")
        await asyncio.wait_for(runner._await_usage_headroom(t, None), 1)

        # First come, first served: held sessions start in arrival order, and
        # neither a newcomer nor the cooldown loop jumps a non-empty line.
        config.USAGE_PACE_MAX_WAIT_SECS = 3600
        runner._paced_running[None] = 1
        order: list[str] = []

        async def queued(name):
            await runner._await_usage_headroom(_inst(name), None)
            runner._paced_running[None] += 1
            order.append(name)

        line = []
        for name in ("x", "y", "z"):
            line.append(asyncio.create_task(queued(name)))
            await asyncio.sleep(0.02)
        check(list(runner._usage_waiters) == ["x", "y", "z"],
              f"waiters must queue in arrival order, got {runner._usage_waiters}")
        runner._paced_running[None] -= 1
        check(not await runner.usage_slot_free(),
              "a free slot with a queue must not read as free to the cooldown loop")
        await asyncio.sleep(0.05)
        check(order == ["x"], f"the head of the line must start first, got {order}")
        runner._paced_running[None] -= 1  # x finishes
        line.append(asyncio.create_task(queued("newcomer")))
        await asyncio.sleep(0.05)
        check(order == ["x", "y"], f"a newcomer must not jump the line, got {order}")
        for _ in range(2):
            runner._paced_running[None] -= 1
            await asyncio.sleep(0.05)
        check(order == ["x", "y", "z", "newcomer"], f"arrival order, got {order}")
        await asyncio.wait_for(asyncio.gather(*line), 1)
        check(not runner._usage_waiters, "every waiter must leave the line")
        runner._paced_running[None] = 5

        # The time limit is per queue: three waiters that time out together
        # must start one per interval, not all at once (the stampede again).
        config.USAGE_PACE_MAX_WAIT_SECS = 0.2
        runner._usage_hold_passed_at.clear()
        timed_out: list[str] = []

        async def stuck(name):
            await runner._await_usage_headroom(_inst(name), None)
            timed_out.append(name)

        stuck_tasks = [asyncio.create_task(stuck(f"s{i}")) for i in range(3)]
        await asyncio.sleep(0.3)
        check(len(timed_out) == 1,
              f"a stalled queue must let one through per interval, got {timed_out}")
        await asyncio.wait_for(asyncio.gather(*stuck_tasks), 2)
        check(len(timed_out) == 3, "every waiter must still start eventually")

        # usage_slot_free mirrors the hold.
        config.USAGE_PACE_MAX_WAIT_SECS = 3600
        runner._paced_running[None] = 0
        check(await runner.usage_slot_free(), "an empty house must have a free slot")
        runner._paced_running[None] = 1
        check(not await runner.usage_slot_free(), "a full 1-cap must report no slot")

        # A reader that raises is no reading, not a crash.
        async def boom(_a):
            raise RuntimeError("endpoint down")

        runner.set_usage_reader(boom)
        check((await runner._usage_check())[1].limit == 6, "a failing reader must fail open")

        # With accounts, the reading is for the account the spawn would use:
        # a resume asks for its session's account, like _run_impl does.
        config.CLAUDE_ACCOUNTS = ["/acct/a", "/acct/b"]
        picks: list[dict] = []
        asked: list[str | None] = []

        def pick(**kw):
            picks.append(kw)
            return kw.get("prefer") or "/acct/a"

        async def record(account):
            asked.append(account)
            return None

        runner._pick_account = pick
        runner.set_usage_reader(record)
        resume = _inst("t-resume")
        resume.session_id = "s-1"
        resume.session_account = "/acct/b"
        await runner._usage_check(resume)
        check(asked == ["/acct/b"], f"a resume must be read on its session's account, got {asked}")
        check(picks and picks[-1].get("prefer") == "/acct/b"
              and "avoid_model_cooldown" in picks[-1],
              f"the pacing pick must mirror the spawn's, got {picks}")
        await runner._usage_check()
        check(asked[-1] == "/acct/a", "with no instance it is plain rotation order")

        # Per account: account a is nearly spent (cap 1, one running) and has
        # a session held at the front of the line. A session for account b,
        # queued behind it, must not wait on a's line or a's count.
        async def by_account(account):
            return Reading(session_pct=99) if account == "/acct/a" else None

        runner.set_usage_reader(by_account)
        runner._paced_running.clear()
        runner._paced_running["/acct/a"] = 1
        held_a = asyncio.create_task(runner._await_usage_headroom(_inst("t-a"), None))
        await asyncio.sleep(0.03)
        check(list(runner._usage_waiters.values()) == ["/acct/a"],
              f"the session for the spent account must be held, got {runner._usage_waiters}")
        on_b = _inst("t-b")
        on_b.session_id = "s-b"
        on_b.session_account = "/acct/b"
        got = await asyncio.wait_for(runner._await_usage_headroom(on_b, None), 1)
        check(got.account == "/acct/b" and not got.light,
              f"a session for the free account must start at once, got {got}")
        check(not held_a.done(), "the spent account's session must still be held")
        runner._intentional_kills.add("t-a")
        await asyncio.wait_for(held_a, 1)
        check(not runner._usage_waiters, "a killed waiter must leave the line")
    except asyncio.TimeoutError:
        failures.append("a usage hold did not end when it should have")
    finally:
        (config.CLAUDE_ACCOUNTS, config.MAX_CONCURRENT,
         config.USAGE_PACE_POLL_SECS, config.USAGE_PACE_MAX_WAIT_SECS,
         config.USAGE_PACE_PEAK_HOURS_PT, config.USAGE_PACE_LIGHT_SLOTS,
         config.USAGE_PACE_ENABLED) = saved


async def test_fast_lane() -> None:
    saved = (config.CLAUDE_ACCOUNTS, config.MAX_CONCURRENT,
             config.USAGE_PACE_POLL_SECS, config.USAGE_PACE_MAX_WAIT_SECS,
             config.USAGE_PACE_PEAK_HOURS_PT, config.USAGE_PACE_LIGHT_SLOTS,
             config.USAGE_PACE_LIGHT_TURNS, config.USAGE_PACE_ENABLED)
    config.USAGE_PACE_ENABLED = True
    config.CLAUDE_ACCOUNTS = []
    config.MAX_CONCURRENT = 6
    config.USAGE_PACE_POLL_SECS = 0.01
    config.USAGE_PACE_MAX_WAIT_SECS = 3600
    config.USAGE_PACE_PEAK_HOURS_PT = ""
    config.USAGE_PACE_LIGHT_SLOTS = 2
    config.USAGE_PACE_LIGHT_TURNS = 3
    try:
        check(usage_pacing.fast_lane_eligible(InstanceOrigin.DIRECT),
              "a typed message must be fast-lane eligible")
        check(usage_pacing.fast_lane_eligible(InstanceOrigin.PLAN),
              "a plan step must be fast-lane eligible")
        check(not usage_pacing.fast_lane_eligible(InstanceOrigin.BUILD),
              "a build step must queue for the cap")
        check(not usage_pacing.fast_lane_eligible(InstanceOrigin.BG),
              "a /bg task must queue for the cap")

        # The 1-cap is full (a build running) and a build is held behind it:
        # a typed message must still start at once, in the fast lane.
        runner = _runner([Reading(session_pct=99)])
        runner._paced_running[None] = 1
        held_build = asyncio.create_task(runner._await_usage_headroom(
            _inst("t-build", origin=InstanceOrigin.BUILD), None))
        await asyncio.sleep(0.03)
        check(list(runner._usage_waiters) == ["t-build"], "the build must be held")
        quick = await asyncio.wait_for(runner._await_usage_headroom(_inst("q-1"), None), 1)
        check(quick.light, f"a typed message must take the fast lane, got {quick}")
        check(None not in runner._usage_hold_passed_at,
              "a fast-lane start must not stamp the capped line's clock, or a "
              "stalled line would never time out")
        runner._take_usage_slot("q-1", quick)
        check(runner._light_running[None] == 1 and runner._paced_running[None] == 1,
              "a fast-lane run must not count against the cap")
        check(not held_build.done(), "a fast-lane start must not release the held build")
        check(await runner.usage_slot_free(_inst("q-retry")),
              "the cooldown loop must see a free fast-lane slot for a typed retry")
        check(not await runner.usage_slot_free(_inst("t-retry", origin=InstanceOrigin.BUILD)),
              "the cooldown loop must not see a fast-lane slot for a build retry")

        # Turns: one message arriving as several events is one turn, and the
        # third turn moves the run into the capped count.
        for msg in ("m1", "m1", "m2"):
            runner._count_usage_turn("q-1", msg)
        check(quick.light and quick.turns == 2,
              f"two distinct messages are two turns, got {quick.turns}")
        runner._count_usage_turn("q-1", "m3")
        check(not quick.light, "the run must leave the fast lane at the turn limit")
        check(runner._light_running[None] == 0 and runner._paced_running[None] == 2,
              "leaving the fast lane must move its count into the capped lane")
        runner._count_usage_turn("q-1", "m4")
        check(runner._paced_running[None] == 2, "a capped run is counted once")
        runner._release_usage_slot("q-1", quick)
        check(runner._paced_running[None] == 1 and "q-1" not in runner._usage_slots,
              "a promoted run must give back its capped count")

        # Full fast lane: the third typed message waits, in arrival order
        # with the next, and starts when a fast-lane run finishes.
        a = await runner._await_usage_headroom(_inst("q-a"), None)
        runner._take_usage_slot("q-a", a)
        b = await runner._await_usage_headroom(_inst("q-b"), None)
        runner._take_usage_slot("q-b", b)
        order: list[str] = []

        async def typed(name):
            slot = await runner._await_usage_headroom(_inst(name), None)
            runner._take_usage_slot(name, slot)
            order.append(name)

        line = [asyncio.create_task(typed("q-c"))]
        await asyncio.sleep(0.02)
        line.append(asyncio.create_task(typed("q-d")))
        await asyncio.sleep(0.03)
        check(not order, f"a full fast lane must hold the next typed message, got {order}")
        check(runner._light_waiters == {"q-c", "q-d"}, "held typed messages wait for the fast lane")
        check(not await runner.usage_slot_free(_inst("q-new")),
              "a newcomer must not jump typed messages held for the fast lane")
        runner._release_usage_slot("q-a", a)
        await asyncio.sleep(0.05)
        check(order == ["q-c"], f"one freed fast-lane slot releases the head, got {order}")
        runner._release_usage_slot("q-b", b)
        await asyncio.wait_for(asyncio.gather(*line), 1)
        check(order == ["q-c", "q-d"], f"arrival order, got {order}")
        check(not runner._light_waiters, "every fast-lane waiter must leave the line")
        check(not held_build.done(), "the build must still be held behind the cap")
        runner._intentional_kills.add("t-build")
        await asyncio.wait_for(held_build, 1)

        # Off: zero slots sends everything through the cap.
        config.USAGE_PACE_LIGHT_SLOTS = 0
        check(not usage_pacing.fast_lane_eligible(InstanceOrigin.DIRECT),
              "zero fast-lane slots must turn the fast lane off")
    except asyncio.TimeoutError:
        failures.append("a fast-lane hold did not end when it should have")
    finally:
        (config.CLAUDE_ACCOUNTS, config.MAX_CONCURRENT,
         config.USAGE_PACE_POLL_SECS, config.USAGE_PACE_MAX_WAIT_SECS,
         config.USAGE_PACE_PEAK_HOURS_PT, config.USAGE_PACE_LIGHT_SLOTS,
         config.USAGE_PACE_LIGHT_TURNS, config.USAGE_PACE_ENABLED) = saved


def test_run_counts_slots() -> None:
    """run() holds before the semaphore, counts right after, gives back in finally."""
    root = Path(__file__).resolve().parents[1] / "bot" / "claude" / "runner"
    tree = ast.parse((root / "core.py").read_text(encoding="utf-8"))
    run = next(n for n in ast.walk(tree)
               if isinstance(n, ast.AsyncFunctionDef) and n.name == "run")

    def calls(node, name) -> bool:
        return (isinstance(node, ast.Expr) and isinstance(node.value, ast.Call)
                and getattr(node.value.func, "attr", "") == name)

    body = run.body
    at = next((i for i, n in enumerate(body)
               if isinstance(n, ast.Assign) and isinstance(n.value, ast.Await)
               and getattr(n.value.value.func, "attr", "") == "_await_usage_headroom"),
              None)
    check(at is not None,
          "run() must call the usage hold at its top level, keeping its slot")
    if at is None:
        return
    hold = body[at]
    check(not any(isinstance(n, ast.AsyncWith) for n in body[:at]),
          "the usage hold must come before the concurrency semaphore, not inside it")
    incr = body[at + 1] if at + 1 < len(body) else None
    check(calls(incr, "_take_usage_slot")
          and ast.dump(incr.value.args[1]) == ast.dump(ast.Name(hold.targets[0].id)),
          "run() must count the slot the hold returned on the statement right "
          "after the hold")
    guard = body[at + 2] if at + 2 < len(body) else None
    check(isinstance(guard, ast.Try)
          and any(isinstance(n, ast.AsyncWith) for n in guard.body)
          and any(calls(f, "_release_usage_slot") for f in guard.finalbody),
          "run() must take the semaphore inside a try that gives the slot back "
          "in its finally")

    # The take is synchronous: an await inside it would let two waiters
    # take one slot.
    adm = ast.parse((root / "admission.py").read_text(encoding="utf-8"))
    for name in ("_take_usage_slot", "_release_usage_slot", "_count_usage_turn"):
        fn = next((n for n in ast.walk(adm)
                   if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)) and n.name == name),
                  None)
        check(isinstance(fn, ast.FunctionDef), f"{name} must exist and be synchronous")

    # The stream counts assistant turns, or nothing ever leaves the fast lane.
    check("_count_usage_turn" in (root / "core.py").read_text(encoding="utf-8"),
          "the stream no longer counts turns for the fast lane")


def test_rank() -> None:
    from bot.engine import lifecycle

    def inst(prompt, origin=InstanceOrigin.DIRECT):
        return _inst("q-1", prompt, origin)

    check(lifecycle.cooldown_retry_rank(inst(lifecycle._NUDGE_PROMPT)) is None,
          "the dead-end nudge must be dropped")
    check(lifecycle.cooldown_retry_rank(inst(lifecycle._PROMISE_NUDGE_PROMPT)) is None,
          "the promise nudge must be dropped")
    check(lifecycle.cooldown_retry_rank(inst("fix the login page")) == 0,
          "a typed message must go first")
    check(lifecycle.cooldown_retry_rank(inst("build it", InstanceOrigin.BUILD)) == 1,
          "a workflow step must come after typed messages")
    check(lifecycle.cooldown_retry_rank(inst('Late report: child "x" finished')) == 2,
          "a late child report must go last")
    check(lifecycle.cooldown_retry_rank(
        inst("[Background context only]\nSYSTEM NUDGE: quoted earlier")) == 0,
          "a typed message that merely quotes a nudge must never be dropped")

    orch = (Path(__file__).resolve().parents[1] / "bot" / "discord" / "orchestrator.py"
            ).read_text(encoding="utf-8")
    check("f'Late report" in orch or 'f"Late report' in orch,
          "the orchestrator no longer writes 'Late report'; update _LATE_REPORT_PREFIX")


def test_loop_staggers() -> None:
    src = (Path(__file__).resolve().parents[1] / "bot" / "app.py").read_text(encoding="utf-8")
    tree = ast.parse(src)
    loop = next(n for n in ast.walk(tree)
                if isinstance(n, ast.AsyncFunctionDef) and n.name == "cooldown_loop")
    fors = [n for n in ast.walk(loop) if isinstance(n, ast.For)]
    spawns_in_for = [
        c for f in fors for c in ast.walk(f)
        if isinstance(c, ast.Call) and getattr(c.func, "attr", "") == "create_task"
    ]
    check(not spawns_in_for,
          "the cooldown loop starts a retry per due instance again; it must "
          "release one per pass behind the stagger")
    text = ast.unparse(loop)
    for needle in ("COOLDOWN_RETRY_STAGGER_SECS", "usage_slot_free", "cooldown_retry_rank"):
        check(needle in text, f"the cooldown loop no longer consults {needle}")


class _LogCapture(logging.Handler):
    def __init__(self) -> None:
        super().__init__()
        self.lines: list[str] = []

    def emit(self, record: logging.LogRecord) -> None:
        self.lines.append(record.getMessage())


async def test_shipped_default_never_holds() -> None:
    """Off by default: a 99% reading inside peak hours holds nothing."""
    from bot.claude.runner import admission

    enabled = _shipped("USAGE_PACE_ENABLED")
    check(not enabled, "usage pacing must ship off")
    saved = (config.CLAUDE_ACCOUNTS, config.MAX_CONCURRENT, config.USAGE_PACE_ENABLED,
             config.USAGE_PACE_PEAK_HOURS_PT)
    real_is_peak = usage_pacing.is_peak
    capture = _LogCapture()
    saved_level = admission.log.level
    admission.log.addHandler(capture)
    admission.log.setLevel(logging.INFO)
    config.USAGE_PACE_ENABLED = enabled
    config.CLAUDE_ACCOUNTS = ["/acct/a", "/acct/b"]
    config.MAX_CONCURRENT = 2
    config.USAGE_PACE_PEAK_HOURS_PT = "5-11"
    usage_pacing.is_peak = lambda now: True  # whatever the wall clock says
    try:
        d = usage_pacing.pace_limit(Reading(session_pct=99), WED_PEAK, 6)
        check(d.limit == 6 and d.reason == "",
              f"off, pace_limit must return MAX_CONCURRENT, got {d.limit} {d.reason!r}")

        runner = _runner([Reading(session_pct=99)])
        notes: list[str] = []

        async def progress(head, body):
            notes.append(head)

        for origin in (InstanceOrigin.DIRECT, InstanceOrigin.BUILD):
            runner._paced_running["/acct/a"] = 50
            runner._paced_running[None] = 50
            slot = await asyncio.wait_for(
                runner._await_usage_headroom(_inst("t-off", origin=origin), progress), 1)
            check(slot.account is None and not slot.light,
                  f"off, the hold must hand back the empty slot, got {slot}")
        check(not notes, f"off, a session must not be told it is held, got {notes}")
        check(not runner._usage_waiters, "off, nobody may join the usage line")
        check(not any("for usage pacing" in line for line in capture.lines),
              f"off, no holding line may be logged, got {capture.lines}")

        # The same call with pacing on holds and logs, so the checks above can fail.
        config.USAGE_PACE_ENABLED = True
        runner._paced_running["/acct/b"] = 50
        held = asyncio.ensure_future(
            runner._await_usage_headroom(_inst("t-on", origin=InstanceOrigin.BUILD), None))
        await asyncio.sleep(0.05)
        check(not held.done(), "on, the same reading must hold the session")
        check(any("for usage pacing" in line for line in capture.lines),
              f"on, the holding line must be logged, got {capture.lines}")
        held.cancel()
        await asyncio.gather(held, return_exceptions=True)
    except asyncio.TimeoutError:
        failures.append("the usage hold waited with pacing off")
    finally:
        admission.log.removeHandler(capture)
        admission.log.setLevel(saved_level)
        usage_pacing.is_peak = real_is_peak
        (config.CLAUDE_ACCOUNTS, config.MAX_CONCURRENT, config.USAGE_PACE_ENABLED,
         config.USAGE_PACE_PEAK_HOURS_PT) = saved


async def test_slot_check_honours_the_ceiling() -> None:
    """With pacing off the cooldown loop's slot check is the concurrency ceiling.

    The disabled hold counts sessions under None while the check would look at
    the real account, so without its own branch it read zero and reported a
    free slot with every session running.
    """
    saved = (config.CLAUDE_ACCOUNTS, config.MAX_CONCURRENT, config.USAGE_PACE_ENABLED)
    config.USAGE_PACE_ENABLED = _shipped("USAGE_PACE_ENABLED")
    config.CLAUDE_ACCOUNTS = ["/acct/a", "/acct/b"]
    config.MAX_CONCURRENT = 2
    try:
        runner = _runner([Reading(session_pct=99)])
        read: list = []
        picked: list = []

        async def reader(account):
            read.append(account)
            return Reading(session_pct=99)

        def pick(**kw):
            picked.append(kw)
            return "/acct/a"

        runner.set_usage_reader(reader)
        runner._pick_account = pick
        typed = _inst("q-retry")
        build = _inst("t-retry", origin=InstanceOrigin.BUILD)

        # What run() does: the hold, the count, then the semaphore.
        started: list = []
        for name in ("t-1", "t-2"):
            slot = await runner._await_usage_headroom(_inst(name), None)
            runner._take_usage_slot(name, slot)
            started.append((name, slot))

        check(await runner.usage_slot_free(typed) and await runner.usage_slot_free(build),
              "a free concurrency slot must read as free")
        await runner._semaphore.acquire()
        check(await runner.usage_slot_free(typed) and await runner.usage_slot_free(build),
              "one of two concurrency slots taken must still read as free")
        await runner._semaphore.acquire()
        check(not await runner.usage_slot_free(typed),
              "every concurrency slot taken must read as full for a typed retry")
        check(not await runner.usage_slot_free(build),
              "every concurrency slot taken must read as full for a build retry")
        runner._semaphore.release()
        check(await runner.usage_slot_free(typed) and await runner.usage_slot_free(build),
              "a released concurrency slot must read as free again")
        runner._semaphore.release()
        check(not read and not picked,
              f"off, the check must not read usage or pick an account, got {read} {picked}")
        for name, slot in started:
            runner._release_usage_slot(name, slot)
    finally:
        (config.CLAUDE_ACCOUNTS, config.MAX_CONCURRENT, config.USAGE_PACE_ENABLED) = saved


async def test_retries_stagger_with_defaults() -> None:
    """Parked retries still release one per stagger interval with pacing off.

    cooldown_loop is a closure inside run() with the whole bot around it, so it
    cannot be driven on its own. This evaluates the loop's real release
    condition, lifted out of app.py, on a simulated clock and a real runner.
    """
    src = (Path(__file__).resolve().parents[1] / "bot" / "app.py").read_text(encoding="utf-8")
    loop = next(n for n in ast.walk(ast.parse(src))
                if isinstance(n, ast.AsyncFunctionDef) and n.name == "cooldown_loop")
    gate = next((n for n in ast.walk(loop) if isinstance(n, ast.If)
                 and "COOLDOWN_RETRY_STAGGER_SECS" in ast.unparse(n.test)), None)
    check(gate is not None, "the cooldown loop no longer has a stagger condition")
    if gate is None:
        return
    condition = compile(ast.Expression(gate.test), "cooldown_loop", "eval",
                        flags=ast.PyCF_ALLOW_TOP_LEVEL_AWAIT)

    saved = (config.CLAUDE_ACCOUNTS, config.MAX_CONCURRENT, config.USAGE_PACE_ENABLED)
    config.USAGE_PACE_ENABLED = _shipped("USAGE_PACE_ENABLED")
    config.CLAUDE_ACCOUNTS = ["/acct/a", "/acct/b"]
    config.MAX_CONCURRENT = 2
    try:
        runner = _runner([Reading(session_pct=99)])
        clock = [0.0]
        last_release = [float("-inf")]
        due = [(0, str(i), _inst(f"q-{i}")) for i in range(50)]
        for _, _, inst in due:
            inst.cooldown_retry_at = "2026-10-15T00:00:00+00:00"
        namespace = {
            "due": due, "config": config, "runner": runner,
            "time": SimpleNamespace(monotonic=lambda: clock[0]),
            "_cooldown_last_release": last_release,
        }
        stagger = config.COOLDOWN_RETRY_STAGGER_SECS
        check(stagger > 0, "the stagger must stay on")

        async def released() -> bool:
            result = eval(condition, namespace)
            result = await result if asyncio.iscoroutine(result) else result
            if result:
                last_release[0] = clock[0]
                due.pop(0)
            return bool(result)

        times: list[float] = []
        for step in range(25):
            clock[0] = step * stagger / 6
            if await released():
                times.append(clock[0])
        check(times == [i * stagger for i in range(len(times))] and len(times) == 5,
              f"one retry per {stagger}s from the first pass, got {times}")

        # A full house holds the release even with the stagger long since up,
        # and it goes as soon as a slot frees.
        clock[0] += stagger * 10
        await runner._semaphore.acquire()
        await runner._semaphore.acquire()
        check(not await released(), "no retry may be released into a full house")
        runner._semaphore.release()
        check(await released(), "a freed slot must release the next retry")
        runner._semaphore.release()
        check(not await released(), "the stagger must still space the next one")

        # Retried or cancelled by hand while the loop was reading the usage.
        clock[0] += stagger * 10
        due[0][2].cooldown_retry_at = None
        check(not await released(), "a retry no longer parked must not be released")
    finally:
        (config.CLAUDE_ACCOUNTS, config.MAX_CONCURRENT, config.USAGE_PACE_ENABLED) = saved


async def test_reader() -> None:
    from bot.engine import plan_usage

    saved = (config.PLAN_USAGE_API_ENABLED,)
    config.PLAN_USAGE_API_ENABLED = False
    try:
        check(await plan_usage.reading_for_pacing(None) is None,
              "plan usage disabled must give pacing no reading")
        check(await plan_usage.reading_for_pacing("/nonexistent") is None,
              "plan usage disabled must give pacing no reading for a named account")
    finally:
        (config.PLAN_USAGE_API_ENABLED,) = saved


def main() -> int:
    test_pace_limit()
    asyncio.run(test_runner_hold())
    asyncio.run(test_fast_lane())
    test_run_counts_slots()
    test_rank()
    test_loop_staggers()
    asyncio.run(test_shipped_default_never_holds())
    asyncio.run(test_slot_check_honours_the_ceiling())
    asyncio.run(test_retries_stagger_with_defaults())
    asyncio.run(test_reader())
    if failures:
        print("FAIL: usage pacing")
        for f in failures:
            print(f"  - {f}")
        return 1
    print("PASS: usage pacing")
    return 0


if __name__ == "__main__":
    sys.exit(main())
