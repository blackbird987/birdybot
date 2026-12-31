"""The weekly usage brake: near the limit, work nobody waits for waits itself.

From 90% of the week (the reserve is 10%) new unattended starts are held, and the
owner's messages, taps and running chains go on as before
(docs/design/weekly-brake.md). An earlier weekly cap was removed on 2026-10-27
because it slowed every session, typed ones included, so half of this file is
about what must NOT be held.

Drives the real rule, queue, releaser, scheduler, spawn dispatch, wave join,
fleet release and autonomy tick on stub bots. Every file is a temp file, the
usage readings are made up and the clocks are moved by hand.

Run: python scripts/test_usage_brake.py   (exit 0 on pass)
"""

from __future__ import annotations

import _bootstrap  # noqa: F401  -- relaunches under .venv if deps are missing

import asyncio
import json
import logging
import re
import shutil
import sys
import tempfile
import time as real_time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from bot import config  # noqa: E402

# Before the imports below, one of which points the queue at a file of its own.
_LIVE = {k: getattr(config, k) for k in (
    "USAGE_QUEUE_FILE", "DRAIN_QUEUE_FILE", "PENDING_PROMPTS_FILE", "STATE_FILE")
    if hasattr(config, k)}

import test_auto_fix_source as af  # noqa: E402  -- stubs, run by their own main only
import test_chain_botcmd as cb  # noqa: E402
import test_orchestrator_join as oj  # noqa: E402
import test_usage_gate as gate  # noqa: E402
import verify_fleet_sim as fs  # noqa: E402
from bot import app, autonomy, replay_queue  # noqa: E402
from bot.claude.types import (  # noqa: E402
    LIMIT_WAIT, Instance, InstanceOrigin, InstanceStatus, InstanceType, RunResult,
)
from bot.discord import (  # noqa: E402
    fleet, idle, interactions, orchestrator as orch, prompt_review, thread_ctx, usage_gate,
)
from bot.discord.bot import ClaudeBot  # noqa: E402
from bot.discord.forums import ForumManager, ForumProject, ThreadInfo  # noqa: E402
from bot.engine import (  # noqa: E402
    auto_fix, commands, instance_cmds, judge, pending, plan_usage, usage_brake, watches, workflows,
)
from bot.engine.cmd_state import _get_channel_lock  # noqa: E402
from bot.engine.directives import chain as chain_mod  # noqa: E402
from bot.platform.base import (  # noqa: E402
    HUMAN_SOURCES, UNATTENDED_SOURCES, RequestContext, SpawnArgs,
)
from bot.scheduler import Scheduler  # noqa: E402
from bot.store.state import StateStore  # noqa: E402

_failures: list[str] = []
_TMP = Path(tempfile.mkdtemp(prefix="usage_brake_test_"))
STAGGER = config.COOLDOWN_RETRY_STAGGER_SECS


def check(cond: object, label: str, detail: object = "") -> None:
    print(f"  {'PASS' if cond else 'FAIL'}: {label}")
    if not cond:
        if detail != "":
            print(f"        {detail!r}"[:1200])
        _failures.append(label)


# --- Clocks, readings, logs -------------------------------------------------


class _Clock:
    """``time`` inside the queue and the fleet: the stagger is moved by hand."""

    def __init__(self) -> None:
        self.t = 1000.0

    def monotonic(self) -> float:
        return self.t

    def time(self) -> float:
        return real_time.time()


CLOCK = _Clock()


class _Usage:
    """What the usage endpoint answers, and the brake's own clock."""

    def __init__(self) -> None:
        self.offset = timedelta(0)
        self.answer: list | Exception = []
        self.asked = 0

    def now(self) -> datetime:
        return datetime.now(timezone.utc) + self.offset

    async def get(self, *_a, **_kw) -> list:
        self.asked += 1
        if isinstance(self.answer, Exception):
            raise self.answer
        return self.answer


USAGE = _Usage()


def acct(pct, *, resets_in: float | None = 72, age: float = 0, label: str = "main",
         state: str = plan_usage.STATE_OK, stale: bool = False):
    """One account's reading. *resets_in* in hours, *age* in seconds."""
    now = USAGE.now()
    return plan_usage.AccountUsage(
        label=label, config_dir="", state=state, week_pct=pct,
        week_resets_at=None if resets_in is None else now + timedelta(hours=resets_in),
        fetched_at=now.timestamp() - age, stale=stale)


def spent() -> None:
    USAGE.answer = [acct(93.0)]


def roomy() -> None:
    USAGE.answer = [acct(20.0)]


class _Logs(logging.Handler):
    def __init__(self) -> None:
        super().__init__()
        self.rows: list[tuple[int, str]] = []

    def emit(self, record: logging.LogRecord) -> None:
        self.rows.append((record.levelno, record.getMessage()))

    def count(self, text: str, level: int = 0) -> int:
        return sum(text in m and lv >= level for lv, m in self.rows)


LOGS = _Logs()


# --- Sessions and the stub bot ----------------------------------------------


class _Sessions:
    """Stands in for the engine's text entry: takes the thread's lock, runs nothing."""

    def __init__(self) -> None:
        self.started: list[SimpleNamespace] = []
        self.hold: dict[str, asyncio.Event] = {}

    async def __call__(self, ctx, text: str) -> None:
        async with _get_channel_lock(ctx.channel_id):
            self.started.append(SimpleNamespace(
                channel=ctx.channel_id, prompt=text, source=ctx.source,
                unattended=usage_brake.is_unattended(ctx), user_id=ctx.user_id,
                user_name=ctx.user_name, is_owner=ctx.is_owner,
                primed=ctx.maybe_prime_briefing is not None))
            if text in self.hold:
                await self.hold[text].wait()

    @property
    def prompts(self) -> list[str]:
        return [s.prompt for s in self.started]


SESSIONS = _Sessions()


class _Messenger:
    def __init__(self) -> None:
        self.sent: list[SimpleNamespace] = []
        self.edits: list[tuple] = []
        self.fail = False

    async def send_text(self, channel_id, text, buttons=None, silent=False, **_kw):
        if self.fail:
            raise RuntimeError("discord is down")
        self.sent.append(SimpleNamespace(channel=str(channel_id), text=text, buttons=buttons))
        return str(5000 + len(self.sent))

    async def edit_text(self, channel_id, message_id, text, **_kw):
        self.edits.append((str(channel_id), message_id, text))

    def to(self, channel) -> list[str]:
        return [m.text for m in self.sent if m.channel == str(channel)]


class _Forums:
    """One repo, its threads, and thread creation for /spawn."""

    def __init__(self, threads: dict[str, ThreadInfo]) -> None:
        self.threads = threads
        self.project = SimpleNamespace(repo_name="Repo", threads=threads)
        self.forum_projects = {"Repo": self.project}
        self._next = 700

    def thread_to_project(self, channel_id):
        info = self.threads.get(str(channel_id))
        return (self.project, info) if info else None

    async def get_or_create_session_thread(self, repo, **_kw):
        self._next += 1
        tid = str(self._next)
        self.threads[tid] = ThreadInfo(thread_id=tid)
        return SimpleNamespace(id=int(tid), guild=None)

    async def wake_repo_if_dormant(self, repo, notify_channel_id=None):
        pass

    def attach_session_callbacks(self, ctx, info, channel_id):
        ctx.maybe_prime_briefing = lambda mode: None

    def persist_ctx_settings(self, ctx):
        pass

    def save_forum_map(self):
        pass


class Bot(thread_ctx.ThreadContextMixin, gate._Bot):
    """The queue's stub bot with the real contexts, spawns and state store."""

    _lobby_channel_id = "999"

    def __init__(self, *threads: str, folder: Path | None = None) -> None:
        threads = threads or ("100", "200")
        gate._Bot.__init__(self, threads=threads, keep_queue=True)
        self.folder = folder or config.USAGE_QUEUE_FILE.parent
        self._store = StateStore(self.folder / "state.json", self.folder / "results")
        self.messenger = _Messenger()
        self._forums = _Forums({
            t: ThreadInfo(thread_id=t, session_id=f"sess-{t}") for t in threads})

    def _buttons_hidden(self, channel_id) -> bool:
        return False

    def get_channel(self, cid: int):
        return self.channels.get(int(cid))

    async def _try_apply_tags_after_run(self, channel_id):
        pass

    async def hold(self, prompt: str, channel: str = "100", source: str = "wave_resume",
                   **extra) -> bool:
        return await self._hold_start(
            {"source": source, "channel_id": channel, "prompt": prompt, **extra},
            "a test start", "This start")

    async def turn(self) -> None:
        await self._fire_due_entries(datetime.now(timezone.utc))
        await settle()

    async def later(self, secs: float) -> None:
        CLOCK.t += secs
        await self.turn()


async def settle() -> None:
    for _ in range(6):
        await gate._settle()


def on_disk() -> list[dict]:
    return gate._qfile_entries()


def fresh(*, usage=spent) -> Path:
    """New empty data files, a forgetful brake, and the usage at *usage*."""
    folder = Path(tempfile.mkdtemp(dir=_TMP))
    config.USAGE_QUEUE_FILE = folder / "usage_queue.json"
    config.DRAIN_QUEUE_FILE = folder / "drain_queue.json"
    config.PENDING_PROMPTS_FILE = folder / "pending_prompts.json"
    pending._by_id.clear()
    pending._by_channel.clear()
    LOGS.rows.clear()
    SESSIONS.started.clear()
    SESSIONS.hold.clear()
    USAGE.offset = timedelta(0)
    CLOCK.t += 100_000
    fleet._last_held_release = float("-inf")
    usage_brake._reset_for_tests()
    usage()
    return folder


# --- The rule ---------------------------------------------------------------


def case_rule() -> None:
    print("\n== the rule ==")
    fresh()
    ub, now = usage_brake, USAGE.now()
    off = now + timedelta(days=1)
    signed_out = acct(None, state=plan_usage.STATE_SIGNED_OUT, label="old")
    expired_high = acct(99.0, state=plan_usage.STATE_EXPIRED, age=7200, label="old")
    err = acct(None, state=plan_usage.STATE_ERROR)
    table = [
        ("no accounts at all", [], 10, None, False, ub.NO_READING),
        ("the only account errored", [err], 10, None, False, ub.NO_READING),
        ("a high figure with an 11 minute old reading", [acct(97.0, age=660)], 10, None,
         False, ub.NO_READING),
        ("a high figure 9 minutes old", [acct(97.0, age=540)], 10, None, True, ub.HOLDING),
        ("an errored fetch that kept a fresh figure",
         [acct(97.0, age=120, state=plan_usage.STATE_ERROR, stale=True)], 10, None,
         True, ub.HOLDING),
        ("only a signed-out account", [signed_out], 10, None, False, ub.NO_READING),
        ("signed out plus one spent account", [signed_out, acct(95.0)], 10, None,
         True, ub.HOLDING),
        ("signed out plus one account with room", [signed_out, acct(40.0)], 10, None,
         False, ub.UNDER_LINE),
        ("an expired account's old high figure plus one with room",
         [expired_high, acct(40.0)], 10, None, False, ub.UNDER_LINE),
        ("two spent accounts", [acct(95.0), acct(92.0, label="b")], 10, None, True, ub.HOLDING),
        ("one spent, one with room", [acct(95.0), acct(50.0, label="b")], 10, None,
         False, ub.UNDER_LINE),
        ("one spent, one errored", [acct(95.0), err], 10, None, False, ub.NO_READING),
        ("just under the line", [acct(89.9)], 10, None, False, ub.UNDER_LINE),
        ("exactly at the line", [acct(90.0)], 10, None, True, ub.HOLDING),
        ("over the full week", [acct(104.0)], 10, None, True, ub.HOLDING),
        ("13 hours before the reset", [acct(95.0, resets_in=13)], 10, None, True, ub.HOLDING),
        ("11 hours before the reset", [acct(95.0, resets_in=11)], 10, None,
         False, ub.LAST_HOURS),
        ("the reset has passed", [acct(95.0, resets_in=-1)], 10, None, False, ub.RESET),
        ("the reset has passed and the reading is old",
         [acct(95.0, resets_in=-1, age=9000)], 10, None, False, ub.RESET),
        ("no reset time", [acct(95.0, resets_in=None)], 10, None, False, ub.NO_READING),
        ("switched off", [acct(95.0)], 10, off, False, ub.OFF),
        ("switched off until a moment that passed", [acct(95.0)], 10,
         now - timedelta(minutes=1), True, ub.HOLDING),
        ("reserve 0", [acct(100.0)], 0, None, False, ub.RESERVE_ZERO),
        ("reserve 30 at 71%", [acct(71.0)], 30, None, True, ub.HOLDING),
    ]
    for label, readings, reserve, until, holding, reason in table:
        d = ub.decide(readings, now, reserve, until)
        check((d.holding, d.reason) == (holding, reason),
              f"{label}: {'holds' if holding else 'open'} ({reason})", d)

    two = ub.decide([acct(95.0, resets_in=100), acct(92.0, resets_in=60, label="b")],
                    now, 10, None)
    check(two.week_pct == 92.0 and abs((two.lifts_at - now).total_seconds() - 48 * 3600) < 5,
          "two spent accounts: it lifts 12 hours before the first of their resets", two)

    config.USAGE_BRAKE_ENABLED = False
    try:
        check(ub.decide([acct(99.0)], now, 10, None).reason == ub.DISABLED,
              "disabled in the settings: open")
    finally:
        config.USAGE_BRAKE_ENABLED = True


async def case_failures_open() -> None:
    print("\n== a failure in the brake is open ==")
    folder = fresh()
    store = StateStore(folder / "state.json", folder / "results")
    USAGE.answer = RuntimeError("endpoint changed")
    check(not (await usage_brake.evaluate(store)).holding, "a failed usage read holds nothing")
    check(await usage_brake.may_start_unattended(store, "x"), "and lets a start go")
    check(not usage_brake.holding_now(store).holding, "also for code that cannot await")
    check(LOGS.count("could not decide, holding nothing", logging.WARNING), "and it is logged")

    spent()
    await usage_brake.evaluate(store)
    check(usage_brake.holding_now(store).holding, "a good read holds again")
    USAGE.answer = [SimpleNamespace(label="odd")]
    check(not (await usage_brake.evaluate(store)).holding, "a reading of an unknown shape is open")

    spent()
    await usage_brake.evaluate(store)
    USAGE.offset = timedelta(minutes=4)
    check(not usage_brake.holding_now(store).holding,
          "an evaluation nobody refreshed for 4 minutes is open")
    USAGE.offset = timedelta(0)

    bot = Bot()
    real = replay_queue.append_brake_entry

    def broken(entry):
        raise OSError("disk full")

    replay_queue.append_brake_entry = broken
    try:
        held = await bot.hold("cannot be saved")
    finally:
        replay_queue.append_brake_entry = real
    check(held is False, "a start that cannot be saved is started, not lost")


async def case_one_time_reset() -> None:
    print("\n== the owner presses the one-time reset ==")
    folder = fresh()
    store = StateStore(folder / "state.json", folder / "results")
    USAGE.answer = [acct(94.0)]
    check((await usage_brake.evaluate(store)).holding, "94%: holding before the reset")

    # Every later read fails, so the old high figure is all there is.
    USAGE.answer = [a._replace(stale=True) if hasattr(a, "_replace") else a for a in USAGE.answer]
    USAGE.offset = timedelta(seconds=config.USAGE_BRAKE_MAX_READING_AGE_SECS - 30)
    check((await usage_brake.evaluate(store)).holding, "an old reading still counts just inside the bound")
    USAGE.offset = timedelta(seconds=config.USAGE_BRAKE_MAX_READING_AGE_SECS + 30)
    d = await usage_brake.evaluate(store)
    check(not d.holding and d.reason == usage_brake.NO_READING,
          "past ten minutes the old high reading holds nothing", d)

    USAGE.offset = timedelta(0)
    usage_brake._reset_for_tests()
    spent()
    await usage_brake.evaluate(store)
    USAGE.answer = [acct(1.0, resets_in=168)]
    check(not (await usage_brake.evaluate(store)).holding, "a fresh low reading opens it at once")


# --- Start points -----------------------------------------------------------


async def case_scheduler() -> None:
    print("\n== schedules and wakes ==")
    folder = fresh()
    store = StateStore(folder / "state.json", folder / "results")
    store.add_repo("Repo", str(folder))
    past = (datetime.now(timezone.utc) - timedelta(minutes=5)).isoformat()
    sched = store.add_schedule("nightly report", interval_secs=3600)
    sched.next_run_at = past
    store.add_wake("look at the build", "100", past)
    ran: list[Instance] = []
    woken: list[tuple] = []
    taps: list[str] = []
    freed: list[str] = []

    async def run(instance, context=None, **_kw):
        ran.append(instance)
        return RunResult(session_id="s", result_text="done")

    async def on_wake(channel_id, prompt, *, owner_started=False):
        woken.append((channel_id, prompt))
        if owner_started:
            taps.append(channel_id)
        return "done"

    async def on_result(*_a):
        pass

    async def usage_slot_free():
        return True

    config.SCHEDULE_START_STAGGER_SECS = 0
    runner = SimpleNamespace(is_draining=False, run=run, usage_slot_free=usage_slot_free,
                             begin_task=lambda _i: None, end_task=lambda _i: None)
    scheduler = Scheduler(store, runner,
                          on_result=on_result, on_wake=on_wake, on_released=freed.append)
    for _ in range(3):
        await scheduler._check_schedules()
        await settle()
    check(not ran and not woken, "a due schedule and a due wake wait")
    check(LOGS.count("Usage brake: holding schedule") == 2, "each is logged once over three checks",
          LOGS.rows)
    check(sum(s.next_run_at == past for s in store.list_schedules()) == 2, "both stay due")
    check("2 schedule(s) or wake(s)" in await usage_brake.status_text(store), "/brake lists them")
    store.add_wake("look at the tests", "200", "2099-01-01T00:00:00+00:00")
    watches.start_now(store, "200")
    await scheduler._check_schedules()
    await settle()
    check(taps == ["200"] and not ran, "a wake the owner starts now is a tap, and is not held", (taps, ran))
    check(not store.one_shot_wakes("200"), "and it is gone once it ran")
    check(not freed, "nobody is told that the brake let go of something", freed)
    woken.clear()
    roomy()
    await scheduler._check_schedules()
    await settle()
    check(len(ran) == 1 and woken == [("100", "look at the build")],
          "both run on the first check after the brake lifts", (ran, woken))
    check(ran and ran[0].unattended, "the scheduled run is marked unattended")
    check(LOGS.count("Usage brake: releasing schedule") == 2, "and each release is logged")
    check(freed == ["100"], "the thread whose wake waited is told once, from there its wave counts",
          freed)
    check(not scheduler._braked, "and the brake is forgotten, or the next one would be told of too",
          scheduler._braked)
    store.add_wake("look at the docs", "300", past)
    await scheduler._check_schedules()
    await settle()
    check(woken[-1][0] == "300" and freed == ["100"], "a wake the brake never held releases nothing",
          (woken, freed))


async def case_cooldown_retry() -> None:
    print("\n== automatic retries ==")
    folder = fresh()
    store = StateStore(folder / "state.json", folder / "results")

    def parked(unattended: bool, session: str) -> Instance:
        inst = store.create_instance(InstanceType.QUERY, "p")
        inst.status, inst.session_id, inst.unattended = InstanceStatus.FAILED, session, unattended
        inst.cooldown_channel_id = "100"
        inst.cooldown_retry_at = (datetime.now(timezone.utc) - timedelta(minutes=1)).isoformat()
        store.update_instance(inst)
        return inst

    wake, typed, step = parked(True, "s1"), parked(False, "s2"), parked(True, "s-reviewer")
    store.set_autopilot_chain("s3", ["plan_check", "build"])
    check(await app._brake_holds_retry(store, step), "no chain waits for the run yet, so it is held")
    store.set_autopilot_chain_status("s3", "paused", reason=LIMIT_WAIT, stopped_run=step.id)
    check(await app._brake_holds_retry(store, wake), "the retry of a wake waits")
    check(not await app._brake_holds_retry(store, typed), "the retry of a typed message goes")
    check(not await app._brake_holds_retry(store, step),
          "the retry a chain waits for goes, also when the run has a session of its own")
    other = parked(True, "s3")
    check(await app._brake_holds_retry(store, other),
          "another unattended run in the chain's session waits, the chain does not wait for it")
    store._instances.pop(other.id)
    old = Instance.from_dict({k: v for k, v in wake.to_dict().items() if k != "unattended"})
    check(old.unattended is False and not await app._brake_holds_retry(store, old),
          "a record from before this field counts as attended")
    check("1 automatic retry" in await usage_brake.status_text(store), "/brake counts only the held one")

    clone = store.clone_instance_for_rerun(
        wake, name_suffix="retry", origin_platform="discord", effort=None, model=None)
    check(clone.unattended is True, "an automatic retry inherits unattended")
    bot = Bot(folder=folder)
    ctx = bot._ctx("100")

    async def thinking(*_a, **_kw):
        return {}

    bot.messenger.send_thinking, bot.messenger.escape = thinking, str
    real, instance_cmds.refuse_if_over_budget = instance_cmds.refuse_if_over_budget, _no
    try:
        new, _ = await instance_cmds._start_retry(ctx, wake)
    finally:
        instance_cmds.refuse_if_over_budget = real
    check(new.unattended is False, "a retry somebody asked for is attended")

    roomy()
    check(not await app._brake_holds_retry(store, wake), "once open, the held retry goes")


async def _no(*_a, **_kw) -> bool:
    return False


async def case_spawn_and_reply() -> None:
    print("\n== spawned children and a parent's reply ==")
    fresh()
    bot = Bot("100")

    async def no_color(*_a, **_kw):
        return None

    thread_ctx.spawn_colors.assign_slot = no_color
    ctx = bot._ctx("100", source="user_message")
    ctx.user_id, ctx.user_name, ctx.is_owner = "7", "guest", False
    result = await ctx.spawn_session(SpawnArgs("Repo", "Child", "child brief"))
    await settle()
    child = result.thread_id
    check(not SESSIONS.started, "a spawned child does not start, though a person wrote the parent's message")
    check(bot._forums.threads[child].parent_thread_id == "100", "its thread exists and knows its parent")
    cards = [m for m in bot.messenger.sent if m.channel == child]
    check(len(cards) == 1 and "on hold" in cards[0].text, "its thread shows one card", cards)
    row = cards[0].buttons[0] if cards and cards[0].buttons else []
    check([b.label for b in row] == ["Run now", "Cancel"], "with Run now and Cancel", row)

    # The guest check belongs to another harness: this is about what is kept.
    bot._guest_access = lambda uid, cid: SimpleNamespace(
        allowed=True, is_owner=False, mode_ceiling=None, bash_policy=None, max_daily_queries=0)
    entry = on_disk()[0]
    check((entry["is_owner"], entry["user_id"], entry["user_name"]) == (False, "7", "guest"),
          "the entry keeps whose session it is", entry)
    roomy()
    await bot.later(STAGGER)
    s = SESSIONS.started[0] if SESSIONS.started else None
    check(s and s.prompt == "child brief" and s.source == "spawn_dispatch" and s.unattended,
          "once open it starts with its own prompt, still unattended", s)
    check(s and s.is_owner is False and s.user_id == "7", "as the guest, not as the owner", s)
    check(s and not s.primed, "without the priming pass, like a direct spawn", s)
    check(on_disk() == [], "and the queue is empty")

    spent()
    owner = bot._ctx("100", source="user_message")
    bot._thread_guest_id = lambda info: None
    await owner.reply_to_child(child, "use option B")
    await settle()
    check("use option B" not in SESSIONS.prompts and len(on_disk()) == 1, "a parent's reply waits")
    roomy()
    await bot.later(STAGGER)
    check(SESSIONS.prompts[-1] == "use option B" and SESSIONS.started[-1].source == "parent_reply",
          "and goes when the brake lifts")

    n = len(SESSIONS.started)
    await owner.spawn_session(SpawnArgs("Repo", "Child 2", "second brief"))
    await settle()
    check(SESSIONS.prompts[n:] == ["second brief"] and on_disk() == [],
          "with the brake open a spawn starts at once, as before")


async def case_chain_start() -> None:
    print("\n== a chain asked for by an unattended turn ==")

    class _Store(cb._ChainStore):
        def __init__(self) -> None:
            super().__init__()
            self.platform: dict = {}
            self.instances: dict = {}

        def get_platform_state(self, key):
            return self.platform.get(key, {})

        def set_platform_state(self, key, data, *, persist=True):
            self.platform[key] = data

        def get_instance(self, iid):
            return self.instances.get(iid)

        def list_instances(self, all_=False):
            return list(self.instances.values())

        def list_schedules(self):
            return []

    def env(unattended: bool):
        store = _Store()
        ctx, msgr, src = cb._chain_env("100", store)
        src.unattended, src.repo_name = unattended, "bot"
        store.instances[src.id] = src
        runs = cb._FakeChains(store)
        workflows.on_conversational_chain = runs
        return store, ctx, msgr, src, runs

    async def ask(ctx, src, plan) -> None:
        await usage_brake.evaluate(ctx.store)
        await chain_mod._handle_chain_directive(ctx, cb._chain_text(plan), src)
        await cb._settle()
        await settle()

    fresh()
    store, ctx, _msgr, src, runs = env(unattended=False)
    await ask(ctx, src, "PLAN TYPED")
    check([c[0] for c in runs.calls] == ["ship"] and not on_disk(),
          "a chain from a typed turn starts while holding", runs.calls)

    fresh()
    store, ctx, _msgr, src, runs = env(unattended=True)
    await ask(ctx, src, "PLAN ONE")
    check(not runs.calls and [e["plan_body"].strip() for e in on_disk()] == ["PLAN ONE"],
          "a chain from a wake waits, with its plan", (runs.calls, on_disk()))
    await ask(ctx, src, "PLAN TWO")
    check([e["plan_body"].strip() for e in on_disk()] == ["PLAN TWO"], "a newer plan replaces the held one")

    held = on_disk()[0]
    roomy()
    await usage_brake.evaluate(store)
    await chain_mod.release_held_chain(ctx, held)
    await settle()
    check(len(runs.calls) == 1 and "PLAN TWO" in str(runs.calls[0]), "the release starts it once", runs.calls)

    runs.calls.clear()
    build = SimpleNamespace(
        id="t-9", session_id=held["session_id"], origin=InstanceOrigin.BUILD,
        created_at=(datetime.now(timezone.utc) + timedelta(seconds=5)).isoformat())
    store.instances["t-9"] = build
    store.chain = store.meta = None
    await chain_mod.release_held_chain(ctx, held)
    await settle()
    check(not runs.calls, "a held chain is dropped when the session was built since")
    del store.instances["t-9"], store.instances[src.id]
    await chain_mod.release_held_chain(ctx, held)
    await settle()
    check(not runs.calls, "and when the turn that asked for it is gone")

    # Through the queue: the releaser takes chain entries to the /chain drain.
    folder = fresh()
    bot = Bot("100", folder=folder)
    got: list[dict] = []
    real = chain_mod.release_held_chain

    async def record(ctx, entry):
        got.append(entry)

    chain_mod.release_held_chain = record
    try:
        await usage_brake.evaluate(bot._store)
        usage_brake.hold_entry(bot._store, {
            "type": "chain", "session_id": "sess-100", "source_id": "q-1", "preset": "ship",
            "plan_body": "P", "channel_id": "100"}, "a chain")
        await bot.later(STAGGER)
        check(not got, "a held chain stays in the queue while holding")
        qid = on_disk()[0]["qid"]
        await interactions._handle_usage_action(
            bot, gate._Interaction(gate._Msg(1, "card", object())), "usage_run", qid)
        await settle()
        check([e["qid"] for e in got] == [qid] and on_disk() == [], "Run now starts a held chain")
    finally:
        chain_mod.release_held_chain = real


# Read before any case replaces it.
_REAL_CHAIN_STEP_FILES = ("workflows.py", "chain_runner.py", "steps.py", "step_spawn.py",
                          "release_steps.py", "lifecycle.py")


async def case_fleet() -> None:
    print("\n== checks after a deploy ==")

    def bot_with(*repos: str):
        bot = fs.make_bot()
        bot._queue_may_release = lambda: True
        bot._lobby_channel_id = "999"
        targets = {}
        for i, repo in enumerate(repos):
            targets[repo] = [fs.make_target(f"{10 + i}", repo)]
            fleet.add_pending_verify(bot._store, repo, "999", targets[repo], "deploy")
        fs.patch_collect([t for ts in targets.values() for t in ts])
        return bot, targets

    async def tick(bot) -> None:
        await autonomy.brake_tick(bot._store, bot)
        await asyncio.sleep(0.05)

    fresh()
    bot, _ = bot_with("alpha", "beta")
    n = await fleet.drain_pending_verify(bot)
    await asyncio.sleep(0.05)
    sets = fleet._get_pending(bot._store)
    check(n == 0 and not bot.replay_calls and all(e.get("held") for e in sets.values()) and len(sets) == 2,
          "while holding, both sets stay and are flagged", sets)
    check(LOGS.count("post-deploy check(s) of") == 2, "each is logged")
    await tick(bot)
    check(not bot.replay_calls, "the minute tick sends nothing while holding")

    saved = json.loads(json.dumps(bot._store._ps))
    usage_brake._reset_for_tests()
    bot, _ = bot_with()
    bot._store._ps = saved
    fs.patch_collect([fs.make_target("10", "alpha"), fs.make_target("11", "beta")])
    check(sum(bool(e.get("held")) for e in fleet._get_pending(bot._store).values()) == 2,
          "a restart keeps the flagged sets")
    roomy()
    await tick(bot)
    check(len(bot.replay_calls) == 1, "once open, the next tick sends one repo's checks", bot.replay_calls)
    check(bot.replay_calls and bot.replay_calls[0][2] == "fleet_verify", "as an unattended turn")
    await tick(bot)
    check(len(bot.replay_calls) == 1, "the second repo waits for the stagger")
    CLOCK.t += STAGGER
    await tick(bot)
    check(len(bot.replay_calls) == 2 and not fleet._get_pending(bot._store), "and goes after it")

    fresh(usage=roomy)
    bot, _ = bot_with("alpha")
    await tick(bot)
    check(not bot.replay_calls and "alpha" in fleet._get_pending(bot._store),
          "a set without the flag is never sent by the tick: its deploy may still run")

    fresh()
    bot, targets = bot_with("alpha")
    await fleet.drain_pending_verify(bot, "alpha")
    fleet.add_pending_verify(bot._store, "alpha", "999", targets["alpha"], "deploy")
    check(not fleet._get_pending(bot._store)["alpha"].get("held"), "a new ship to the repo clears the flag")
    roomy()
    await tick(bot)
    check(not bot.replay_calls, "so the tick cannot send it before that deploy is done")

    fresh()
    bot, _ = bot_with("alpha")
    bot._queue_may_release = lambda: False
    fleet._get_pending(bot._store)
    await fleet.drain_pending_verify(bot)
    roomy()
    await tick(bot)
    check(not bot.replay_calls and "alpha" in fleet._get_pending(bot._store),
          "nothing goes out while the bot drains for a restart")


async def case_ship_sweep() -> None:
    print("\n== the ship sweep ==")
    fresh()
    bot = fs.make_bot()
    target = fs.make_target("10", "alpha")
    old = (datetime.now(timezone.utc) - timedelta(days=1)).isoformat()
    target.inst.finished_at = target.inst.created_at = old
    repo = Path(tempfile.mkdtemp(dir=_TMP))
    (repo / ".claude").mkdir()
    (repo / ".claude" / "workflow.json").write_text('{"autonomy": "ship"}')
    target.inst.repo_path = str(repo)
    bot._store.get_scheduled_merge_by_session = lambda sid: None
    shipped: list = []

    async def ship(bot_, origin, ids, *a, **kw):
        shipped.append(list(ids))

    async def collect(*_a, **_kw):
        return [target]

    keep = (fleet.collect_ship_targets, fleet.run_fleet_ship, autonomy.instance_confined)
    fleet.collect_ship_targets, fleet.run_fleet_ship = collect, ship
    autonomy.instance_confined = lambda *a, **kw: False
    bot._lobby_channel_id = "999"
    try:
        await autonomy.ship_sweep(bot._store, bot)
        await settle()
        check(not shipped, "a due sweep waits")
        roomy()
        await autonomy.ship_sweep(bot._store, bot)
        await settle()
        check(len(shipped) == 1, "the next sweep after the brake lifts ships the same work", shipped)
    finally:
        fleet.collect_ship_targets, fleet.run_fleet_ship, autonomy.instance_confined = keep


async def case_auto_fix() -> None:
    print("\n== auto-fix ==")
    fresh()

    class _Store(af._Store):
        platform: dict = {}

        def get_platform_state(self, key):
            return self.platform.get(key, {})

        def set_platform_state(self, key, data, *, persist=True):
            self.platform[key] = data

    store = _Store([af._inst("q-1", "2026-10-01T10:00:00+00:00", "m")])
    bot = af._Bot(store)
    bot.messenger, bot._lobby_channel_id = _Messenger(), "999"
    chained: list = []

    async def autopilot(ctx, iid, *a, **kw):
        chained.append(iid)

    real, workflows.on_autopilot = workflows.on_autopilot, autopilot
    real_ctx = af._Ctx
    af._Ctx = lambda: SimpleNamespace(
        messenger=af._Messenger(), is_owner=False, channel_id="555", source="auto_fix",
        runner=SimpleNamespace(is_draining=False, holds=lambda *_a: False),
        owner_started=False, started_by_person=False, user_id=None, user_name=None, maybe_prime_briefing=None)
    try:
        await auto_fix.spawn_fix_session(bot, "alpha", "deploy", "fix it")
        check(not SESSIONS.started and store.state.attempt == 0,
              "no fix session starts, and the attempt is not used up", store.state)
        check(any("no auto-fix session started" in t for t in bot.messenger.to("999")),
              "The Ark says so", bot.messenger.sent)
        check(LOGS.count("Usage brake: skipped the deploy auto-fix for alpha") == 1, "the log says so")
        roomy()
        await auto_fix.spawn_fix_session(bot, "alpha", "deploy", "fix it")
        check(SESSIONS.prompts and "fix it" in SESSIONS.prompts[0] and chained == ["q-1"],
              "the next failure after it lifts gets its session", (SESSIONS.prompts, chained))
    finally:
        workflows.on_autopilot, af._Ctx = real, real_ctx


async def case_idle_judge() -> None:
    print("\n== the idle judge and its repair ==")
    folder = fresh()
    bot = Bot("100", folder=folder)
    bot._store.add_repo("Repo", str(folder))
    judged: list = []

    async def judge_thread(ctx, *, start_repair, **_kw):
        judged.append(ctx.channel_id)
        await start_repair("repair this")

    keep = judge.enabled_for, judge.judge_idle_thread
    judge.enabled_for, judge.judge_idle_thread = (lambda *a, **kw: True), judge_thread

    async def go() -> None:
        idle._start_idle_judge(bot, "100")
        await asyncio.gather(*list(idle._idle_judge_tasks))
        await settle()

    try:
        await go()
        check(not judged and not SESSIONS.started, "this idle round is skipped")
        roomy()
        await go()
        check(judged == ["100"], "the next idle round looks at the same thread")
        check([(s.source, s.unattended) for s in SESSIONS.started] == [("judge_repair", True)],
              "its repair is an unattended turn", SESSIONS.started)
    finally:
        judge.enabled_for, judge.judge_idle_thread = keep


async def case_prompt_review() -> None:
    print("\n== the weekly prompt review ==")
    folder = fresh()
    bot = Bot("100", folder=folder)
    ran: list = []

    async def review(*_a, **_kw):
        ran.append(1)

    keep = (config.PROMPT_REVIEW_ENABLED, config.EVAL_ENABLED,
            prompt_review.pr.should_run_now, prompt_review.run_review)
    config.PROMPT_REVIEW_ENABLED = config.EVAL_ENABLED = True
    prompt_review.pr.should_run_now = lambda *a, **kw: True
    prompt_review.run_review = review
    try:
        prompt_review._save_state(bot, lambda st: st.__setitem__(
            prompt_review._STATE_LAST_RUN, _ago(days=8)))
        before = dict(prompt_review._state(bot))
        await prompt_review.maybe_run_weekly(bot)
        await settle()
        check(not ran and prompt_review._state(bot) == before,
              "a due review waits and is not stamped as done")
        roomy()
        await prompt_review.maybe_run_weekly(bot)
        await settle()
        check(ran == [1], "it runs once the brake lifts")
    finally:
        (config.PROMPT_REVIEW_ENABLED, config.EVAL_ENABLED,
         prompt_review.pr.should_run_now, prompt_review.run_review) = keep


# --- The queue --------------------------------------------------------------


async def case_queue() -> None:
    print("\n== the queue: order, stagger, restart ==")
    folder = fresh()
    bot = Bot("100", "200", "300", folder=folder)
    for prompt, channel in (("a", "100"), ("b", "200"), ("c", "100")):
        check(await bot.hold(prompt, channel), f"start {prompt} is held")
    await bot.later(STAGGER * 10)
    check(not SESSIONS.started and len(on_disk()) == 3, "nothing leaves while holding")
    check(await bot._usage_queue_has_release(datetime.now(timezone.utc) + timedelta(days=9)) is False,
          "however long it waits, its time never promotes it")
    check("3 session start(s): <#100>, <#200>" in await usage_brake.status_text(bot._store),
          "/brake shows what waits and where")

    # A restart: new process, same files.
    usage_brake._reset_for_tests()
    bot = Bot("100", "200", "300", folder=folder)
    await bot._usage_queue_startup_drain()
    await settle()
    check(not SESSIONS.started and len(on_disk()) == 3, "a restart keeps all three and starts none")

    # A typed message in a thread with a held entry just runs.
    await SESSIONS(bot._ctx("100", source="user_message"), "typed")
    check(SESSIONS.prompts == ["typed"], "a typed message passes the held one in its thread")
    gate._write_q(on_disk() + [gate._entry("u1", ch="300", prompt="queued by the owner")])
    await bot.later(STAGGER)
    check(SESSIONS.prompts[-1] == "queued by the owner",
          "a message the usage gate queued is released past them", SESSIONS.prompts)

    SESSIONS.started.clear()
    roomy()
    bot._runner.free = False
    await bot.later(STAGGER)
    check(not SESSIONS.started, "open but no free slot: nothing goes")
    bot._runner.free = True
    bot._runner.is_draining = True
    await bot.later(STAGGER)
    check(not SESSIONS.started and len(on_disk()) == 3, "nor while the bot drains for a restart")
    bot._runner.is_draining = False

    SESSIONS.hold["a"] = asyncio.Event()
    await bot.later(STAGGER)
    check(SESSIONS.prompts == ["a"], "open: the oldest goes first", SESSIONS.prompts)
    await bot.turn()
    check(SESSIONS.prompts == ["a"], "one release per stagger")
    await bot.later(STAGGER)
    check(SESSIONS.prompts == ["a", "b"], "then the next")
    await bot.later(STAGGER)
    check(SESSIONS.prompts == ["a", "b"], "a start for a busy thread waits for it")
    SESSIONS.hold["a"].set()
    await settle()
    await bot.later(STAGGER)
    check(SESSIONS.prompts == ["a", "b", "c"] and on_disk() == [], "and goes when the thread is free")
    check(all(s.unattended for s in SESSIONS.started), "each is still an unattended turn")
    check(LOGS.count("Brake queue: releasing") == 3, "each release is logged")

    # Release and hold can alternate: what is left waits again.
    folder = fresh()
    bot = Bot("100", "200", folder=folder)
    await bot.hold("x", "100")
    await bot.hold("y", "200")
    roomy()
    await bot.later(STAGGER)
    spent()
    await bot.later(STAGGER)
    check(SESSIONS.prompts == ["x"] and len(on_disk()) == 1, "a brake that closes again keeps the rest")


async def case_run_now_and_cancel() -> None:
    print("\n== Run now and Cancel ==")
    folder = fresh()
    bot = Bot("100", folder=folder)
    await bot.hold("held", "100")
    qid = on_disk()[0]["qid"]
    msg = gate._Msg(1, "card", object())

    bot._runner.is_draining = True
    it = gate._Interaction(msg)
    await interactions._handle_usage_action(bot, it, "usage_run", qid)
    check(len(on_disk()) == 1 and it.followups and "restart" in it.followups[0][0],
          "during a restart Run now keeps the entry and says why", it.followups)
    bot._runner.is_draining = False

    await interactions._handle_usage_action(bot, gate._Interaction(msg), "usage_run", qid)
    await settle()
    check(SESSIONS.prompts == ["held"] and on_disk() == [], "Run now starts it while the brake holds")
    check(SESSIONS.started and SESSIONS.started[0].unattended is False, "and it counts as attended now")
    check((await usage_brake.evaluate(bot._store)).holding, "the brake itself stays on")
    it = gate._Interaction(msg)
    await interactions._handle_usage_action(bot, it, "usage_run", qid)
    await settle()
    check(len(SESSIONS.started) == 1, "a second tap does not start it twice")

    await bot.hold("unwanted", "100")
    await interactions._handle_usage_action(
        bot, gate._Interaction(msg), "usage_cancel", on_disk()[0]["qid"])
    roomy()
    await bot.later(STAGGER)
    check(SESSIONS.prompts == ["held"] and on_disk() == [], "Cancel drops it for good")


async def case_never_held() -> None:
    print("\n== never held ==")
    folder = fresh()
    bot = Bot("100", folder=folder)
    for source in ("user_message", "choice_tap", "callback_resume", "replay", "system"):
        check(await bot._replay_to_thread("100", source, source=source), f"{source} runs")
    await settle()
    check(len(SESSIONS.started) == 5 and not any(s.unattended for s in SESSIONS.started)
          and on_disk() == [], "typed messages, taps and replays start while holding, attended",
          SESSIONS.started)

    # The brake is asked at the start points only. The paths below would hold a
    # typed message, a chain step or a running chain if they asked it.
    allowed = {
        "app.py", "autonomy.py", "scheduler.py", "engine/usage_brake.py", "engine/auto_fix.py",
        "engine/commands.py", "engine/query.py", "engine/settings_cmds.py",
        "engine/directives/chain.py", "discord/fleet.py", "discord/idle.py",
        "discord/prompt_review.py", "discord/usage_gate.py",
        # These only tell that it holds, and never decide a start.
        "app_server/capture.py", "engine/still_to_come.py", "engine/notices.py",
        # And these show it, and one sets it.
        "discord/app_settings.py", "discord/app_schedules.py",
    }
    users = {str(p.relative_to(ROOT / "bot")) for p in (ROOT / "bot").rglob("*.py")
             if re.search(r"\busage_brake\b", p.read_text(encoding="utf-8"))
             and re.search(r"usage_brake\.\w+\(|import .*usage_brake", p.read_text(encoding="utf-8"))}
    check(users <= allowed, "no other module asks the brake", users - allowed)
    for name in _REAL_CHAIN_STEP_FILES:
        check("usage_brake" not in (ROOT / "bot/engine" / name).read_text(encoding="utf-8"),
              f"chain steps never meet it ({name})")
    runner = "".join(p.read_text(encoding="utf-8")
                     for p in (ROOT / "bot/claude").rglob("*.py") if p.name != "types.py")
    check("usage_brake" not in runner and "USAGE_BRAKE" not in runner,
          "the runner, its admission and the concurrency limit do not know it")
    query = (ROOT / "bot/engine/query.py").read_text(encoding="utf-8")
    check(set(re.findall(r"usage_brake\.(\w+)", query)) == {"is_unattended"},
          "the typed-message path only records who waits for the turn")


async def case_concurrency() -> None:
    print("\n== how many sessions run at once ==")
    from bot.claude.runner import ClaudeRunner
    folder = fresh()
    store = StateStore(folder / "state.json", folder / "results")
    runner = ClaudeRunner()
    before = runner._semaphore._value
    check((await usage_brake.evaluate(store)).holding, "the brake holds")
    check(runner._semaphore._value == before == config.MAX_CONCURRENT and await runner.usage_slot_free(),
          "the limit is the same and a slot is still free", before)


# --- Spawn waves ------------------------------------------------------------


def _ago(**kw) -> str:
    return (datetime.now(timezone.utc) - timedelta(**kw)).isoformat()


def _wave(waited: dict, **parent):
    """A parent whose wave has one child that is done and one the brake holds."""
    threads = {
        "10": oj.FakeThreadInfo("10", "s-parent", "parent"),
        "11": oj.FakeThreadInfo("11", "s-done", "done child", "10"),
        "12": oj.FakeThreadInfo("12", None, "held child", "10"),
    }
    started = _ago(**waited)
    insts = [
        oj._inst("q-1", "s-parent", InstanceStatus.COMPLETED, children=["11", "12"],
                 created=started, **parent),
        oj._inst("q-2", "s-done", InstanceStatus.COMPLETED, created=started),
    ]
    insts[0].finished_at = insts[1].finished_at = started
    return oj.FakeBot(threads, insts), threads, insts


def _hold_child(tid: str = "12") -> None:
    replay_queue.append_brake_entry(
        {"source": "spawn_dispatch", "channel_id": tid, "prompt": "brief"})


async def case_waves() -> None:
    print("\n== a wave with a held child ==")
    for waited in ({"minutes": 50}, {"hours": 7}, {"hours": 13}, {"days": 4}):
        fresh()
        bot, threads, insts = _wave(waited)
        _hold_child()
        state = orch._child_state(bot, "12")
        await orch.sweep_stale_waves(bot)
        await oj._drain()
        check(state.state == "held" and not state.settled and not insts[0].spawn_wave_released
              and not bot.messenger.posts and not bot.resumes,
              f"held for {waited}: not dead, not timed out, not closed",
              (state, bot.messenger.posts))

    fresh()
    bot, threads, insts = _wave({"minutes": 50})
    await orch.sweep_stale_waves(bot)
    await oj._drain()
    check(insts[0].spawn_wave_released, "without the brake the same wave does time out")

    # Clocks count from the release, stamped by the real queue release.
    folder = fresh()
    qbot = Bot("10", "12", folder=folder)
    await qbot.hold("brief", "12", source="spawn_dispatch")
    roomy()
    await qbot.later(STAGGER)
    stamp = qbot._forums.threads["12"].brake_released_at
    check(stamp and abs(real_time.time() - stamp) < 60, "the queue notes when it let the child go", stamp)

    # A usage limit made its message wait, which is no lateness either. A restart is over
    # in minutes, and a stamp for one would begin every wave's clocks again.
    due = {"qid": "q1", "type": "text", "status": "queued", "channel_id": "12", "prompt": "brief",
           "run_at": datetime.now(timezone.utc).isoformat()}
    for lane, stamped in (({}, True), ({"lane": "drain"}, False)):
        qbot = Bot("10", "12", folder=folder)
        replay_queue.write_queue([{**due, **lane}])
        await qbot.later(STAGGER)
        stamp = qbot._forums.threads["12"].brake_released_at
        check(not on_disk() and bool(stamp) == stamped,
              f"a message that waited for {'a limit' if stamped else 'a restart'}: "
              f"{'noted' if stamped else 'not noted'}", (on_disk(), stamp))

    # Through the real forum map and the real state file, as a restart reads them.
    forums = ForumManager(None, qbot._store, 1)
    forums._forum_projects["Repo"] = ForumProject(
        repo_name="Repo", forum_channel_id="5",
        threads={"12": ThreadInfo(thread_id="12", parent_thread_id="10")})
    forums.save_forum_map()
    qbot._forums = forums
    for field in ("brake_released_at", "held_cancelled_at"):
        check(qbot._stamp_brake_time("12", field) == "10", f"{field}: the parent is named")
        after = ForumManager(None, StateStore(folder / "state.json", folder / "results"), 1)
        after.load_forum_map()
        info = after.thread_to_project("12")[1]
        check(getattr(info, field) and getattr(info, field) == getattr(
            forums.thread_to_project("12")[1], field), f"{field} survives a restart")

    def broken(**_kw):
        raise RuntimeError("disk")
    forums.save_forum_map = broken
    check(qbot._stamp_brake_time("12", "brake_released_at") == "10",
          "a note that cannot be saved does not stop the start")

    bot, threads, insts = _wave({"hours": 13})
    threads["12"].brake_released_at = real_time.time() - 5 * 60
    await orch.sweep_stale_waves(bot)
    await oj._drain()
    check(not insts[0].spawn_wave_released, "let go 5 minutes ago after 13 hours: it gets its full time")
    threads["12"].brake_released_at = real_time.time() - 60 * 60
    await orch.sweep_stale_waves(bot)
    await oj._drain()
    check(insts[0].spawn_wave_released, "let go an hour ago and never heard of: now it times out")

    # Held, let go, and done: the wave closes with both, as always.
    fresh()
    bot, threads, insts = _wave({"hours": 7})
    _hold_child()
    await orch.post_parent_callback(bot, "11", "COMPLETED", "done")
    await oj._drain()
    check(not insts[0].spawn_wave_released, "the other child's report does not close the wave")
    replay_queue.write_queue([])
    threads["12"].session_id, threads["12"].brake_released_at = "s-late", real_time.time() - 60
    bot._store.put(oj._inst("q-3", "s-late", InstanceStatus.COMPLETED, created=_ago(minutes=1)))
    await orch.post_parent_callback(bot, "12", "COMPLETED", "done")
    await oj._drain()
    check(insts[0].spawn_wave_released and len(bot.resumes) == 1 and bot.resumes[0][2] == "wave_resume",
          "the held child's report does, and wakes the parent once", bot.resumes)

    # Cancel, through the real button.
    folder = fresh()
    bot, threads, insts = _wave({"minutes": 10})
    qbot = Bot("10", "12", folder=folder)
    qbot._forums = bot._forums
    bot._usage_queue_remove = qbot._usage_queue_remove
    bot._stamp_brake_time = qbot._stamp_brake_time
    _hold_child()
    await interactions._handle_usage_action(
        bot, gate._Interaction(gate._Msg(1, "card", object())), "usage_cancel", on_disk()[0]["qid"])
    await settle()
    await oj._drain()
    check(orch._child_state(bot, "12").state == "killed", "a cancelled child counts as killed")
    check(insts[0].spawn_wave_released and len(bot.resumes) == 1, "and its wave closes at once")

    # The parent's own next turn is unattended too.
    folder = fresh()
    bot, threads, insts = _wave({"minutes": 10})
    threads["12"].held_cancelled_at = real_time.time()
    bot._hold_start = ClaudeBot._hold_start.__get__(bot)
    await orch.evaluate_wave_now(bot, "10")
    await settle()
    await oj._drain()
    check(not bot.resumes and [e["source"] for e in on_disk()] == ["wave_resume"],
          "while holding, the parent's automatic next turn waits in the queue", on_disk())
    check(any("on hold" in p.text for p in bot.messenger.posts if p.channel == "10"),
          "and its thread says so", bot.messenger.posts)


def case_pruning() -> None:
    print("\n== a parent on hold is not forgotten ==")
    folder = fresh()
    store = StateStore(folder / "state.json", folder / "results")
    parent = store.create_instance(InstanceType.QUERY, "p")
    other = store.create_instance(InstanceType.QUERY, "p")
    for inst in (parent, other):
        inst.status, inst.created_at = InstanceStatus.COMPLETED, _ago(days=30)
        inst.finished_at = inst.created_at
    parent.session_id = "s-parent"
    parent.spawn_dispatched_thread_ids, parent.spawn_wave_sealed = ["12"], True
    store.update_instance(parent)
    store.update_instance(other)
    _hold_child()
    store.archive_old()
    check(store.get_instance(other.id) is None, "an ordinary old turn is pruned")
    check(store.get_instance(parent.id) is not None, "a parent whose child is on hold is kept")


# --- Notices and /brake -----------------------------------------------------


async def case_notices() -> None:
    print("\n== the two notices ==")
    folder = fresh()
    bot = Bot("100", folder=folder)

    async def tick(b) -> None:
        await autonomy.brake_tick(b._store, b)

    bot.messenger.fail = True
    await tick(bot)
    bot.messenger.fail = False
    for _ in range(3):
        await tick(bot)
    posts = bot.messenger.to("999")
    check(len(posts) == 1 and "Weekly brake on" in posts[0] and "93%" in posts[0]
          and "/brake off" in posts[0], "one start notice over four ticks, one of which could not post", posts)
    check(LOGS.count("Usage brake: hold starts, weekly at 93%, reserve 10%, lifts") == 1,
          "one log line with the percentage, the reserve and the lift time")

    bot._store.save()
    usage_brake._reset_for_tests()
    again = Bot("100", folder=folder)
    await tick(again)
    check(again.messenger.sent == [], "a restart does not repeat it", again.messenger.sent)
    USAGE.answer = [acct(1.0, resets_in=168)]
    for _ in range(3):
        await tick(again)
    posts = again.messenger.to("999")
    check(len(posts) == 1 and "Weekly brake off" in posts[0] and "the weekly limit was reset" in posts[0],
          "one end notice that names the reset", posts)
    check(LOGS.count("Usage brake: hold ends (") == 1, "one log line for the end")
    again._store.save()
    third = Bot("100", folder=folder)
    await tick(third)
    check(third.messenger.sent == [], "and a restart after it repeats nothing")

    for answer, words in (
        ([acct(95.0, resets_in=11)], "what is left may be used"),
        ([acct(80.0)], "back under the line, at 80%"),
        ([acct(95.0, age=900)], "could not be read"),
    ):
        fresh()
        b = Bot("100")
        await tick(b)
        USAGE.answer = answer
        await tick(b)
        check(words in b.messenger.to("999")[-1], f"end reason: {words}", b.messenger.to("999"))


async def case_command() -> None:
    print("\n== /brake ==")
    folder = fresh()
    bot = Bot("100", folder=folder)

    async def brake(text: str = "") -> str:
        await commands.on_brake(bot._ctx("100", source="user_message"), text)
        return bot.messenger.sent[-1].text

    out = await brake()
    check("Holding" in out and "93% used" in out and "last 10%" in out and "Waiting:** nothing" in out,
          "no argument: holding or not, the figure, the reserve and what waits", out)
    await bot.hold("held", "100")

    reset = USAGE.answer[0].week_resets_at
    out = await brake("off")
    check(f"<t:{int(reset.timestamp())}:f>" in out, "off names the weekly reset", out)
    check(not (await usage_brake.evaluate(bot._store)).holding, "and it is off at once, without a restart")
    await bot.later(STAGGER)
    check(SESSIONS.prompts == ["held"], "what waited goes")
    bot._store.save()
    usage_brake._reset_for_tests()
    bot2 = Bot("100", folder=folder)
    check((await usage_brake.evaluate(bot2._store)).reason == usage_brake.OFF, "off survives a restart")
    USAGE.offset = timedelta(hours=73)
    USAGE.answer = [acct(95.0)]
    check((await usage_brake.evaluate(bot2._store)).holding, "after the weekly reset it is on again by itself")

    fresh()
    bot = Bot("100")
    await brake("off")
    await brake("on")
    check((await usage_brake.evaluate(bot._store)).holding, "on ends an off early")
    await brake("20")
    await brake("off")
    await brake("on")
    check(usage_brake.reserve_pct(bot._store) == 20, "off and on keep the reserve that was set")
    await brake("5")
    check(not (await usage_brake.evaluate(bot._store)).holding, "a reserve of 5 opens it at 93%")
    await brake("10")
    check((await usage_brake.evaluate(bot._store)).holding, "10 holds again")
    await brake("0")
    check((await usage_brake.evaluate(bot._store)).reason == usage_brake.RESERVE_ZERO, "0 disables it")
    for bad in ("51", "-1", "ten", "10 20"):
        check((await brake(bad)).startswith("Usage: /brake"), f"{bad!r} is refused")
    check(usage_brake.reserve_pct(bot._store) == 0, "and changes nothing")

    fresh()
    bot = Bot("100")
    USAGE.answer = RuntimeError("no usage")
    until = await usage_brake.switch_off(bot._store)
    check(abs((until - USAGE.now()).total_seconds() - 7 * 86400) < 60, "no known reset: off for seven days", until)
    check(usage_brake.off_is_a_guess(bot._store), "and that end is known to be a guess")
    usage_brake._save(bot._store, off_until=until.timestamp() + 60)
    check(not usage_brake.off_is_a_guess(bot._store), "an end that an older version sets after it is not")

    slash = (ROOT / "bot/discord/slash_commands.py").read_text(encoding="utf-8")
    block = slash[slash.index('name="brake"'):][:900]
    check("owner" in block.lower(), "the slash command asks for the owner", block)


# --- Who waits for a turn ---------------------------------------------------

# Every other literal source=: a person waits for it, or it says nothing alone.
_ATTENDED = set(HUMAN_SOURCES) | {
    "system", "replay", "callback_resume", "prompt_review_approve", "quick_task",
    "secret_allow", "fleet", "peer",
}
# No turn is started by the label itself: the check sits at the work's own start
# point, or a retry inherits from its first run.
_CHECKED_ELSEWHERE = {"cooldown", "judge", "prompt_review", "autonomy"}
# source= arguments that have nothing to do with a turn.
_NOT_A_TURN = {"join", "reconcile", "manual", "file", "auto"}


def case_sources() -> None:
    print("\n== every source is classified ==")
    found: dict[str, set[str]] = {}
    for path in (ROOT / "bot").rglob("*.py"):
        text = path.read_text(encoding="utf-8")
        for m in re.finditer(r"""\bsource\s*=\s*["']([a-z_]+)["']|["']source["']:\s*["']([a-z_]+)["']""", text):
            found.setdefault(m.group(1) or m.group(2), set()).add(path.name)
    known = UNATTENDED_SOURCES | _ATTENDED | _CHECKED_ELSEWHERE | _NOT_A_TURN
    unknown = {s: f for s, f in found.items() if s not in known}
    check(not unknown, "no source= in bot/ is missing from the lists here", unknown)
    check(UNATTENDED_SOURCES <= set(found), "every unattended source is really used",
          UNATTENDED_SOURCES - set(found))
    check(not UNATTENDED_SOURCES & (_ATTENDED | _CHECKED_ELSEWHERE), "none is on two lists")
    ctx = RequestContext(messenger=None, channel_id="1", platform="discord", store=None, runner=None)
    check(not usage_brake.is_unattended(ctx), "a context that says nothing is attended")
    ctx.source = "wake"
    check(usage_brake.is_unattended(ctx), "a wake is unattended")
    ctx.owner_started = True
    check(not usage_brake.is_unattended(ctx), "unless the owner tapped Run now on it")


# --- Main -------------------------------------------------------------------


def _stamp(path) -> tuple | None:
    try:
        s = Path(path).stat()
        return s.st_mtime_ns, s.st_size
    except OSError:
        return None


async def main() -> int:
    before = {k: _stamp(v) for k, v in _LIVE.items() if "state" not in str(v)}
    config.USAGE_BRAKE_ENABLED = True
    config.USAGE_BRAKE_RESERVE_PCT = 10
    config.USAGE_BRAKE_RELEASE_HOURS = 12
    config.USAGE_BRAKE_MAX_READING_AGE_SECS = 600
    config.USAGE_PACE_ENABLED = False
    config.ORCH_AUTO_RESUME = True
    plan_usage.get_plan_usage = USAGE.get
    usage_brake._now = USAGE.now
    usage_gate.time = fleet.time = CLOCK
    commands.on_text = SESSIONS
    chain_mod.prior_art.collect = lambda repo_path, plan_text, **kw: ""
    logger = logging.getLogger("bot")
    logger.addHandler(LOGS)
    logger.setLevel(logging.INFO)
    try:
        case_rule()
        await case_failures_open()
        await case_one_time_reset()
        await case_scheduler()
        await case_cooldown_retry()
        await case_spawn_and_reply()
        await case_chain_start()
        await case_fleet()
        await case_ship_sweep()
        await case_auto_fix()
        await case_idle_judge()
        await case_prompt_review()
        await case_queue()
        await case_run_now_and_cancel()
        await case_never_held()
        await case_concurrency()
        await case_waves()
        case_pruning()
        await case_notices()
        await case_command()
        case_sources()
        print("\n== nothing real was touched ==")
        check({k: _stamp(v) for k, v in _LIVE.items() if k in before} == before,
              "the bot's own queue files are as they were")
    finally:
        logger.removeHandler(LOGS)
        shutil.rmtree(_TMP, ignore_errors=True)
    print(f"\n{'FAILED: ' + str(len(_failures)) if _failures else 'All checks passed.'}")
    for f in _failures:
        print(f"  - {f}")
    return 1 if _failures else 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
