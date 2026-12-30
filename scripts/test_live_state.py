"""Regression test for the live state (docs/design/event-log.md, "Live state").

What each running session is doing, held in memory for the coming app. Pinned
here: an entry goes away on every kind of end, tool text is redacted before it
is cut and before it is stored, and nothing in here can break a run.

The run paths are the real ones (``lifecycle.run_instance`` and the chat path)
on a real runner's tracking. Only the CLI and Discord are stand-ins, and every
key is fake.

Run: python scripts/test_live_state.py
Exit 0 = all pass, exit 1 = failures.
"""

from __future__ import annotations

import _bootstrap  # noqa: F401

import asyncio
import contextlib
import inspect
import logging
import shutil
import sys
import tempfile
import traceback
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from bot import config  # noqa: E402

TMP = Path(tempfile.mkdtemp(prefix="live_state_"))
config.VAULT_DIR = TMP / "vault"
config.HISTORY_FILE = TMP / "history.jsonl"

from bot.claude.runner import ClaudeRunner  # noqa: E402
from bot.claude.types import (  # noqa: E402
    Instance,
    InstanceOrigin,
    InstanceStatus,
    InstanceType,
    KillOutcome,
    RunResult,
)
from bot.engine import cmd_state, lifecycle, live_state, query, waiting  # noqa: E402
from bot.platform.base import MessageHandle, RequestContext  # noqa: E402
from bot.store import history as history_mod  # noqa: E402
from bot.store.state import StateStore  # noqa: E402

FAILS: list[str] = []
# Fake, and assembled here so no scanner reads this file as holding a key.
KEY = "sk-proj-" + "a1B2c3D4e5F6g7H8" * 3
T = "100"


def check(cond: object, label: str, detail: object = "") -> None:
    print(f"  {'PASS' if cond else 'FAIL'}  {label}")
    if not cond:
        if detail != "":
            print(f"        {detail!r}"[:1500])
        FAILS.append(label)


# --- Helpers ---------------------------------------------------------------


@contextlib.contextmanager
def patched(target: object, **values: object):
    saved = {k: getattr(target, k) for k in values}
    for k, v in values.items():
        setattr(target, k, v)
    try:
        yield
    finally:
        for k, v in saved.items():
            setattr(target, k, v)


@contextlib.contextmanager
def log_text(level: int = logging.DEBUG):
    """Everything any logger writes inside the block, tracebacks included."""
    lines: list[str] = []
    handler = logging.Handler(level)
    handler.emit = lambda r: lines.append(logging.Formatter().format(r))
    root = logging.getLogger()
    root.addHandler(handler)
    try:
        yield lines
    finally:
        root.removeHandler(handler)


class Messenger:
    platform_name = "test"

    async def send_text(self, *_a, **_kw):
        return "1"

    async def send_thinking(self, *_a, **_kw):
        return handle()

    async def edit_text(self, *_a, **_kw):
        return True

    async def edit_thinking(self, *_a, **_kw):
        return True

    def escape(self, text):
        return text


def handle() -> MessageHandle:
    return MessageHandle(platform="test", _data={"message_id": "1", "channel_id": T})


def new_inst(id="t-1", **kw) -> Instance:  # noqa: A002
    return Instance(**{
        "id": id, "name": None, "instance_type": InstanceType.TASK, "prompt": "fix the login page",
        "repo_name": "bot", "repo_path": str(TMP), "status": InstanceStatus.QUEUED, **kw})


def new_ctx(runner, inst=None, channel=T, **kw) -> RequestContext:
    folder = Path(tempfile.mkdtemp(dir=TMP))
    store = StateStore(folder / "state.json", folder / "results")
    if inst is not None:
        store.create_instance = lambda **_kw: inst
    store.add_repo("bot", str(TMP))
    return RequestContext(
        messenger=Messenger(), channel_id=channel, platform="test", store=store,  # type: ignore[arg-type]
        runner=runner, repo_name="bot", is_owner=True, source="user_message", **kw)


def new_runner(run) -> ClaudeRunner:
    """The real runner's tracking, with ``run`` in place of the CLI."""
    runner = ClaudeRunner()
    runner.run = run
    runner.check_spawn_allowed = lambda *_a: None
    return runner


@contextlib.contextmanager
def quiet_engine():
    """Leave out what a run does after its result: none of it is live state."""
    async def nothing(*_a, **_kw):
        return None

    async def no_retry(*_a, **_kw):
        return False

    with (patched(lifecycle, send_result=nothing, bind_thread_session=nothing,
                  schedule_cooldown_retry=no_retry, check_reboot_request=nothing,
                  check_wake_request=nothing),
          patched(history_mod, append_entry=lambda *_a, **_kw: None),
          patched(cmd_state, check_budget=lambda _ctx: True),
          patched(query, budget_warning=nothing, _execute_bot_commands=nothing)):
        yield


async def via_step(ctx, inst) -> None:
    await lifecycle.run_instance(ctx, inst, handle())


async def via_chat(ctx, _inst) -> None:
    await query._execute_query(ctx, "fix the login page")


PATHS = {"a step": via_step, "chat": via_chat}


def tracker(*ids: str) -> SimpleNamespace:
    return SimpleNamespace(tracked_ids=frozenset(ids))


def one(runner) -> live_state.LiveEntry | None:
    entries = live_state.snapshot(runner)
    return entries[0] if len(entries) == 1 else None


# --- 1. The registry -------------------------------------------------------


def test_registry() -> None:
    print("the registry")
    runner = tracker("t-1")
    live_state.begin(runner, new_inst(), T)
    e = one(runner)
    check(e is not None and (e.instance_id, e.thread_id, e.repo, e.headline) ==
          ("t-1", T, "bot", "fix the login page") and e.started_at > 0, "begin: who, where and what", e)
    check(e and (e.activity, e.context_pct, e.stalled) == ("", None, False), "nothing known yet", e)

    live_state.progress("t-1", "Reading a file", 41)
    live_state.progress("t-1", "", 42)
    e = one(runner)
    check((e.activity, e.context_pct) == ("Reading a file", 42), "a usage-only refresh keeps the activity", e)
    live_state.progress("t-1", "Running tests")
    check(one(runner).context_pct == 42, "a step without a figure keeps the last one")
    live_state.stalled("t-1")
    check(one(runner).stalled and one(runner).activity == "Running tests", "stalled, with what it was doing")
    live_state.progress("t-1", "Moving again")
    check(not one(runner).stalled, "the next step clears it")

    copy = one(runner)
    copy.activity = "changed by a reader"
    check(one(runner).activity == "Moving again", "a snapshot is a copy")
    live_state.end("t-1")
    check(live_state.snapshot(runner) == [], "end removes it")
    live_state.progress("t-1", "a late step", 50)
    live_state.stalled("t-1")
    live_state.end("t-1")
    check(live_state._entries == {}, "a late update does not bring it back")

    both = tracker("t-1", "t-2")
    live_state.begin(both, new_inst("t-1"), "1")
    live_state.begin(both, new_inst("t-2", prompt="other work"), "2")
    live_state.progress("t-1", "one", 10)
    live_state.progress("t-2", "two", 20)
    live_state.stalled("t-2")
    check([(e.thread_id, e.activity, e.context_pct, e.stalled) for e in live_state.snapshot(both)] ==
          [("1", "one", 10, False), ("2", "two", 20, True)], "two sessions do not mix", live_state.snapshot(both))
    check([e.instance_id for e in live_state.snapshot(tracker("t-2"))] == ["t-2"],
          "what the runner no longer tracks is swept")
    live_state.begin(tracker("t-3"), new_inst("t-3"), "3")
    check(set(live_state._entries) == {"t-3"}, "also when a run begins")
    live_state.end("t-3")


def test_headline() -> None:
    print("the headline")
    runner = tracker("t-1")

    def headline(**kw) -> str:
        live_state.begin(runner, new_inst(**kw), T)
        return one(runner).headline

    check(headline(prompt="a  request\nover two lines") == "a request over two lines", "a request, on one line")
    check(headline(prompt="x" * 500) == "x" * 99 + "…", "a long one is cut")
    check(headline(origin=InstanceOrigin.BUILD, prompt="You are the builder") == "Building",
          "a step is named, not quoted")
    names = {o: headline(origin=o, prompt="THE BOT'S OWN WORDS") for o in InstanceOrigin}
    own = {InstanceOrigin.DIRECT, InstanceOrigin.BG, InstanceOrigin.RETRY}
    check(all(names[o] and ("OWN WORDS" in names[o]) == (o in own) for o in names),
          "every origin has a headline", names)
    nonce = "0123456789abcdef"
    primed = (f"{config.prime_preamble('x')}\n\nNONCE: {nonce}\n<<<PRIOR-{nonce}\nold words\n"
              f"PRIOR-{nonce}>>>\n\n---\nthe real request")
    check(headline(prompt=primed) == "the real request", "quoted history is left out", headline(prompt=primed))
    check(headline(prompt=f"{config.PRIME_PREAMBLE_MARKER} cut off") == "", "and never shown when its end is missing")
    live_state.end("t-1")


# --- 2. Secrets ------------------------------------------------------------


def test_secrets() -> None:
    print("a key never reaches it")
    runner = tracker("t-1")

    def everything() -> str:
        return repr(live_state._entries)

    limit = live_state.ACTIVITY_CHARS
    bad = []
    live_state.begin(runner, new_inst(), T)
    # The key at every place around the cut. Any 8 characters of it is a leak.
    for start in range(limit - len(KEY) - 4, limit + 2):
        live_state.progress("t-1", "x" * (start - 1) + " " + KEY + " tail")
        if any(KEY[i:i + 8] in everything() for i in range(8, len(KEY) - 8)):
            bad.append(start)
    check(bad == [], "not across the cut either", bad)
    live_state.progress("t-1", f"Running `curl -H {KEY}`")
    check(KEY not in everything() and "curl" in everything(), "in a command: only the key is gone", everything())
    live_state.begin(runner, new_inst(prompt=f"{'x' * 80} {KEY}"), T)
    check(KEY[:20] not in everything(), "nor in the headline", everything())

    def broken(_text):
        raise ValueError(f"cannot read {KEY}")

    live_state.progress("t-1", "before")
    with patched(waiting, redact_secrets=broken), log_text() as lines:
        live_state.progress("t-1", f"echo {KEY}", 33)
        check(one(runner).activity == "" and one(runner).context_pct == 33,
              "a filter that fails: no text, not even the previous line", one(runner))
        live_state.begin(runner, new_inst(prompt=f"use {KEY}"), T)
        check(one(runner).headline == "", "and no headline")
    check(lines and not any(KEY in line for line in lines), "and the log does not quote it", lines)
    live_state.end("t-1")


# --- 3. Real runs ----------------------------------------------------------


async def test_ends() -> None:
    print("gone after every kind of end")
    seen: list = []

    def runner_with(outcome):
        async def run(inst, *, on_progress=None, **_kw):
            if on_progress:
                await on_progress("Editing a file")
            seen.append(one(runner))
            if isinstance(outcome, BaseException):
                raise outcome
            return outcome
        return new_runner(run)

    ends = {
        "finished": RunResult(session_id="s", result_text="Done."),
        "a question": RunResult(session_id="s", result_text="Which?", needs_input=True),
        "failed": RunResult(is_error=True, error_message="Exit code 1"),
        "killed": RunResult(is_error=True, error_message="Exit code 143", killed_intentionally=True),
        "reaped": RunResult(is_error=True, error_message="Stopped: past its lifetime limit"),
        "crashed": RuntimeError("worktree setup failed"),
        "cancelled": asyncio.CancelledError(),
    }
    for path, drive in PATHS.items():
        for name, outcome in ends.items():
            seen.clear()
            runner = runner_with(outcome)
            inst = new_inst()
            raised = None
            with quiet_engine():
                try:
                    await drive(new_ctx(runner, inst), inst)
                except BaseException as e:  # noqa: BLE001
                    raised = e
            check(raised is (outcome if isinstance(outcome, BaseException) else None), f"{path}, {name}: ends as before",
                  raised)
            check(len(seen) == 1 and seen[0] and seen[0].activity == "Editing a file" and seen[0].thread_id == T,
                  f"{path}, {name}: there while it ran", seen)
            check(live_state._entries == {} and not runner.tracked_ids, f"{path}, {name}: gone after",
                  live_state._entries)


async def test_force_cleared() -> None:
    print("a run that never reaches its own end")
    stuck = asyncio.Event()
    callbacks: list = []

    async def run(_inst, *, on_progress=None, **_kw):
        callbacks.append(on_progress)
        while True:     # a wedged run: even its cancellation is swallowed until released
            with contextlib.suppress(asyncio.CancelledError):
                await stuck.wait()
                return RunResult(session_id="s", result_text="late")

    for name in ("kill gave up waiting", "force-cleared"):
        stuck.clear()
        callbacks.clear()
        runner = new_runner(run)
        inst = new_inst()
        with quiet_engine():
            task = asyncio.create_task(via_step(new_ctx(runner, inst), inst))
            while not callbacks:
                await asyncio.sleep(0.01)
            check(one(runner) is not None, f"{name}: there while it runs")
            if name == "force-cleared":
                runner.force_clear_tasks()
            else:
                check(await runner.kill_and_wait(inst.id, timeout=0.2) == KillOutcome.FORCE_CLEARED,
                      "the kill gives up")
            check(live_state.snapshot(runner) == [], f"{name}: swept, though the run still hangs")
            await callbacks[0]("still talking")
            check(live_state._entries == {}, f"{name}: and it cannot come back")
            stuck.set()
            await task


async def test_progress_paths() -> None:
    print("the live card's callbacks")
    usage = {"input_tokens": 50_000, "cache_read_input_tokens": 30_000, "model": "claude-opus-4-5"}
    for verbose in (0, 1, 2):
        runner = tracker("t-1")
        inst = new_inst()
        ctx = new_ctx(MagicMock())
        live_state.begin(runner, inst, T)
        on_progress, on_stall, *_ = lifecycle.make_progress_callbacks(ctx, inst, handle(), verbose)
        # Three steps within a moment: the card shows one of them at most.
        for i in range(3):
            await on_progress(f"step {i}", f"the detail of step {i}")
        check(one(runner).activity == "step 2", f"verbosity {verbose}: follows every step, throttled or not",
              one(runner))
        await on_progress("", usage=usage)
        pct = one(runner).context_pct
        check(isinstance(pct, int) and 1 < pct <= 100 and one(runner).activity == "step 2",
              f"verbosity {verbose}: the context as 0-100, the activity kept", one(runner))
        await on_stall(inst.id)
        check(one(runner).stalled, f"verbosity {verbose}: a stall shows")
        await on_progress("moving again")
        check(not one(runner).stalled, f"verbosity {verbose}: and clears")
        live_state.end(inst.id)


async def test_harmless() -> None:
    print("it cannot break a run")

    async def one_run(inst, *, on_progress=None, on_stall=None, **_kw):
        if on_progress:
            await on_progress(f"echo {KEY}")
            await on_stall(inst.id)
        return RunResult(session_id="s", result_text="Done.")

    class Old:
        """A runner without the new property."""
        def __init__(self) -> None:
            self.ended: list[str] = []
        run = staticmethod(one_run)
        check_spawn_allowed = staticmethod(lambda *_a: None)

        def begin_task(self, *_a, **_kw):
            pass

        def end_task(self, instance_id):
            self.ended.append(instance_id)

    def boom(*_a, **_kw):
        raise RuntimeError(f"broken {KEY}")

    class Broken(dict):
        __setitem__ = get = pop = __iter__ = boom

    def mocked():
        return MagicMock(run=one_run, check_spawn_allowed=lambda *_a: None)

    def real():
        return new_runner(one_run)

    cases = {
        "a runner without the property": (Old, {}),
        "a mocked runner": (mocked, {}),
        "a filter that raises": (real, {"one_line": boom}),
        "a registry that raises": (real, {"_entries": Broken()}),
    }
    for name, (make, broken) in cases.items():
        for path, drive in PATHS.items():
            runner, inst = make(), new_inst()
            with quiet_engine(), log_text() as lines, patched(live_state, **broken):
                await drive(new_ctx(runner, inst), inst)
            lines = [line for line in lines if "Live state" in line]
            check(inst.status == InstanceStatus.COMPLETED, f"{name}, {path}: the run finishes", inst.error)
            check(bool(lines) == bool(broken) and not any(KEY in line for line in lines),
                  f"{name}, {path}: a failure is logged, without the text", lines)
    check(live_state._entries == {}, "and nothing is left behind", live_state._entries)
    check(live_state.snapshot(Old()) == [] and live_state.snapshot(MagicMock()) == [] and live_state.snapshot(None) == [],
          "a runner that cannot say what runs: an empty answer")


async def test_two_runs() -> None:
    print("two real runs at once")
    gate = asyncio.Event()

    async def run(inst, *, on_progress=None, **_kw):
        await on_progress(f"work of {inst.id}")
        await gate.wait()
        return RunResult(session_id=inst.id, result_text="Done.")

    runner = new_runner(run)
    a, b = new_inst("t-1"), new_inst("t-2")
    with quiet_engine():
        first = asyncio.create_task(lifecycle.run_instance(new_ctx(runner, channel="1"), a, handle()))
        second = asyncio.create_task(lifecycle.run_instance(new_ctx(runner, channel="2"), b, handle()))
        while len(entries := live_state.snapshot(runner)) < 2 or not all(e.activity for e in entries):
            await asyncio.sleep(0.01)
        check(sorted((e.thread_id, e.activity) for e in entries) == [("1", "work of t-1"), ("2", "work of t-2")],
              "each has its own line", entries)
        gate.set()
        await asyncio.gather(first, second)
    check(live_state._entries == {}, "both gone")


# --- Runner ----------------------------------------------------------------


def main() -> int:
    tests = [test_registry, test_headline, test_secrets, test_ends, test_force_cleared,
             test_progress_paths, test_harmless, test_two_runs]
    logging.getLogger().addHandler(logging.NullHandler())   # the failures are on purpose
    try:
        for test in tests:
            live_state._entries.clear()
            try:
                asyncio.run(test()) if inspect.iscoroutinefunction(test) else test()
            except Exception:
                traceback.print_exc()
                check(False, f"{test.__name__} crashed")
    finally:
        shutil.rmtree(TMP, ignore_errors=True)
    print(f"\n{len(FAILS)} failure(s)" if FAILS else "\nAll checks passed")
    for label in FAILS:
        print(f"  - {label}")
    return 1 if FAILS else 0


if __name__ == "__main__":
    sys.exit(main())
