#!/usr/bin/env python3
"""Regression test: the test-suite sensor and the red-before/green-after proof.

What this pins:

  * **the suite runs as a sensor** when ``.claude/test.json`` names a command
    (a ``"test"`` string or ``"harnesses": {"all": ...}``, nothing else), warn
    by default and blocking only on ``"test_gate": "block"``. A sensors.json
    sensor called ``tests`` wins. A missing interpreter fails, never skips.
  * **it shares the repo's test lock** with the sessions' hook: a held lock
    skips it with the reason on show, a free one is taken and handed back, and
    both off switches (``TEST_MUTEX_ENABLED``, ``parallel.json``) are honoured.
    A budget skip says so too.
  * **a timeout takes the whole tree down,** scoped or not.
  * **the proof label** for every case: proven, interface only, unproven
    (passing before, broken after, no tests), weakened, not supported, could
    not check. Uncommitted and untracked work counts, the worktree's
    ``git status`` never changes, and an inherited ``PYTHONPATH`` cannot make
    the base run import the branch's code.
  * **the step** shows the proof line and records it, without a fix session.

Run: python scripts/test_test_gate.py
"""

from __future__ import annotations

import _bootstrap  # noqa: F401  -- relaunches under .venv if deps are missing

import asyncio
import json
import os
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from bot import config  # noqa: E402
from bot.claude import cgroups  # noqa: E402
from bot.claude.hooks import test_mutex  # noqa: E402
from bot.engine import sensors, steps, test_proof  # noqa: E402

_passed = 0
_failed = 0


def check(name, cond, detail=""):
    global _passed, _failed
    if cond:
        _passed += 1
        print(f"  [PASS] {name}")
    else:
        _failed += 1
        print(f"  [FAIL] {name}  {detail}")


def git(cwd, *args):
    return subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@t", *args],
                          cwd=cwd, capture_output=True, text=True, check=True).stdout


def write(path: Path, text: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


def test_json(repo: Path, cfg: dict) -> None:
    write(repo / ".claude" / "test.json", json.dumps(cfg))


def run(cwd, repo, **kw):
    return asyncio.run(sensors.run_sensors(str(cwd), str(repo), **kw))


def tests_result(report):
    hits = [r for r in report.results if r.name == "tests"]
    return hits[0] if hits else None


async def _no_scopes() -> bool:
    return False


async def _yes_scopes() -> bool:
    return True


# --- Config shapes ---

print("\n[config shapes]")
with tempfile.TemporaryDirectory() as tmp:
    repo = Path(tmp)
    check("no test.json: no command", sensors.load_test_config(repo) is None)
    test_json(repo, {"test": "cargo test"})
    cfg = sensors.load_test_config(repo)
    check("a top-level test string", cfg and cfg["command"] == "cargo test", str(cfg))
    check("warn by default", cfg and cfg["blocking"] is False, str(cfg))
    check("the default timeout is 600s", cfg and cfg["timeout_s"] == 600, str(cfg))
    test_json(repo, {"harnesses": {"all": "python scripts/run_harnesses.py", "x": "y"}})
    cfg = sensors.load_test_config(repo)
    check("harnesses.all", cfg and cfg["command"] == "python scripts/run_harnesses.py", str(cfg))
    test_json(repo, {"harnesses": {"x": "python scripts/test_x.py"}})
    check("single harnesses without 'all' are no command", sensors.load_test_config(repo) is None)
    test_json(repo, {"test": ["a", "b"]})
    check("a list is no command", sensors.load_test_config(repo) is None)
    test_json(repo, {"test": "   "})
    check("a blank string is no command", sensors.load_test_config(repo) is None)
    test_json(repo, {"test": "x", "test_gate": "block", "test_timeout_s": 42})
    cfg = sensors.load_test_config(repo)
    check("test_gate block blocks, test_timeout_s is read",
          cfg and cfg["blocking"] is True and cfg["timeout_s"] == 42, str(cfg))
    test_json(repo, {"test": "x", "test_gate": "yes", "test_timeout_s": "soon"})
    cfg = sensors.load_test_config(repo)
    check("anything but 'block' warns, a bad timeout falls back",
          cfg and cfg["blocking"] is False and cfg["timeout_s"] == 600, str(cfg))
    spec = sensors._tests_sensor(repo)
    check("the sensor is not auto (a missing tool fails), scoped and locked",
          spec and not spec.get("auto") and spec.get("scope") and spec.get("test_lock"), str(spec))


# --- The sensor ---

print("\n[sensor]")
real_scope_probe = cgroups.ensure_scope_support
cgroups.ensure_scope_support = _no_scopes
saved_mutex = config.TEST_MUTEX_ENABLED
config.TEST_MUTEX_ENABLED = True
saved_wait, saved_poll = sensors._TEST_LOCK_WAIT_S, sensors._TEST_LOCK_POLL_S
sensors._TEST_LOCK_WAIT_S, sensors._TEST_LOCK_POLL_S = 0.6, 0.1
try:
    with tempfile.TemporaryDirectory() as tmp:
        repo = Path(tmp) / "repo"
        wt = repo / ".worktrees" / "t-1"
        wt.mkdir(parents=True)
        lock = repo / ".worktrees" / ".test-mutex"

        test_json(repo, {"test": "echo all good"})
        rep = run(wt, repo)
        r = tests_result(rep)
        check("a passing suite shows as tests ✓", r and r.status == "pass" and "tests ✓" in rep.summary_line(),
              rep.summary_line())
        check("it ran in the worktree, last", rep.results[-1].name == "tests")

        test_json(repo, {"test": "echo boom; exit 3"})
        rep = run(wt, repo)
        r = tests_result(rep)
        check("warn: a failing suite does not fail the report",
              r and r.status == "fail" and rep.passed and rep.failures() == [], rep.summary_line())
        check("warn: its output reaches the notice", "boom" in rep.notice(), rep.notice())

        test_json(repo, {"test": "echo boom; exit 3", "test_gate": "block"})
        rep = run(wt, repo)
        check("block: a failing suite fails the report and feeds the fix prompt",
              not rep.passed and "boom" in rep.failure_text(), rep.summary_line())

        test_json(repo, {"test": "definitely-not-a-test-runner-xyz --all", "test_gate": "block"})
        rep = run(wt, repo)
        r = tests_result(rep)
        check("a missing interpreter fails loudly, it does not skip",
              r and r.status == "fail" and not rep.passed, f"{r and r.status}: {r and r.output}")

        test_json(repo, {"test": "exit 1", "test_gate": "block"})
        write(repo / ".claude" / "sensors.json", json.dumps(
            {"sensors": [{"name": "tests", "command": "echo from sensors.json"}]}))
        rep = run(wt, repo)
        hits = [x for x in rep.results if x.name == "tests"]
        check("a sensors.json sensor named tests wins, and runs once",
              len(hits) == 1 and hits[0].command == "echo from sensors.json" and rep.passed,
              str([(x.name, x.command) for x in rep.results]))
        (repo / ".claude" / "sensors.json").unlink()

        # The lock.
        test_json(repo, {"test": f"test -f {lock / 'owner.json'} && echo held-by-me"})
        rep = run(wt, repo)
        r = tests_result(rep)
        check("a free lock is taken for the run", r and r.status == "pass" and "held-by-me" in r.output,
              f"{r and r.status}: {r and r.output}")
        check("and handed back after", not lock.exists())

        other = repo / ".worktrees" / "t-2"
        other.mkdir()
        check("another worktree takes the lock through the same API",
              test_mutex.acquire(str(other), str(repo), "pytest", wait_secs=0.1))
        check("a held lock is busy for everyone else",
              not test_mutex.acquire(str(wt), str(repo), "pytest", wait_secs=0.2, poll_secs=0.05))
        test_json(repo, {"test": "echo ran", "test_gate": "block"})
        rep = run(wt, repo)
        r = tests_result(rep)
        check("a held lock skips the suite", r and r.status == "skipped", f"{r and r.status}")
        check("with the reason on show",
              "tests skipped: the test lock is held by session `t-2`" in rep.summary_line(), rep.summary_line())
        check("and a skip never fails the report, even under block", rep.passed)
        check("the holder keeps its lock",
              (test_mutex._read_owner(str(lock)) or {}).get("worktree") == str(other))

        config.TEST_MUTEX_ENABLED = False
        rep = run(wt, repo)
        check("TEST_MUTEX_ENABLED off: runs past a held lock",
              (tests_result(rep) or SimpleNamespace(status="?")).status == "pass")
        config.TEST_MUTEX_ENABLED = True
        write(repo / ".claude" / "parallel.json", json.dumps({"test_mutex": False}))
        rep = run(wt, repo)
        check("parallel.json test_mutex false: runs past a held lock",
              (tests_result(rep) or SimpleNamespace(status="?")).status == "pass")
        (repo / ".claude" / "parallel.json").unlink()
        test_mutex.release(str(other), str(repo))
        check("release only by the holder frees it", not lock.exists())

        test_mutex.acquire(str(other), str(repo), "pytest", wait_secs=0.1)
        test_mutex.release(str(wt), str(repo))
        check("a non-holder's release is a no-op", lock.exists())
        test_mutex.release(str(other), str(repo))

        rep = run(wt, repo, total_budget_s=0.5)
        check("an exhausted budget is a visible skip",
              "tests skipped: budget exhausted" in rep.summary_line(), rep.summary_line())

        # Timeouts kill the tree.
        marker = f"{int(time.time()) % 100000 + 410000}"
        test_json(repo, {"test": f"sleep {marker} & sleep {marker}; wait", "test_timeout_s": 1})
        rep = run(wt, repo)
        r = tests_result(rep)
        time.sleep(0.5)
        left = subprocess.run(["pgrep", "-f", f"sleep {marker}"], capture_output=True, text=True).stdout
        check("a timeout reports timeout", r and r.status == "timeout", f"{r and r.status}")
        check("and leaves no child running", not left.strip(), left)
        check("the lock comes back after a timeout too", not lock.exists())

        # Scoping.
        cgroups.ensure_scope_support = _yes_scopes
        saved_flag = cgroups._scope_supported
        cgroups._scope_supported = True
        try:
            argv = asyncio.run(sensors._scoped_argv("echo hi", "t-77"))
        finally:
            cgroups._scope_supported = saved_flag
        check("with scopes the suite runs as sh -c inside systemd-run",
              argv and argv[0] == "systemd-run" and argv[-3:] == ["/bin/sh", "-c", "echo hi"]
              and any(a.startswith("--unit=claude-session-t-77-") for a in argv), str(argv))
        check("no instance id: unscoped", asyncio.run(sensors._scoped_argv("echo hi", None)) is None)
        cgroups.ensure_scope_support = _no_scopes
        check("scopes unavailable: unscoped", asyncio.run(sensors._scoped_argv("echo hi", "t-77")) is None)

        # The real thing, where this machine has user scopes: a timed-out
        # suite inside its scope still dies whole.
        cgroups.ensure_scope_support = real_scope_probe
        if asyncio.run(cgroups.ensure_scope_support()):
            marker = f"{int(time.time()) % 100000 + 520000}"
            test_json(repo, {"test": f"sleep {marker} & sleep {marker}; wait", "test_timeout_s": 2})
            rep = run(wt, repo, instance_id="t-gate-harness")
            time.sleep(0.5)
            left = subprocess.run(["pgrep", "-f", f"sleep {marker}"], capture_output=True, text=True).stdout
            r = tests_result(rep)
            check("scoped: a timeout still kills the tree", r and r.status == "timeout" and not left.strip(),
                  f"{r and r.status} {left}")
        else:
            print("  [SKIP] no user scopes on this machine")
        cgroups.ensure_scope_support = _no_scopes
finally:
    cgroups.ensure_scope_support = real_scope_probe
    config.TEST_MUTEX_ENABLED = saved_mutex
    sensors._TEST_LOCK_WAIT_S, sensors._TEST_LOCK_POLL_S = saved_wait, saved_poll


# --- The proof ---

PY = sys.executable

BUGGY = "def add(a, b):\n    return a - b\n"
FIXED = "def add(a, b):\n    return a + b\n"
EXISTING = ("import mod\nassert mod.add(0, 0) == 0\nassert mod.add(1, 1) == 0\nprint('ok')\n")


def fixture(tmp: Path, name: str) -> Path:
    """A repo on master with a buggy add(), then a 'work' branch checked out."""
    repo = tmp / name
    repo.mkdir()
    git(repo, "init", "-q", "-b", "master")
    write(repo / "mod.py", BUGGY)
    write(repo / "scripts" / "test_existing.py", EXISTING)
    write(repo / ".gitignore", "ignored/\n")
    git(repo, "add", "-A")
    git(repo, "commit", "-qm", "base")
    git(repo, "checkout", "-qb", "work")
    return repo


def status(repo: Path) -> str:
    return git(repo, "status", "--porcelain", "--untracked-files=all")


def prove(repo: Path, scratch: Path, **kw):
    before = status(repo)
    kw.setdefault("python", PY)
    res = test_proof.run_proof(str(repo), target="master", scratch_root=scratch, **kw)
    check(f"  {repo.name}: the worktree's git status is unchanged", status(repo) == before,
          f"{before!r} -> {status(repo)!r}")
    return res


ADD_TEST = "import mod\nassert mod.add(2, 2) == 4, 'add is wrong'\nprint('ok')\n"

print("\n[proof]")
with tempfile.TemporaryDirectory() as tmp:
    tmp = Path(tmp)
    scratch = tmp / "scratch"

    # proven, from uncommitted + untracked work, with a poisoned PYTHONPATH.
    repo = fixture(tmp, "proven")
    write(repo / "mod.py", FIXED)  # uncommitted
    write(repo / "scripts" / "test_add.py", ADD_TEST)  # untracked
    saved_pp = os.environ.get("PYTHONPATH")
    os.environ["PYTHONPATH"] = str(repo)  # would hand the base run the fixed mod.py
    try:
        res = prove(repo, scratch)
    finally:
        if saved_pp is None:
            os.environ.pop("PYTHONPATH", None)
        else:
            os.environ["PYTHONPATH"] = saved_pp
    check("uncommitted fix + untracked test: proven", res.label == "proven", res.notice())
    check("the notice counts it", res.notice() == "Proof: proven (1 of 1 new or changed test fails without the change)",
          res.notice())
    check("an inherited PYTHONPATH did not leak the branch into the base run",
          res.files and test_proof.classify(res.files[0].before) == "fail", str(res.files and res.files[0].row()))
    check("the record has what the escaped-bug report needs",
          res.base_sha and res.head_sha and res.dirty is True and res.files[0].row()["verdict"] == "proven")
    check("scratch copies are cleaned up", not any(scratch.iterdir()) if scratch.exists() else True,
          str(list(scratch.iterdir())))
    row = res.record(instance_id="t-1", repo="proven", branch="work")
    log = tmp / "proof.jsonl"
    test_proof.append_record(log, row)
    test_proof.append_record(log, row)
    lines = log.read_text(encoding="utf-8").splitlines()
    got = json.loads(lines[0])
    check("records append as JSON lines", len(lines) == 2 and got["label"] == "proven"
          and got["instance_id"] == "t-1" and got["files"][0]["path"] == "scripts/test_add.py", lines[0])

    # interface only: the new test imports a name the branch added.
    repo = fixture(tmp, "iface")
    write(repo / "mod.py", FIXED + "\ndef mul(a, b):\n    return a * b\n")
    write(repo / "scripts" / "test_mul.py", "from mod import mul\nassert mul(2, 3) == 6\n")
    res = prove(repo, scratch)
    check("a test that only fails on a new import: interface only", res.label == "interface only", res.notice())

    # unproven: the new test passes on the base too.
    repo = fixture(tmp, "unproven")
    write(repo / "scripts" / "test_zero.py", "import mod\nassert mod.add(0, 0) == 0\n")
    res = prove(repo, scratch)
    check("a test that passes without the change: unproven",
          res.label == "unproven" and "passes without the change too" in res.notice(), res.notice())

    # unproven: the new test fails on the branch as well.
    repo = fixture(tmp, "broken")
    write(repo / "scripts" / "test_add.py", ADD_TEST)  # no fix
    res = prove(repo, scratch)
    check("a test that fails on the branch too: unproven, and says why",
          res.label == "unproven" and "fail on the branch too" in res.notice(), res.notice())

    # no tests at all.
    repo = fixture(tmp, "notests")
    write(repo / "mod.py", FIXED)
    res = prove(repo, scratch)
    check("no new or changed tests: unproven",
          res.notice() == "Proof: unproven (no new or changed tests)", res.notice())
    check("and does not count as touching tests", res.tests_changed is False)
    check("not shown without a suite configured", not test_proof.should_show(res, False))
    check("shown with one", test_proof.should_show(res, True))

    # weakened: committed on the branch, the existing test edited to fit.
    repo = fixture(tmp, "weakened")
    write(repo / "mod.py", FIXED)
    write(repo / "scripts" / "test_existing.py", "import mod\nassert mod.add(1, 1) == 2\n")
    git(repo, "add", "-A")
    git(repo, "commit", "-qm", "fix add and its test")
    res = prove(repo, scratch)
    check("an edited test whose old version fails on the new code: weakened",
          res.label == "weakened" and "scripts/test_existing.py" in res.notice(), res.notice())
    check("committed work counts, and the tree is clean", res.dirty is False and res.files)
    check("weakened outranks proven", res.files[0].kind() == "weakened")

    # not supported: only a Rust test changed.
    repo = fixture(tmp, "rust")
    write(repo / "tests" / "add_test.rs", "#[test] fn t() {}\n")
    res = prove(repo, scratch)
    check("a non-Python test: not supported",
          res.label == "not supported" and "tests/add_test.rs" in res.notice(), res.notice())
    check("and it counts as touching tests", res.tests_changed and test_proof.should_show(res, False))

    # Other languages' tests: "test" or "spec" must be a word of the path.
    for path in ("foo.test.ts", "pkg/foo_test.go", "src/FooTests.cs", "MyProj.Tests/Foo.cs",
                 "tests/a/b.rs", "spec/models/user_spec.rb", "test_util.c"):
        check(f"{path} counts as a test", bool(test_proof._OTHER_TEST_RE.search(path)))
    for path in ("src/inspect.ts", "latest.c", "lib/contest.go", "Attestation.cs", "testing/x.rs"):
        check(f"{path} is not a test", not test_proof._OTHER_TEST_RE.search(path))

    # pytest missing: the pytest files are left out and the notice says why,
    # instead of each one "failing before" on No module named pytest.
    saved_can_import = test_proof._can_import
    test_proof._can_import = lambda python, module: module != "pytest"
    try:
        repo = fixture(tmp, "nopytest")
        write(repo / "tests" / "test_b.py", "def test_b():\n    assert True\n")
        res = prove(repo, scratch)
        check("only pytest files and no pytest: not supported, says why",
              res.label == "not supported" and "pytest is not installed" in res.notice(), res.notice())
        repo = fixture(tmp, "mixedpytest")
        write(repo / "mod.py", FIXED)
        write(repo / "scripts" / "test_add.py", ADD_TEST)
        write(repo / "tests" / "test_b.py", "def test_b():\n    assert True\n")
        res = prove(repo, scratch)
        check("a harness still proves, and the skipped pytest file is counted in the tail",
              res.label == "proven" and "1 pytest file skipped, pytest is not installed" in res.notice()
              and [f.path for f in res.files] == ["scripts/test_add.py"], res.notice())
    finally:
        test_proof._can_import = saved_can_import

    # More files than the cap: the rest are counted in the notice.
    saved_max = test_proof.MAX_FILES
    test_proof.MAX_FILES = 1
    try:
        repo = fixture(tmp, "capped")
        write(repo / "mod.py", FIXED)
        write(repo / "scripts" / "test_add.py", ADD_TEST)
        write(repo / "scripts" / "test_add2.py", ADD_TEST)
        res = prove(repo, scratch)
        check("files past the cap are counted in the notice",
              len(res.files) == 1 and "1 more file over the 1-file cap" in res.notice(), res.notice())
    finally:
        test_proof.MAX_FILES = saved_max

    # pytest layouts are recognised.
    check("tests/**/test_*.py runs under pytest", test_proof.runner_kind("tests/a/test_b.py") == "pytest")
    check("*_test.py runs under pytest", test_proof.runner_kind("pkg/x_test.py") == "pytest")
    check("scripts/verify_*.py runs as a script", test_proof.runner_kind("scripts/verify_x.py") == "script")
    check("scripts/sub/test_x.py is not a harness", test_proof.runner_kind("scripts/sub/test_x.py") is None)

    # could not check.
    repo = fixture(tmp, "nopython")
    write(repo / "scripts" / "test_add.py", ADD_TEST)
    res = prove(repo, scratch, python=str(tmp / "no" / "python"))
    check("a missing interpreter: could not check, said plainly",
          res.notice() == "Proof: could not check (no Python interpreter found)", res.notice())
    bare = tmp / "bare"
    bare.mkdir()
    res = test_proof.run_proof(str(bare), python=PY, scratch_root=scratch)
    check("not a git checkout: could not check", res.label is None and "git" in res.reason, res.notice())
    check("nothing to say there without a suite", not test_proof.should_show(res, False))

    # budget.
    repo = fixture(tmp, "budget")
    write(repo / "mod.py", FIXED)
    write(repo / "scripts" / "test_add.py", ADD_TEST)
    res = prove(repo, scratch, budget_s=0.0)
    check("no time left: the file is not checked and the notice says so",
          "time ran out" in res.notice() and res.files and res.files[0].kind() == "not checked", res.notice())

    # A proof that died mid-run (bot restart) left its two trees behind: the
    # next proof sweeps folders a day old and leaves a live one alone.
    sweep_root = tmp / "sweep"
    stale = write(sweep_root / "test-proof-stale" / "base" / "f.txt", "x").parent.parent
    live = write(sweep_root / "test-proof-live" / "base" / "f.txt", "x").parent.parent
    day_old = time.time() - 2 * 24 * 3600
    os.utime(stale, (day_old, day_old))
    repo = fixture(tmp, "sweeprepo")
    write(repo / "mod.py", FIXED)
    write(repo / "scripts" / "test_add.py", ADD_TEST)
    res = test_proof.run_proof(str(repo), target="master", python=PY, scratch_root=sweep_root)
    check("a day-old leftover scratch folder is swept, a fresh one kept",
          not stale.exists() and live.exists() and res.label == "proven", res.notice())

    # This repo's own harnesses go through run_harnesses' own launcher and pins.
    found = test_proof._harness_launcher(ROOT)
    launcher, pins = found if found else (None, None)
    check("this repo's _LAUNCHER and PINNED_CONFIG are read without importing the runner",
          isinstance(pins, dict) and "DEFAULT_SESSION_MODEL" in pins
          and isinstance(launcher, str) and "runpy.run_path" in launcher, str(found)[:200])
    cmd = test_proof._command(PY, ROOT, "scripts/test_x.py")
    check("and a harness runs through it", cmd[1] == "-c" and "runpy.run_path" in cmd[2]
          and str(ROOT / "scripts" / "test_x.py") in cmd[2])
    check("a repo without the runner runs the file plainly",
          test_proof._command(PY, tmp / "proven", "scripts/test_add.py") == [PY, "scripts/test_add.py"])

    venv_repo = tmp / "venvrepo"
    fake = write(venv_repo / ".venv" / "bin" / "python", "")
    check("the repo's own venv python comes first", test_proof.find_python(str(venv_repo)) == str(fake))
    check("then the install's", test_proof.find_python(str(tmp / "none"), venv_repo) == str(fake))


# --- The step ---

print("\n[step]")


class Spy:
    def __init__(self):
        self.calls = 0

    async def __call__(self, *args, **kwargs):
        self.calls += 1
        raise AssertionError("a warn-only suite started a fix session")


with tempfile.TemporaryDirectory() as tmp:
    tmp = Path(tmp)
    repo = fixture(tmp, "step")
    write(repo / "mod.py", FIXED)
    write(repo / "scripts" / "test_add.py", ADD_TEST)
    # The main repo's config, not the worktree's: here they are one directory.
    test_json(repo, {"test": "echo suite ran"})
    git(repo, "add", ".claude")
    git(repo, "commit", "-qm", "config")
    inst = SimpleNamespace(id="t-9", worktree_path=str(repo), repo_path=str(repo),
                           needs_input=False, original_branch="master", branch="work")
    notices = []

    async def send_text(channel_id, text, silent=False):
        notices.append(text)

    ctx = SimpleNamespace(store=SimpleNamespace(get_instance=lambda _id: inst),
                          messenger=SimpleNamespace(send_text=send_text), channel_id="c")
    saved_data, saved_spawn = config.DATA_DIR, steps.spawn_from
    saved_install_py = test_proof.find_python
    config.DATA_DIR = tmp / "data"
    steps.spawn_from = Spy()
    cgroups.ensure_scope_support = _no_scopes
    test_proof.find_python = lambda *a, **k: PY
    try:
        before = status(repo)
        result = asyncio.run(steps.on_sensors(ctx, "t-9"))
    finally:
        config.DATA_DIR = saved_data
        spawn_calls = steps.spawn_from.calls
        steps.spawn_from = saved_spawn
        cgroups.ensure_scope_support = real_scope_probe
        test_proof.find_python = saved_install_py
    text = "\n".join(notices)
    check("the step passes the source through", result is inst and spawn_calls == 0)
    check("one notice with the suite and the proof",
          len(notices) == 1 and "tests ✓" in text and "Proof: proven" in text, text)
    check("the worktree is untouched by the step", status(repo) == before)
    rows = (tmp / "data" / "test_proof.jsonl").read_text(encoding="utf-8").splitlines()
    got = json.loads(rows[-1]) if rows else {}
    check("the step records the label", got.get("label") == "proven" and got.get("instance_id") == "t-9"
          and got.get("repo") == "step" and got.get("branch") == "work", str(got))
    check("and its scratch folder is empty again",
          not any((tmp / "data" / "proof-scratch").iterdir()))


print(f"\nresults: {_passed} passed, {_failed} failed")
sys.exit(1 if _failed else 0)
