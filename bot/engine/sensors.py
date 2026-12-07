"""Computational sensors — deterministic post-build checks (compiler/linter).

Feedback half of the agent harness: after a chain build, run fast
language-appropriate tools (dotnet build / ruff / tsc) in the build worktree
and surface their raw output so the build session can self-correct before the
inferential code-review step. Configured per repo via ``.claude/sensors.json``;
falls back to stack auto-detection when absent.
"""

from __future__ import annotations

import asyncio
import logging
import shlex
import shutil
import sys
import time
from dataclasses import dataclass, field
from pathlib import Path

from bot.fsutil import read_repo_config

log = logging.getLogger(__name__)

# Merged stdout+stderr kept per sensor — tail-capped because compiler/linter
# error summaries cluster at the end of output.
_OUTPUT_CAP = 3500

# Directories never scanned during stack detection (worktrees nest the repo,
# node_modules/.git are noise).
_DETECT_SKIP_DIRS = frozenset({".worktrees", "node_modules", ".git"})

_DEFAULT_POLICY = "block"
_DEFAULT_MAX_FIX_ROUNDS = 2
_DEFAULT_TIMEOUT_S = 180
# Cleanup runs after a sensor has already produced its verdict, so it must not
# be able to hold the chain up. `dotnet build-server shutdown` normally takes
# a second or two; anything past this is killed and forgotten, and the general
# orphan reaper picks up whatever survives.
_CLEANUP_TIMEOUT_S = 30
_WARNING_TEXT_CAP = 900
_STUDY_TIMEOUT_S = 60
_SHARED_STUDY_TOOL = Path(__file__).resolve().parents[2] / "scripts" / "study" / "study.py"
# The repo's own test suite (``.claude/test.json``). Long by default: a full
# suite is minutes where a linter is seconds, and the whole step is still
# capped by SENSOR_TOTAL_BUDGET_SECS.
_TESTS_SENSOR_NAME = "tests"
_TESTS_DEFAULT_TIMEOUT_S = 600
# How long the tests sensor waits for another chain's suite to finish before
# it gives up and says so. Polled with asyncio.sleep, never a blocking wait.
_TEST_LOCK_WAIT_S = 300
_TEST_LOCK_POLL_S = 5.0


@dataclass
class SensorResult:
    name: str
    command: str
    status: str  # "pass" | "fail" | "skipped" | "timeout" | "error"
    exit_code: int | None = None
    output: str = ""
    blocking: bool = True

    _STATUS_MARKS = {
        "pass": "✓", "fail": "✗", "timeout": "⏱", "error": "!",
    }

    @property
    def mark(self) -> str:
        return self._STATUS_MARKS.get(self.status, "·")


@dataclass
class SensorReport:
    results: list[SensorResult] = field(default_factory=list)

    @property
    def passed(self) -> bool:
        """True when no blocking sensor failed (skips don't count against)."""
        return not any(
            r.blocking and r.status in ("fail", "timeout", "error")
            for r in self.results
        )

    def failures(self) -> list[SensorResult]:
        return [
            r for r in self.results
            if r.blocking and r.status in ("fail", "timeout", "error")
        ]

    def summary_line(self) -> str:
        """Compact one-liner, e.g. ``Sensors: ruff ✓ · tsc ✗ (dotnet skipped)``."""
        active = [r for r in self.results if r.status != "skipped"]
        skipped = [r for r in self.results if r.status == "skipped"]
        parts = [f"{r.name} {r.mark}" for r in active]
        line = "Sensors: " + (" · ".join(parts) if parts else "none ran")
        if skipped:
            line += " (" + ", ".join(_skip_label(r) for r in skipped) + ")"
        return line

    def warning_text(self) -> str:
        """What non-blocking sensors reported, for the line the user sees, or "".

        `failures()` leaves these out on purpose, since a failure starts a fix
        session and can halt the chain. Without this they would be a bare mark.
        """
        blocks: list[str] = []
        for r in self.results:
            if r.blocking or r.status not in ("fail", "timeout", "error"):
                continue
            body = r.output.strip() or "(no output captured)"
            if len(body) > _WARNING_TEXT_CAP:
                body = "…\n" + body[-_WARNING_TEXT_CAP:]
            blocks.append(f"`{r.name}` warned, not blocking:\n```\n{body}\n```")
        return "\n" + "\n".join(blocks) if blocks else ""

    def notice(self) -> str:
        """The summary line plus anything non-blocking sensors had to say."""
        return self.summary_line() + self.warning_text()

    def failure_text(self) -> str:
        """LLM-consumable failure block: command run + raw captured output."""
        blocks: list[str] = []
        for r in self.failures():
            header = f"## Sensor `{r.name}` — {r.status}"
            if r.exit_code is not None:
                header += f" (exit {r.exit_code})"
            body = r.output.strip() or "(no output captured)"
            blocks.append(
                f"{header}\nCommand: `{r.command}`\n```\n{body}\n```"
            )
        return "\n\n".join(blocks)


def _skip_label(r: SensorResult) -> str:
    """``ruff skipped``, or with its reason for the sensors whose reason matters.

    A skipped test suite is the one skip a reader has to see the cause of: "the
    budget ran out" and "the test lock is held by ..." mean nothing was checked,
    and a bare "tests skipped" reads like a pass.
    """
    out = (r.output or "").strip()
    if r.name == _TESTS_SENSOR_NAME and out.startswith("skipped (") and out.endswith(")"):
        return f"{r.name} skipped: {out[len('skipped ('):-1]}"
    return f"{r.name} skipped"


def detect_stacks(repo_path: str | Path) -> list[str]:
    """Detect language stacks from marker files. Never raises."""
    root = Path(repo_path)
    stacks: list[str] = []
    try:
        if not root.is_dir():
            return stacks
        if _has_dotnet_markers(root):
            stacks.append("dotnet")
        if any((root / f).exists() for f in
               ("pyproject.toml", "requirements.txt", "setup.py")):
            stacks.append("python")
        if (root / "package.json").exists():
            stacks.append("node")
        if (root / "tsconfig.json").exists():
            stacks.append("typescript")
    except OSError:
        log.debug("Stack detection failed for %s", repo_path, exc_info=True)
    return stacks


def _has_dotnet_markers(root: Path, max_depth: int = 3) -> bool:
    """Any *.sln / *.csproj within depth, skipping worktrees/node_modules/.git."""
    def scan(d: Path, depth: int) -> bool:
        try:
            entries = list(d.iterdir())
        except OSError:
            return False
        for e in entries:
            if e.is_file() and e.suffix in (".sln", ".csproj"):
                return True
        if depth >= max_depth:
            return False
        for e in entries:
            if e.is_dir() and e.name not in _DETECT_SKIP_DIRS:
                if scan(e, depth + 1):
                    return True
        return False

    return scan(root, 1)


def _default_sensors(stacks: list[str]) -> list[dict]:
    # "auto": True marks these for the tool-availability pre-check (skip
    # quietly when the tool isn't installed). User-authored sensors.json
    # commands never get that check — they may start with shell builtins or
    # compound syntax (`cd x && ...`) that which() can't resolve, and an
    # explicitly configured sensor that can't launch should fail loudly.
    sensors: list[dict] = []
    if "dotnet" in stacks:
        # 600s: a fresh worktree may need a full NuGet restore.
        sensors.append({
            "name": "dotnet build",
            "command": "dotnet build --nologo -v q",
            "timeout_s": 600,
            "auto": True,
            # Hands back the compiler server and MSBuild nodes this build
            # started. They otherwise survive detached, holding gigabytes,
            # attached to no session — see _run_cleanup.
            "cleanup": "dotnet build-server shutdown",
        })
    if "python" in stacks:
        # ruff only if installed — no compileall fallback (walks venvs).
        # Critical-errors-only selection (syntax errors, invalid constructs,
        # undefined names): a repo that never adopted ruff must not fail its
        # chains on pre-existing style noise. Widen via .claude/sensors.json.
        sensors.append({
            "name": "ruff",
            "command": "ruff check --select E9,F63,F7,F82 .",
            "timeout_s": 180,
            "auto": True,
        })
    if "typescript" in stacks:
        sensors.append({
            "name": "tsc",
            "command": "npx tsc --noEmit",
            "timeout_s": 300,
            "auto": True,
        })
    return sensors


def _study_sensor(cwd: str | Path) -> dict | None:
    """The warn-only findings check for this worktree, or None.

    Looks in ``cwd``, not the main repo: a worktree forked before the repo had
    a study folder has nothing to check. Prefers the repo's own copy of the
    tool, since its records follow that copy's rules. ``-B``: a check must not
    leave bytecode in somebody's tree. Never blocking: a check that can stop
    work gets switched off. See docs/design/findings.md.
    """
    try:
        root = Path(cwd)
        if not (root / "study" / "config.toml").is_file():
            return None
        if (root / "tools" / "study").is_dir():
            if not (root / "tools" / "study" / "check.py").is_file():
                return None
            command = "python3 -B tools/study/check.py"
        elif _SHARED_STUDY_TOOL.is_file():
            command = f"python3 -B {shlex.quote(str(_SHARED_STUDY_TOOL))} check"
        else:
            return None
    except OSError:
        log.debug("Study sensor lookup failed in %s", cwd, exc_info=True)
        return None
    return {
        "name": "study check",
        "command": command,
        "timeout_s": _STUDY_TIMEOUT_S,
        "auto": True,
        "blocking": False,
    }


def load_test_config(repo_path: str | Path | None) -> dict | None:
    """The repo's test command from ``.claude/test.json``, or None.

    Read from the main repo, like ``sensors.json``, so a build branch cannot
    rewrite the gate it is about to be judged by. Two shapes count: a top-level
    ``"test"`` string, or ``"harnesses": {"all": ...}``. Anything else (a list,
    a dict of single harnesses, an empty string) is no test command at all.

    Returns ``{"command", "timeout_s", "blocking"}``. ``blocking`` is True only
    for ``"test_gate": "block"``: the default is warn, so turning the suite on
    for a repo can never start halting its chains on day one.
    """
    raw = read_repo_config(repo_path, "test.json")
    if not isinstance(raw, dict):
        return None
    command = raw.get("test")
    if not (isinstance(command, str) and command.strip()):
        harnesses = raw.get("harnesses")
        command = harnesses.get("all") if isinstance(harnesses, dict) else None
    if not (isinstance(command, str) and command.strip()):
        return None
    return {
        "command": command.strip(),
        "timeout_s": _safe_pos_int(raw.get("test_timeout_s"), _TESTS_DEFAULT_TIMEOUT_S),
        "blocking": raw.get("test_gate") == "block",
    }


def _tests_sensor(repo_path: str | Path | None) -> dict | None:
    """The repo's test suite as a sensor, or None when it names no command.

    No ``auto`` flag: a configured suite whose interpreter is missing must
    fail where the user can see it, not skip quietly. ``scope`` puts it in its
    own memory-capped cgroup scope, ``test_lock`` serializes it with every
    other suite run in the repo through the same lock the sessions' test
    hook takes (bot/claude/hooks/test_mutex.py).
    """
    cfg = load_test_config(repo_path)
    if cfg is None:
        return None
    return {
        "name": _TESTS_SENSOR_NAME,
        "command": cfg["command"],
        "timeout_s": cfg["timeout_s"],
        "blocking": cfg["blocking"],
        "scope": True,
        "test_lock": True,
    }


def _safe_pos_int(value, default: int) -> int:
    try:
        n = int(value)
        return n if n > 0 else default
    except (TypeError, ValueError):
        return default


def load_sensor_config(repo_path: str | Path | None) -> dict:
    """Read ``.claude/sensors.json`` from the main repo path.

    Returns ``{"sensors": list[dict] | None, "policy": str, "max_fix_rounds": int}``.
    ``sensors`` is None when the file is absent/malformed/empty — callers then
    fall back to stack auto-detection. Mirrors load_workflow_policy guardrails.
    """
    cfg = {
        "sensors": None,
        "policy": _DEFAULT_POLICY,
        "max_fix_rounds": _DEFAULT_MAX_FIX_ROUNDS,
    }
    raw = read_repo_config(repo_path, "sensors.json")
    if raw is None:
        return cfg
    try:
        sensors = raw.get("sensors")
        if isinstance(sensors, list) and sensors:
            valid = [
                s for s in sensors
                if isinstance(s, dict) and s.get("command")
            ]
            if valid:
                cfg["sensors"] = valid
        policy = raw.get("policy", _DEFAULT_POLICY)
        cfg["policy"] = policy if policy in ("block", "warn") else _DEFAULT_POLICY
        # 0 is meaningful here (report/halt immediately, no fix rounds), so
        # don't route through _safe_pos_int, which treats 0 as invalid.
        try:
            rounds = int(raw.get("max_fix_rounds", _DEFAULT_MAX_FIX_ROUNDS))
        except (TypeError, ValueError):
            rounds = _DEFAULT_MAX_FIX_ROUNDS
        cfg["max_fix_rounds"] = min(max(rounds, 0), 3)
    except Exception:
        log.debug("Malformed .claude/sensors.json at %s", repo_path, exc_info=True)
    return cfg


def _first_token(command: str) -> str | None:
    """First shell token of a command, or None if it has none."""
    try:
        return shlex.split(command, posix=False)[0].strip('"') or None
    except (ValueError, IndexError):
        return None


async def _kill_tree(proc: asyncio.subprocess.Process) -> None:
    """Kill a timed-out sensor and its children, then reap it.

    create_subprocess_shell wraps the command in a shell, so ``proc.kill()``
    alone would orphan the actual tool (e.g. a hung msbuild). On Windows,
    ``taskkill /T`` takes the whole tree down. Reaping prevents the pipe
    transport from leaking in the long-running bot.
    """
    try:
        if sys.platform == "win32" and proc.pid:
            killer = await asyncio.create_subprocess_exec(
                "taskkill", "/T", "/F", "/PID", str(proc.pid),
                stdout=asyncio.subprocess.DEVNULL,
                stderr=asyncio.subprocess.DEVNULL,
            )
            await asyncio.wait_for(killer.wait(), timeout=10)
        elif proc.pid:
            # start_new_session=True made the shell a group leader; killing
            # the group takes the shell's children (the actual tool) with it.
            import os
            import signal
            try:
                os.killpg(proc.pid, signal.SIGKILL)
            except (ProcessLookupError, PermissionError):
                proc.kill()
    except (asyncio.TimeoutError, ProcessLookupError, OSError):
        pass
    try:
        await asyncio.wait_for(proc.wait(), timeout=5)
    except (asyncio.TimeoutError, ProcessLookupError):
        pass


async def _run_cleanup(spec: dict, cwd: str) -> None:
    """Run a sensor's ``cleanup`` command, if it has one. Never raises.

    Exists for one specific and expensive habit: `dotnet build` deliberately
    leaves a Roslyn compiler server and MSBuild worker nodes running after it
    finishes, detached, so the next build is faster. They are reparented to
    PID 1, which puts them outside every process tree the memory guard walks
    while leaving them charged to the bot's cgroup — in the kernel's task table
    from the 2026-08-21 OOM a `dotnet` at 4.10 GB was the second-largest
    process on the entire machine, owned by nobody. A chain's sensor step is a
    guaranteed spawner of these, and it also
    knows exactly when it is done with them, so it is the cheapest possible
    place to clean up.

    The reaper in bot/claude/memory.py is the general fix and still catches
    these when a session (rather than a sensor) starts them. This just means
    the common case never gets there. Output and exit code are discarded: a
    cleanup that fails leaves things exactly as they were before, which is the
    status quo, not a regression worth reporting into a build's feedback.
    """
    command = str(spec.get("cleanup") or "").strip()
    if not command:
        return
    try:
        proc = await asyncio.create_subprocess_shell(
            command,
            cwd=cwd,
            stdout=asyncio.subprocess.DEVNULL,
            stderr=asyncio.subprocess.DEVNULL,
            start_new_session=(sys.platform != "win32"),
        )
        try:
            await asyncio.wait_for(proc.wait(), timeout=_CLEANUP_TIMEOUT_S)
        except asyncio.TimeoutError:
            await _kill_tree(proc)
    except Exception:
        log.debug("Sensor cleanup %r failed", command, exc_info=True)


def _lock_applies(repo_path: str | None) -> bool:
    """Whether the shared test lock is in force for this repo."""
    from bot import config
    from bot.claude.hooks import test_mutex

    if not repo_path or not config.TEST_MUTEX_ENABLED:
        return False
    try:
        return test_mutex.enabled_for(repo_path)
    except Exception:
        log.debug("Test lock config unreadable for %s", repo_path, exc_info=True)
        return False


async def _wait_for_test_lock(cwd: str, repo_path: str, command: str, wait_s: float) -> bool:
    """Take the repo's test lock for ``cwd``, polling up to ``wait_s``. Never raises.

    A lock that cannot be read or written counts as taken, the same fail-open
    the session hook uses: the lock exists to share the machine, and wedging a
    chain on it would be worse than two suites at once.
    """
    from bot.claude.hooks import test_mutex

    deadline = time.monotonic() + max(wait_s, 0.0)
    while True:
        try:
            # Off the event loop: a stale-lock steal sleeps between its retries.
            if await asyncio.to_thread(test_mutex.try_acquire, cwd, repo_path, command):
                return True
        except Exception:
            log.debug("Test lock acquire errored for %s", cwd, exc_info=True)
            return True
        left = deadline - time.monotonic()
        if left <= 0:
            return False
        await asyncio.sleep(min(_TEST_LOCK_POLL_S, max(left, 0.1)))


def _test_lock_holder(repo_path: str) -> str:
    """Who holds the repo's test lock, e.g. "session `t-1` (running 3m)"."""
    from bot.claude.hooks import test_mutex

    try:
        return test_mutex.holder_text(repo_path)
    except Exception:
        return "another session"


def _release_test_lock(cwd: str, repo_path: str) -> None:
    from bot.claude.hooks import test_mutex

    try:
        test_mutex.release(cwd, repo_path)
    except Exception:
        log.debug("Test lock release errored for %s", cwd, exc_info=True)


def _skipped(spec: dict, reason: str) -> SensorResult:
    """A result for a sensor that never ran. A skip never fails a report."""
    return SensorResult(
        name=str(spec.get("name") or spec.get("command", "sensor")),
        command=str(spec.get("command", "")), status="skipped",
        output=f"skipped ({reason})", blocking=bool(spec.get("blocking", True)),
    )


async def _run_one(
    spec: dict, cwd: str, budget_left: float,
    repo_path: str | None = None, instance_id: str | None = None,
) -> SensorResult:
    """Run one sensor, then release anything it left running."""
    locked = False
    if spec.get("test_lock") and _lock_applies(repo_path):
        started = time.monotonic()
        wait_s = min(_TEST_LOCK_WAIT_S, max(budget_left - 1.0, 0.0))
        locked = await _wait_for_test_lock(cwd, repo_path, str(spec.get("command", "")), wait_s)
        if not locked:
            return _skipped(spec, f"the test lock is held by {_test_lock_holder(repo_path)}")
        budget_left -= time.monotonic() - started
        if budget_left <= 1.0:
            _release_test_lock(cwd, repo_path)
            return _skipped(spec, "budget exhausted")
    try:
        result = await _run_one_inner(spec, cwd, budget_left, instance_id)
        # Skipped means the tool was never invoked, so there is nothing it could
        # have left behind, and on a machine without dotnet the cleanup command
        # would not exist either.
        if result.status != "skipped":
            await _run_cleanup(spec, cwd)
        return result
    finally:
        if locked:
            _release_test_lock(cwd, repo_path)


async def _scoped_argv(command: str, instance_id: str | None) -> list[str] | None:
    """``sh -c command`` inside its own cgroup scope, or None to run it bare.

    The scope gives a test suite the same memory ceiling a session has, so a
    runaway suite is capped on its own instead of counting against the bot.
    None (plain shell) on Windows, without an instance id, or wherever scopes
    do not work: the suite still runs, just as it would have before.
    """
    if sys.platform == "win32" or not instance_id:
        return None
    try:
        from bot.claude import cgroups

        if not await cgroups.ensure_scope_support():
            return None
        return cgroups.wrap_command(
            ["/bin/sh", "-c", command], instance_id, cgroups.new_scope_unit(instance_id),
        )
    except Exception:
        log.debug("Sensor scope wrap failed, running unscoped", exc_info=True)
        return None


async def _run_one_inner(
    spec: dict, cwd: str, budget_left: float, instance_id: str | None = None,
) -> SensorResult:
    name = str(spec.get("name") or spec.get("command", "sensor"))
    command = str(spec.get("command", ""))
    blocking = bool(spec.get("blocking", True))
    timeout_s = min(
        float(_safe_pos_int(spec.get("timeout_s"), _DEFAULT_TIMEOUT_S)),
        max(budget_left, 1.0),
    )

    tool = _first_token(command)
    if tool is None:
        return SensorResult(
            name=name, command=command, status="skipped",
            output="skipped (empty command)", blocking=blocking,
        )
    # Availability pre-check only for auto-detected sensors: their optional
    # tools should skip quietly. Custom sensors.json commands always run —
    # a launch failure there is real, actionable feedback.
    if spec.get("auto") and shutil.which(tool) is None:
        return SensorResult(
            name=name, command=command, status="skipped",
            output=f"skipped ({tool} not installed)",
            blocking=blocking,
        )

    try:
        argv = await _scoped_argv(command, instance_id) if spec.get("scope") else None
        if argv:
            # systemd-run --scope execs the command in place, so the pid is
            # still the group leader _kill_tree signals.
            proc = await asyncio.create_subprocess_exec(
                *argv,
                cwd=cwd,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.STDOUT,
                start_new_session=True,
            )
        else:
            proc = await asyncio.create_subprocess_shell(
                command,
                cwd=cwd,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.STDOUT,
                # POSIX: own process group so a timeout can kill the whole tree
                # (Windows uses taskkill /T instead, see _kill_tree).
                start_new_session=(sys.platform != "win32"),
            )
        try:
            out, _ = await asyncio.wait_for(proc.communicate(), timeout=timeout_s)
        except asyncio.TimeoutError:
            await _kill_tree(proc)
            return SensorResult(
                name=name, command=command, status="timeout",
                output=f"timed out after {int(timeout_s)}s",
                blocking=blocking,
            )
        text = (out or b"").decode("utf-8", errors="replace")
        if len(text) > _OUTPUT_CAP:
            text = "…(truncated)…\n" + text[-_OUTPUT_CAP:]
        status = "pass" if proc.returncode == 0 else "fail"
        return SensorResult(
            name=name, command=command, status=status,
            exit_code=proc.returncode, output=text,
            blocking=blocking,
        )
    except Exception as exc:  # never let a sensor take down the chain
        log.debug("Sensor %r errored", name, exc_info=True)
        return SensorResult(
            name=name, command=command, status="error",
            output=f"{type(exc).__name__}: {exc}",
            blocking=blocking,
        )


async def run_sensors(
    cwd: str, repo_path: str | None, total_budget_s: float | None = None,
    instance_id: str | None = None,
) -> SensorReport:
    """Run all configured sensors sequentially in ``cwd``. Never raises.

    Sequential on purpose: sensors may compete for the same build/obj dirs.
    ``total_budget_s`` caps wall time across all sensors; sensors that don't
    fit the remaining budget are marked skipped. ``instance_id`` names the
    cgroup scope the test suite runs in; without one it runs unscoped.
    """
    from bot import config

    if total_budget_s is None:
        total_budget_s = float(config.SENSOR_TOTAL_BUDGET_SECS)

    cfg = load_sensor_config(repo_path)
    specs = cfg["sensors"]
    if specs is None:
        specs = _default_sensors(detect_stacks(cwd))
    # Outside that branch: a repo's sensors.json replaces the auto-detected
    # sensors, and has no reason to know about this one.
    study = _study_sensor(cwd)
    if study:
        specs = [*specs, study]
    # Last, because it is the slowest and the cheap checks should get their
    # say first. A sensors.json sensor named "tests" is the repo's own word on
    # how to run them, so it wins over test.json.
    if not any(str(sp.get("name") or "") == _TESTS_SENSOR_NAME for sp in specs):
        tests = _tests_sensor(repo_path)
        if tests:
            specs = [*specs, tests]

    report = SensorReport()
    deadline = time.monotonic() + total_budget_s
    for spec in specs:
        budget_left = deadline - time.monotonic()
        if budget_left <= 1.0:
            report.results.append(_skipped(spec, "budget exhausted"))
            continue
        try:
            report.results.append(
                await _run_one(spec, cwd, budget_left, repo_path, instance_id)
            )
        except Exception as exc:  # uphold the never-raise contract
            log.warning("Sensor spec %r crashed the runner: %s", spec, exc)
            report.results.append(SensorResult(
                name=str(spec.get("name") or "sensor"),
                command=str(spec.get("command", "")),
                status="error", output=f"{type(exc).__name__}: {exc}",
                blocking=bool(spec.get("blocking", True)),
            ))
    return report
