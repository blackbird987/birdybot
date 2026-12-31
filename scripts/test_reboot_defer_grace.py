"""A deferred reboot cannot starve: after a grace it drains, up to a fixed limit.

A reboot a session asks for defers while other sessions run, and used to be
retried only when one ended and found nothing else running. In a busy fleet that
moment never comes: on 2026-12-09 one was deferred 37 times between 17:57 and
19:31, posting the same notice each time. Now the time the bot first started
waiting travels with the request, and once it is ``REBOOT_DEFER_GRACE_SECS`` old
the request is queued as a soft drain: work that starts by itself is held for
the restart, and the reboot fires when the running sessions end. A timer makes
that happen on time even if no session ends then.

That wait has an end of its own since 2026-12-30: ``REBOOT_HOLD_MAX_SECS`` after
new work was first held, whatever still runs is stopped (it goes on after the
start). A background job or half a release buys more, up to
``BACKGROUND_TIMEOUT_MAX_SECS``. What a person starts meanwhile goes ahead.

Covers the runner (defer, clock carried through re-defers, escalation by a
session ending and by the timer, joining a queued reboot, a forced reboot
upgrading a soft drain, a stale record's clock ignored, the soft watch clearing
only process-less leftovers, the limit and what moves it), the scheduler holding due schedules during a
drain, and the session-end path announcing only the first deferral.

Run: python scripts/test_reboot_defer_grace.py   (exit 0 on pass)
"""

from __future__ import annotations

import _bootstrap  # noqa: F401  -- relaunches under .venv if deps are missing

import asyncio
import json
import os
import sys
import tempfile
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

_HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(_HERE))

from bot import config  # noqa: E402
from bot.claude.runner import ClaudeRunner, RebootResult  # noqa: E402

_failures: list[str] = []


def _check(cond: bool, label: str) -> None:
    print(f"  {'ok:  ' if cond else 'FAIL:'} {label}")
    if not cond:
        _failures.append(label)


def _iso(dt: datetime) -> str:
    return dt.isoformat()


class _Env:
    """Point the reboot files at a scratch dir and set the knobs per test."""

    def __init__(self, grace: float = 900, drain: float = 600) -> None:
        self.dir = Path(tempfile.mkdtemp(prefix="reboot-grace-"))
        self.saved = {
            k: getattr(config, k) for k in (
                "REBOOT_REQUEST_DEFERRED_FILE", "REBOOT_REQUEST_FILE", "REBOOT_REQUESTS_DIR",
                "USAGE_QUEUE_FILE", "REBOOT_DEFER_GRACE_SECS",
                "REBOOT_DRAIN_TIMEOUT_SECS", "REBOOT_SOFT_DRAIN_ORPHAN_SECS",
                "REBOOT_HOLD_MAX_SECS", "BACKGROUND_TIMEOUT_MAX_SECS",
            )
        }
        config.REBOOT_REQUEST_DEFERRED_FILE = self.dir / "reboot_request.deferred.json"
        config.REBOOT_REQUEST_FILE = self.dir / "reboot_request.json"
        config.REBOOT_REQUESTS_DIR = self.dir / "reboot_requests"
        config.USAGE_QUEUE_FILE = self.dir / "usage_queue.json"
        config.REBOOT_DEFER_GRACE_SECS = grace
        config.REBOOT_DRAIN_TIMEOUT_SECS = drain

    def deferred(self) -> dict | None:
        try:
            return json.loads(config.REBOOT_REQUEST_DEFERRED_FILE.read_text())
        except FileNotFoundError:
            return None

    def close(self) -> None:
        for k, v in self.saved.items():
            setattr(config, k, v)


def _runner() -> tuple[ClaudeRunner, list[str]]:
    """A real runner with the idle callback recorded instead of rebooting."""
    r = ClaudeRunner()
    fired: list[str] = []
    kills: list[str] = []

    async def on_idle() -> None:
        fired.append("reboot")

    async def kill_all() -> None:
        kills.append("kill_all")

    r.set_on_idle_reboot(on_idle)
    r.kill_all = kill_all  # type: ignore[method-assign]
    r._test_kills = kills  # type: ignore[attr-defined]
    return r, fired


async def test_defer_then_redefer_keeps_clock() -> None:
    print("defer within grace, re-defer keeps the first clock")
    env = _Env()
    try:
        r, _ = _runner()
        r.begin_task("q-other")
        res = r.request_reboot({"message": "apply"})
        _check(res is RebootResult.DEFERRED, "deferred while another task runs")
        rec = env.deferred()
        _check(rec is not None and "first_deferred_at" in rec, "record carries first_deferred_at")
        _check(r._defer_escalation is not None, "escalation timer armed")
        _check(not r.is_draining, "not draining yet")

        # The session-end path promotes the record and re-submits it.
        first = rec["first_deferred_at"]
        config.REBOOT_REQUEST_DEFERRED_FILE.unlink()
        res = r.request_reboot(dict(rec))
        rec2 = env.deferred()
        _check(res is RebootResult.DEFERRED, "re-deferred")
        _check(rec2 is not None and rec2["first_deferred_at"] == first, "clock unchanged on re-defer")
        r.clear_reboots()
    finally:
        env.close()


async def test_grace_spent_drains_softly() -> None:
    print("grace spent: soft drain, reboot on last task end, nothing killed")
    env = _Env()
    try:
        r, fired = _runner()
        r.begin_task("q-a")
        r.begin_task("q-b")
        old = datetime.now(timezone.utc) - timedelta(seconds=901)
        res = r.request_reboot({"message": "apply", "first_deferred_at": _iso(old)})
        _check(res is RebootResult.QUEUED, "queued once the grace is spent")
        _check(r.is_draining, "draining: new work is held")
        _check(r.is_soft_draining, "the waiting kind of drain")
        _check(env.deferred() is None, "deferred record removed")
        _check(r.check_spawn_allowed() is not None, "spawns refused during the drain")
        r.end_task("q-a")
        await asyncio.sleep(0.05)
        _check(fired == [], "no reboot while a task still runs")
        r.end_task("q-b")
        await asyncio.sleep(0.05)
        _check(fired == ["reboot"], "reboot fires when the last task ends")
        _check(r._test_kills == [], "nothing was killed")  # type: ignore[attr-defined]
        r.clear_reboots()
    finally:
        env.close()


async def test_timer_escalates_without_session_end() -> None:
    print("the grace timer starts the drain with no session ending")
    env = _Env(grace=0.2)
    try:
        r, fired = _runner()
        r.begin_task("q-long")
        res = r.request_reboot({"message": "apply"})
        _check(res is RebootResult.DEFERRED, "deferred first")
        await asyncio.sleep(1.6)
        _check(r.is_draining, "draining after the grace, though nothing ended")
        _check(env.deferred() is None, "deferred record consumed")
        _check(len(r.pending_reboots()) == 1, "exactly one queued request")
        _check("blocked_by" not in r.pending_reboots()[0], "deferral bookkeeping stripped")
        r.end_task("q-long")
        await asyncio.sleep(0.05)
        _check(fired == ["reboot"], "reboot fires at the end")
        r.clear_reboots()
    finally:
        env.close()


async def test_timer_noop_after_session_end_escalated() -> None:
    print("timer is a no-op when a session end already queued it")
    env = _Env(grace=0.2)
    try:
        r, _ = _runner()
        r.begin_task("q-a")
        r.request_reboot({"message": "apply"})
        rec = env.deferred()
        await asyncio.sleep(0.3)
        # A session end promotes and re-submits before the timer fires.
        config.REBOOT_REQUEST_DEFERRED_FILE.unlink()
        r.request_reboot(dict(rec))
        _check(r.is_draining and len(r.pending_reboots()) == 1, "queued by the session end")
        await asyncio.sleep(1.2)
        _check(len(r.pending_reboots()) == 1, "timer did not add a second request")
        r.clear_reboots()
    finally:
        env.close()


async def test_join_queued_reboot() -> None:
    print("a request during a queued reboot joins it instead of deferring")
    env = _Env()
    try:
        r, _ = _runner()
        r.begin_task("q-a")
        old = datetime.now(timezone.utc) - timedelta(seconds=1000)
        r.request_reboot({"message": "first", "first_deferred_at": _iso(old)})
        res = r.request_reboot({"message": "second"})
        _check(res is RebootResult.QUEUED, "joined")
        _check(len(r.pending_reboots()) == 2, "both requests pending, prompts merge at execution")
        _check(env.deferred() is None, "no deferred record left to fire a second reboot later")
        r.clear_reboots()
    finally:
        env.close()


async def test_force_upgrades_soft_drain() -> None:
    print("a forced reboot during a soft drain switches to the ordinary timer")
    env = _Env()
    try:
        r, _ = _runner()
        r.begin_task("q-a")
        old = datetime.now(timezone.utc) - timedelta(seconds=1000)
        r.request_reboot({"message": "soft", "first_deferred_at": _iso(old)})
        _check(r._drain_timer_soft, "soft first")
        r.request_reboot({"message": "user /reboot"}, force=True)
        await asyncio.sleep(0)
        _check(r.is_draining and not r.is_soft_draining, "ordinary timer now")
        _check(r._drain_timer_task is not None and not r._drain_timer_task.done(), "timer running")
        r.clear_reboots()
        await asyncio.sleep(0)
    finally:
        env.close()


async def test_stale_record_clock_ignored() -> None:
    print("a stale deferred record does not lend its clock")
    env = _Env()
    try:
        r, _ = _runner()
        r.begin_task("q-a")
        long_ago = datetime.now(timezone.utc) - timedelta(seconds=config.REBOOT_DEFERRED_TTL_SECS + 600)
        config.REBOOT_REQUEST_DEFERRED_FILE.write_text(json.dumps({
            "message": "old", "blocked_at": _iso(long_ago),
            "first_deferred_at": _iso(long_ago),
        }))
        res = r.request_reboot({"message": "new"})
        _check(res is RebootResult.DEFERRED, "new request deferred, not drained")
        # A live record's clock does carry over to a newer request.
        recent = datetime.now(timezone.utc) - timedelta(seconds=1000)
        config.REBOOT_REQUEST_DEFERRED_FILE.write_text(json.dumps({
            "message": "live", "blocked_at": _iso(datetime.now(timezone.utc)),
            "first_deferred_at": _iso(recent),
        }))
        res = r.request_reboot({"message": "newer"})
        _check(res is RebootResult.QUEUED, "live record's clock counts: drains")
        r.clear_reboots()
    finally:
        env.close()


async def test_soft_watch_only_clears_processless_leftovers() -> None:
    print("soft watch waits on processes, clears records only when none run")
    env = _Env()
    config.REBOOT_SOFT_DRAIN_ORPHAN_SECS = 0.3
    try:
        r, fired = _runner()
        r.begin_task("q-a")
        r._reboot_requests.append({"message": "x"})
        r._draining = True
        r._processes["q-a"] = object()  # type: ignore[assignment]
        watch = asyncio.ensure_future(r._soft_drain_watch(poll_secs=0.05))
        await asyncio.sleep(0.8)
        _check(not watch.done(), "still waiting while a process runs")
        _check("q-a" in r._active_tasks, "task record kept")
        del r._processes["q-a"]
        await asyncio.sleep(0.8)
        _check(watch.done(), "watch ended once no process ran for the timeout")
        _check(not r._active_tasks, "leftover record cleared")
        await asyncio.sleep(0.05)
        _check(fired == ["reboot"], "reboot fired")
        _check(r._test_kills == [], "nothing killed")  # type: ignore[attr-defined]
        r.clear_reboots()
    finally:
        env.close()


async def test_soft_watch_fires_after_taskless_run() -> None:
    print("soft watch fires the reboot when a run with no task record ends last")
    env = _Env()
    try:
        r, fired = _runner()
        r._reboot_requests.append({"message": "x"})
        r._draining = True
        r._processes["sched-1"] = object()  # type: ignore[assignment]
        watch = asyncio.ensure_future(r._soft_drain_watch(poll_secs=0.05))
        await asyncio.sleep(0.2)
        _check(fired == [], "waits while the scheduled run's process lives")
        del r._processes["sched-1"]  # its cleanup pops it; no end_task follows
        await asyncio.sleep(0.3)
        _check(watch.done(), "watch ended")
        _check(fired == ["reboot"], "reboot fired without an end_task")
        r.clear_reboots()
    finally:
        env.close()


def _waiting(*running: str) -> tuple[ClaudeRunner, list[str]]:
    """A runner whose reboot has begun to hold new work while *running* go on.

    Its stand-in for ``kill_all`` ends the runs, as the real one does.
    """
    r, fired = _runner()

    async def kill_all() -> None:
        r._test_kills.append(sorted(r._active_tasks))  # type: ignore[attr-defined]
        r._processes.clear()
        for iid in list(r._active_tasks):
            r.end_task(iid)

    r.kill_all = kill_all  # type: ignore[method-assign]
    for iid in running:
        r.begin_task(iid)
        r._processes[iid] = object()  # type: ignore[assignment]
    r.request_reboot({"message": "a", "first_deferred_at": _iso(
        datetime.now(timezone.utc) - timedelta(hours=1))})
    return r, fired


def _watch(r: ClaudeRunner) -> asyncio.Task:
    """The runner's own watch, looking more often than every 30 seconds."""
    r._drain_timer_task.cancel()  # type: ignore[union-attr]
    r._drain_timer_soft = True
    return asyncio.ensure_future(r._soft_drain_watch(poll_secs=0.05))


async def test_who_may_start_while_it_waits() -> None:
    print("while a reboot waits a person's work starts and other work is held")
    env = _Env()
    try:
        r, fired = _waiting("q-a")
        _check(r.is_soft_draining, "the reboot waits")
        _check(r.check_spawn_allowed(True) is None, "typed or tapped: starts")
        _check(r.check_spawn_allowed() is not None, "by itself: held")
        _check(r.holds() and not r.holds(by_person=True), "holds() says the same")
        r.request_reboot({"message": "now"}, force=True)
        _check(r.check_spawn_allowed(True) is not None, "a forced reboot holds a person's work too")
        r.clear_reboots()
        _check(r.check_spawn_allowed() is None, "nothing is held once it is off")
        _check(fired == [], "and it never fired")
    finally:
        env.close()


async def test_limit_stops_what_runs() -> None:
    print("the wait ends at its limit, whatever starts or asks meanwhile")
    env = _Env()
    config.REBOOT_HOLD_MAX_SECS = 0.6
    try:
        r, fired = _waiting("q-a")
        watch = r._drain_timer_task
        began = asyncio.get_running_loop().time()
        await asyncio.sleep(0.3)
        _check(r._test_kills == [], "nothing is stopped before it")  # type: ignore[attr-defined]
        _check(not r.stop_is_planned, "and the bot is not stopping yet")
        r.begin_task("q-typed")
        r._processes["q-typed"] = object()  # type: ignore[assignment]
        r.request_reboot({"message": "b"}, "q-typed")
        _check(len(r._reboot_requests) == 2, "a second request joins the first")
        _check(r._drain_timer_task is watch, "and does not start the wait again")
        await asyncio.wait_for(watch, 3)
        took = asyncio.get_running_loop().time() - began
        _check(took < 0.6 + 0.4, f"neither moves the limit (took {took:.2f}s)")
        _check(r._test_kills == [["q-a", "q-typed"]], "both runs stopped, once")  # type: ignore[attr-defined]
        await asyncio.sleep(0.05)
        _check(fired == ["reboot"], f"the reboot fired once (got {fired})")
        _check(r.stop_is_planned, "the runs can see that the stop was planned")
        _check(r.check_spawn_allowed(True) is not None, "and now nothing starts any more")
        r.clear_reboots()
        _check(r._holding_since is None, "the next reboot has a clock of its own")
    finally:
        env.close()


async def test_what_buys_more_time() -> None:
    print("a background job, half a release or git work buys more, up to a second limit")
    from bot.claude.types import InstanceOrigin

    def dog(origin, jobs=()):  # noqa: ANN001, ANN202
        return SimpleNamespace(background_tasks=list(jobs), instance=SimpleNamespace(origin=origin))

    env = _Env()
    config.REBOOT_HOLD_MAX_SECS = 0.2
    config.BACKGROUND_TIMEOUT_MAX_SECS = 60
    try:
        r, fired = _waiting("q-a")
        r._watchdogs["q-a"] = dog(InstanceOrigin.DIRECT, ["sleep"])
        watch = _watch(r)
        await asyncio.sleep(0.6)
        _check(r._test_kills == [], "a run with a background job is left alone")  # type: ignore[attr-defined]
        r._watchdogs["q-a"].background_tasks.clear()
        await asyncio.wait_for(watch, 3)
        _check(len(r._test_kills) == 1, "until that job is done")  # type: ignore[attr-defined]
        r.clear_reboots()

        for origin in (InstanceOrigin.COMMIT, InstanceOrigin.DONE,
                       InstanceOrigin.RELEASE, InstanceOrigin.RESOLVE_MERGE):
            r, fired = _waiting("q-a")
            r._watchdogs["q-a"] = dog(origin)
            _check(r._would_be_lost() is not None, f"a {origin.value} step is waited for")
            r.clear_reboots()
        r, fired = _waiting("q-a")
        r._watchdogs["q-a"] = dog(InstanceOrigin.BUILD)
        _check(r._would_be_lost() is None, "a build is not: it goes on in its own folder")
        async with r._get_repo_lock("/tmp/90000000"):
            _check(r._would_be_lost() is not None, "git work under the repo lock is")
        r.clear_reboots()

        config.BACKGROUND_TIMEOUT_MAX_SECS = 0.5
        r, fired = _waiting("q-a")
        r._watchdogs["q-a"] = dog(InstanceOrigin.DIRECT, ["sleep"])
        await asyncio.wait_for(_watch(r), 3)
        await asyncio.sleep(0.05)
        _check(len(r._test_kills) == 1 and fired == ["reboot"],  # type: ignore[attr-defined]
               "past the second limit it is stopped all the same")
        r.clear_reboots()
    finally:
        env.close()


async def test_forced_late_in_a_wait() -> None:
    print("a reboot forced late in a wait does not start a new ten minutes")
    env = _Env(drain=30)
    config.REBOOT_HOLD_MAX_SECS = 0.5
    try:
        r, fired = _waiting("q-a")
        await asyncio.sleep(0.2)
        r.request_reboot({"message": "now"}, force=True)
        await asyncio.sleep(0.6)
        _check(len(r._test_kills) == 1 and fired == ["reboot"],  # type: ignore[attr-defined]
               "stopped at the limit of the wait it took over")
        r.clear_reboots()
    finally:
        env.close()


async def test_scheduler_holds_during_drain() -> None:
    print("scheduler leaves due schedules alone during a drain")
    from bot.scheduler import Scheduler

    class _Store:
        def __init__(self) -> None:
            self.listed = 0

        def reload_if_changed(self) -> None:
            pass

        def list_schedules(self):
            self.listed += 1
            return []

    store = _Store()
    runner = SimpleNamespace(is_draining=True)
    s = Scheduler(store, runner)  # type: ignore[arg-type]
    await s._check_schedules()
    _check(store.listed == 0, "no schedule looked at while draining")
    runner.is_draining = False
    await s._check_schedules()
    _check(store.listed == 1, "checked again once the drain is over")


async def test_notice_only_on_first_deferral() -> None:
    print("session-end path announces only the first deferral")
    from bot.engine import lifecycle

    env = _Env()
    try:
        r, _ = _runner()
        r.begin_task("q-other")
        sent: list[str] = []

        class _Messenger:
            async def send_text(self, channel, text, **_kw):  # noqa: ANN001
                sent.append(text)

        ctx = SimpleNamespace(
            runner=r, channel_id="111", platform="discord",
            session_id=None, messenger=_Messenger(),
        )
        config.REBOOT_REQUEST_FILE.write_text(json.dumps({"message": "apply"}))
        await lifecycle.check_reboot_request(ctx)
        _check(len(sent) == 1, "first deferral announced")
        _check(bool(sent) and "\u2014" not in sent[0], "notice has no em dash")
        # Next session end: promote and re-defer, silently.
        await lifecycle.check_reboot_request(ctx)
        await lifecycle.check_reboot_request(ctx)
        _check(len(sent) == 1, "re-defers post nothing")
        _check(env.deferred() is not None, "still deferred")
        r.clear_reboots()
    finally:
        env.close()


async def test_goes_on_after_the_last_scheduled_run() -> None:
    print("the last thing it waited for was a scheduled run: it goes on right then")
    env = _Env()
    try:
        r, fired = _runner()
        r.begin_task("s-1")
        r.begin_task("s-2")
        _check(r.request_reboot({"message": "from the app"}) is RebootResult.DEFERRED, "put off")
        r.end_task("s-1")
        await asyncio.sleep(0.02)
        _check(not fired and env.deferred() is not None, "one still runs: it waits on")
        r.end_task("s-2")
        await asyncio.sleep(0.02)
        _check(fired == ["reboot"], "once, without waiting for the grace")
        _check(env.deferred() is None and r._defer_escalation is None, "and nothing of the wait is left")
        r.clear_reboots()

        r, fired = _runner()
        r.begin_task("q-1")
        r.end_task("q-1")
        await asyncio.sleep(0.02)
        _check(not fired and not r.is_draining, "nobody asked: nothing happens")
    finally:
        env.close()


async def test_reading_of_the_wait() -> None:
    print("what is told about a restart that waits")
    env = _Env()
    try:
        r, _ = _runner()
        _check(r.restart_wait() is None, "none")
        r.begin_task("q-1")
        began = datetime.now(timezone.utc) - timedelta(seconds=300)
        r.request_reboot({"message": "a", "first_deferred_at": _iso(began)})
        wait = r.restart_wait()
        _check(wait is not None and wait.state == "put_off", "put off")
        _check(abs(wait.since - began.timestamp()) < 1, "since it was first asked")
        _check(wait.until - wait.since == config.REBOOT_DEFER_GRACE_SECS + config.REBOOT_HOLD_MAX_SECS,
               "and until when at the latest")
        r.request_reboot({"message": "b"})
        _check(r.restart_wait() == wait, "a second asker changes neither")
        r.clear_reboots()

        r, _ = _runner()
        r.begin_task("q-1")
        env.deferred() and config.REBOOT_REQUEST_DEFERRED_FILE.unlink()
        began = datetime.now(timezone.utc) - timedelta(seconds=1000)
        r.request_reboot({"message": "a", "first_deferred_at": _iso(began)})
        wait = r.restart_wait()
        _check(wait.state == "holding" and abs(wait.since - began.timestamp()) < 1, "holding, since the same moment")
        _check(0 < wait.until - datetime.now(timezone.utc).timestamp() - config.REBOOT_HOLD_MAX_SECS + 1 < 2,
               "the limit counts from when new work was held")
        r.end_task("q-1")
        _check(r.restart_wait().state == "going", "and going once nothing runs")
        r.clear_reboots()
    finally:
        env.close()


async def main() -> int:
    for t in (
        test_goes_on_after_the_last_scheduled_run,
        test_reading_of_the_wait,
        test_defer_then_redefer_keeps_clock,
        test_grace_spent_drains_softly,
        test_timer_escalates_without_session_end,
        test_timer_noop_after_session_end_escalated,
        test_join_queued_reboot,
        test_force_upgrades_soft_drain,
        test_stale_record_clock_ignored,
        test_soft_watch_only_clears_processless_leftovers,
        test_soft_watch_fires_after_taskless_run,
        test_who_may_start_while_it_waits,
        test_limit_stops_what_runs,
        test_what_buys_more_time,
        test_forced_late_in_a_wait,
        test_scheduler_holds_during_drain,
        test_notice_only_on_first_deferral,
    ):
        await t()
    if _failures:
        print(f"\nFAILED: {len(_failures)}")
        for f in _failures:
            print(f"  - {f}")
        return 1
    print("\nall passed")
    return 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
