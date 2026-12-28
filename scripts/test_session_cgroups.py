#!/usr/bin/env python3
"""Regression test: a session gets its own cgroup, and the bot survives it.

The 2026-09-21 incident in one sentence: systemd-oomd SIGKILLed
claude-bot.service because the slice it lives in was stalling at 94.76%
against an 80% kill limit, and every process every session had spawned was
inside that one unit, so the smallest thing oomd could choose was "the
supervisor and all twelve live conversations". The same unit had been killed
that way on 14 and 20 September.

The structural answer is to give oomd a session-sized victim to choose. Each
session is spawned through ``systemd-run --user --scope`` into
``claudesessions.slice``, a top-level slice beside app.slice with
CPUWeight=idle (it was ``app-claudesessions.slice`` inside app.slice until
2026-12-09), the supervisor carries ``ManagedOOMPreference=avoid``, and the
sessions slice is armed one rung tighter than every other user slice so a
session is oomd's first victim.

Everything here is about the properties that make that safe rather than
merely clever, because the machine this runs on is the user's desktop and a
session that cannot start is worse than a session that runs unprotected:

  * the wrapper is a prefix on the command and nothing else, so the process
    asyncio gets back is still the bot's own child -- ``--scope`` execs in the
    caller's context where ``--unit`` would hand the job to the service
    manager and return a pid that is nobody's child, breaking the stream-json
    reader, the kill path and the watchdog at once
  * a machine without systemd, without systemd-run, or with scopes switched
    off runs sessions exactly as it did before, and says so once
  * ``terminate()`` through a scope still produces a returncode that
    ``runner.is_kill_shape`` recognises, or every Kill and Steer renders as a
    red FAILED card and can be restarted on the backup subscription
  * the per-session ceilings are only ever written into a cgroup that really
    is that session's scope, because the failure mode of getting that wrong is
    a 6 GB ``memory.high`` on the supervisor
  * the orphan scan still sees reparented build daemons, which now sit in a
    scope the bot's own ``cgroup.procs`` will never list

Run:  python scripts/test_session_cgroups.py
"""

from __future__ import annotations

import _bootstrap  # noqa: F401  -- relaunches under .venv if deps are missing

import ast
import asyncio
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from bot import config
from bot.claude import cgroups, memory
from bot.claude import runner as runner_mod


def _check_wrapper_shape(failures: list[str]) -> None:
    """What the command becomes, and what it must never become."""
    saved = cgroups._scope_supported
    try:
        cgroups._scope_supported = False
        plain = cgroups.wrap_command(["claude", "-p"], "t-1")
        if plain != ["claude", "-p"]:
            failures.append(
                f"with scopes unsupported the command was still rewritten: {plain}"
            )

        cgroups._scope_supported = True
        wrapped = cgroups.wrap_command(["claude", "-p", "--resume", "abc"], "t-42")
        if wrapped[0] != "systemd-run":
            failures.append(f"the wrapper does not start with systemd-run: {wrapped[0]}")
        if "--scope" not in wrapped:
            failures.append(
                "the wrapper does not pass --scope. --unit would hand the "
                "command to the service manager and give back a pid that is "
                "nobody's child, which breaks the stream-json reader, the kill "
                "path and the watchdog at once"
            )
        if f"--slice={config.SESSION_SLICE}" not in wrapped:
            failures.append(f"the wrapper does not name the sessions slice: {wrapped}")
        sep = wrapped.index("--")
        if wrapped[sep + 1:] != ["claude", "-p", "--resume", "abc"]:
            failures.append(
                f"the wrapped payload was altered: {wrapped[sep + 1:]}"
            )
        # The ceilings ride on the command line as unit properties. A direct
        # cgroup write is wiped by the next daemon-reload (verified live on
        # 2026-10-08), so this is the only form that lasts.
        want_props = []
        if config.SESSION_MEM_HIGH_MB > 0:
            want_props.append(f"MemoryHigh={config.SESSION_MEM_HIGH_MB}M")
        if config.SESSION_MEM_HARD_MB > 0:
            want_props.append(f"MemoryMax={config.SESSION_MEM_HARD_MB}M")
        head = wrapped[:sep]
        for prop in want_props:
            if prop not in head or head[head.index(prop) - 1] != "-p":
                failures.append(
                    f"the wrapper does not pass -p {prop} before the payload: "
                    f"{head}. Without it the ceiling exists only as a cgroup "
                    "write that the next daemon-reload resets to max"
                )
        saved_high = config.SESSION_MEM_HIGH_MB
        try:
            config.SESSION_MEM_HIGH_MB = 0
            zero = cgroups.wrap_command(["claude"], "t-43")
            if any(a.startswith("MemoryHigh=") for a in zero):
                failures.append(
                    "SESSION_MEM_HIGH_MB=0 still passed a MemoryHigh property; "
                    "0 means leave that limit unset"
                )
        finally:
            config.SESSION_MEM_HIGH_MB = saved_high
        if "--collect" not in wrapped:
            failures.append(
                "the scope is not --collect, so every finished session leaves "
                "a loaded unit behind and the names accumulate"
            )

        # The unit name has to be derived from the instance id, or two
        # concurrent sessions collide and the second one fails to start.
        a = cgroups.scope_unit_name("t-8658")
        b = cgroups.scope_unit_name("q-18347")
        if a == b:
            failures.append("two instance ids produced the same scope unit name")
        for name in (a, b):
            if not name.endswith(".scope"):
                failures.append(f"scope unit name {name!r} does not end in .scope")
        if "t-8658" not in a:
            failures.append(
                f"the scope name {a!r} does not carry the instance id, so "
                "systemd-cgls cannot be read next to bot.log"
            )
        # A hostile id must not be able to inject arguments or path segments.
        nasty = cgroups.scope_unit_name("../../etc/passwd x --property=Foo")
        if "/" in nasty or " " in nasty:
            failures.append(f"an unsafe instance id produced {nasty!r}")
    finally:
        cgroups._scope_supported = saved


async def _check_stop_order(failures: list[str]) -> None:
    """The bot stops before its sessions, and a refusal costs only the order."""
    saved = (cgroups._scope_supported, cgroups._stop_order,
             memory._own_cgroup_path, cgroups.subprocess.run, config.SESSION_SCOPES_ENABLED)
    calls: list[list[str]] = []
    refuse: tuple[str, ...] = ()

    def fake_run(cmd, **_kwargs):
        calls.append(list(cmd))
        bad = [a for a in cmd if a.startswith(refuse)] if refuse else []
        return cgroups.subprocess.CompletedProcess(
            cmd, 1 if bad else 0, b"", b"Unknown assignment: x" if bad else b"")

    def orders(cmd: list[str]) -> list[str]:
        return [a for a in cmd[:cmd.index("--")] if a.startswith("Before=")]

    async def probe(own: Path, refused: tuple[str, ...] = ()) -> tuple[bool, list[str]]:
        nonlocal refuse
        refuse = refused
        calls.clear()
        memory._own_cgroup_path = lambda: own   # type: ignore[assignment]
        ok, _why = await cgroups._probe_scope()
        cgroups._scope_supported = ok
        return ok, orders(cgroups.wrap_command(["claude", "--"], "t-1") if ok else ["--"])

    try:
        config.SESSION_SCOPES_ENABLED = True
        cgroups.subprocess.run = fake_run   # type: ignore[assignment]
        service = Path("/sys/fs/cgroup/user.slice/app.slice/some-bot.service")
        if await probe(service) != (True, ["Before=some-bot.service"]):
            failures.append("a session's scope is not ordered to stop after the bot's service")
        if len(calls) != 1 or orders(calls[0]) != ["Before=some-bot.service"]:
            failures.append(f"the probe does not try the order a session is started with: {calls}")

        if await probe(service, ("Before=",)) != (True, []):
            failures.append("a systemd that refuses the order did not fall back to scopes without it")
        if len(calls) != 2:
            failures.append(f"a refused order was probed {len(calls)} time(s), wanted 2")
        if (await probe(service, ("--slice=",)))[0]:
            failures.append("a systemd that refuses scopes altogether was called usable")

        if await probe(Path("/sys/fs/cgroup/user.slice/app.slice/terminal.scope")) != (True, []):
            failures.append("a bot that is no service still orders its sessions")
        if len(calls) != 1:
            failures.append("a bot that is no service probed twice")
    finally:
        (cgroups._scope_supported, cgroups._stop_order, memory._own_cgroup_path,
         cgroups.subprocess.run, config.SESSION_SCOPES_ENABLED) = saved


def _check_probe_seam(failures: list[str]) -> None:
    """The probe must not look like a session spawn.

    The runner spawns sessions through ``asyncio.create_subprocess_exec`` and
    every harness that counts spawns patches it. A probe sharing that seam is
    counted as a session start -- which is exactly how a one-shot ``true``
    turned into a phantom third attempt in the memory-guard suite.
    """
    src = (Path(__file__).resolve().parents[1] / "bot" / "claude" / "cgroups.py")
    tree = ast.parse(src.read_text(encoding="utf-8"))
    # The name is searched for in the *syntax*, not in the file's characters.
    # The reason this module avoids the API is written down beside the code
    # that avoids it, naming it, so a substring search over the source reports
    # the explanation as the offence -- it did, twice, once from a comment and
    # once from a docstring, which is what a `#`-stripping pass cannot catch.
    called = {
        node.attr for node in ast.walk(tree) if isinstance(node, ast.Attribute)
    } | {
        node.id for node in ast.walk(tree) if isinstance(node, ast.Name)
    }
    if "create_subprocess_exec" in called:
        failures.append(
            "cgroups.py spawns through asyncio.create_subprocess_exec, the "
            "same seam the runner uses for sessions; a diagnostic sharing it "
            "is recorded as a session start"
        )


def _check_adoption_offpath(failures: list[str]) -> None:
    """Adoption must not be awaited in front of reading the CLI's output.

    The wait is bounded by SESSION_SCOPE_ADOPT_SECS, and that budget is
    sized for a *loaded* service manager (measured at 4.8s on this box,
    against 50ms on an idle one), so it is far longer than any spawn should
    stall for. It is affordable only because it runs as its own task. An
    inline `await cgroups.adopt_session(...)` in the spawn path puts the
    whole budget in front of every session's first byte, which is the
    tempting shape: it is four lines shorter and passes every test.
    """
    # The runner is a package; scan every module of it as one tree.
    pkg = Path(__file__).resolve().parents[1] / "bot" / "claude" / "runner"
    tree = ast.Module(body=[
        node for src in sorted(pkg.glob("*.py"))
        for node in ast.parse(src.read_text(encoding="utf-8")).body
    ], type_ignores=[])
    for fn in ast.walk(tree):
        if not isinstance(fn, (ast.FunctionDef, ast.AsyncFunctionDef)):
            continue
        if fn.name == "_adopt_session_scope":
            continue
        for node in ast.walk(fn):
            if (
                isinstance(node, ast.Call)
                and isinstance(node.func, ast.Attribute)
                and node.func.attr == "adopt_session"
            ):
                failures.append(
                    f"runner.{fn.name} calls adopt_session directly; the "
                    "wait belongs in _adopt_session_scope, off the path "
                    "that reads the session's output"
                )
                break


async def _check_scope_disabled_path(failures: list[str]) -> None:
    """Switching scopes off has to be a complete, quiet fallback."""
    saved_flag = config.SESSION_SCOPES_ENABLED
    saved_state = (cgroups._scope_supported, cgroups._scope_reason)
    try:
        config.SESSION_SCOPES_ENABLED = False
        cgroups._scope_supported = None
        cgroups._scope_reason = ""
        ok = await cgroups.ensure_scope_support()
        if ok:
            failures.append("scopes probed as available while switched off")
        used, why = cgroups.scope_status()
        if used or "disabled" not in why:
            failures.append(f"the disabled reason was not recorded: {why!r}")
        if cgroups.wrap_command(["claude"], "t-1") != ["claude"]:
            failures.append("a disabled probe still rewrote the command")
        if cgroups.session_slice_path() is not None:
            failures.append(
                "a disabled probe still reported a sessions slice, so the "
                "orphan scan would walk a cgroup nothing runs in"
            )
        if cgroups.slice_headroom_mb() is not None:
            failures.append(
                "a disabled probe reported slice headroom; admission would "
                "gate on a number measured from nothing"
            )
    finally:
        config.SESSION_SCOPES_ENABLED = saved_flag
        cgroups._scope_supported, cgroups._scope_reason = saved_state


# The exact refusal t-8920 died on (2026-10-06 22:52:48), resuming after an
# autocompact thrash while its previous attempt's scope was still loaded.
_T8920_REFUSAL = (
    "Failed to start transient scope unit: Unit claude-session-t-8920.scope "
    "was already loaded or has a fragment file."
)


async def _check_unique_unit_per_spawn(failures: list[str]) -> None:
    """Every spawn gets its own scope name, and adoption looks for that one.

    One instance spawns the CLI several times in a run (thrash resume,
    overflow resume, account failover), and the previous attempt's scope can
    still be loaded when the next one starts. With the name derived from the
    instance id alone, t-8920's resume was refused by systemd-run, and the
    refusal was then read as the account failing.
    """
    a = cgroups.new_scope_unit("t-8920")
    b = cgroups.new_scope_unit("t-8920")
    if a == b:
        failures.append(
            "two spawns of one instance produced the same scope name; the "
            "second is refused while the first is still loaded (t-8920)"
        )
    for name in (a, b):
        if not name.endswith(".scope") or "t-8920" not in name:
            failures.append(
                f"per-spawn scope name {name!r} lost the .scope suffix or the "
                "instance id"
            )

    saved = cgroups._scope_supported
    try:
        cgroups._scope_supported = True
        wrapped = cgroups.wrap_command(["claude", "-p"], "t-8920", unit=a)
        if f"--unit={a}" not in wrapped:
            failures.append(
                f"wrap_command ignored the unit it was handed: {wrapped}"
            )
    finally:
        cgroups._scope_supported = saved

    # Adoption must look for the name the spawn used. A cgroup carrying the
    # bare per-instance name is someone else's scope, not this spawn's.
    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        saved_pid = cgroups.cgroup_of_pid
        saved_state = (cgroups._scope_supported, cgroups._scope_stale)
        cgroups._scope_supported = True
        try:
            used = root / a
            used.mkdir()
            (used / "memory.high").write_text("max", encoding="utf-8")
            (used / "memory.max").write_text("max", encoding="utf-8")
            cgroups.cgroup_of_pid = lambda pid: used   # type: ignore[assignment]
            cg = await cgroups.adopt_session(1234, "t-8920", unit=a)
            if cg is None:
                failures.append(
                    "a session in the scope its spawn named was not adopted"
                )
            other = root / cgroups.scope_unit_name("t-8920")
            other.mkdir()
            cgroups.cgroup_of_pid = lambda pid: other  # type: ignore[assignment]
            cg = await cgroups.adopt_session(1234, "t-8920", timeout_s=0.0, unit=a)
            if cg is not None:
                failures.append(
                    "adoption accepted a scope whose name is not the one this "
                    "spawn was given"
                )
        finally:
            cgroups.cgroup_of_pid = saved_pid   # type: ignore[assignment]
            cgroups._scope_supported, cgroups._scope_stale = saved_state

    # The runner must hand one generated name to both ends. Checked in the
    # syntax: the spawn function's wrap_command(unit=X) and the
    # _adopt_session_scope(..., X) it schedules must name the same variable,
    # and _adopt_session_scope must pass its unit on to adopt_session.
    # The runner is a package; scan every module of it as one tree.
    pkg = Path(__file__).resolve().parents[1] / "bot" / "claude" / "runner"
    tree = ast.Module(body=[
        node for src in sorted(pkg.glob("*.py"))
        for node in ast.parse(src.read_text(encoding="utf-8")).body
    ], type_ignores=[])
    wrap_units: set[str] = set()
    adopt_units: set[str] = set()
    forwards_unit = False
    for fn in ast.walk(tree):
        if not isinstance(fn, (ast.FunctionDef, ast.AsyncFunctionDef)):
            continue
        for node in ast.walk(fn):
            if not (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)):
                continue
            attr = node.func.attr
            if attr == "wrap_command":
                for kw in node.keywords:
                    if kw.arg == "unit" and isinstance(kw.value, ast.Name):
                        wrap_units.add(kw.value.id)
            elif attr == "_adopt_session_scope" and len(node.args) >= 3:
                # A name of its own, or the field the spawn plan carries it in.
                if isinstance(node.args[2], ast.Name):
                    adopt_units.add(node.args[2].id)
                elif isinstance(node.args[2], ast.Attribute):
                    adopt_units.add(node.args[2].attr)
            elif attr == "adopt_session" and fn.name == "_adopt_session_scope":
                forwards_unit = any(kw.arg == "unit" for kw in node.keywords)
    if not wrap_units:
        failures.append(
            "the runner wraps the session command without naming the unit, "
            "so every spawn of one instance reuses one scope name"
        )
    elif not (wrap_units & adopt_units):
        failures.append(
            f"the runner wraps with unit {sorted(wrap_units)} but adopts "
            f"{sorted(adopt_units) or 'nothing'}; adoption would wait out its "
            "budget looking for a scope that never existed"
        )
    if not forwards_unit:
        failures.append(
            "_adopt_session_scope does not pass the spawn's unit on to "
            "adopt_session"
        )

    # A scope refusal is ours, not the account's.
    from bot.claude import parser
    if not parser.is_account_agnostic_error(_T8920_REFUSAL):
        failures.append(
            "systemd-run refusing the scope reads as an account failure, so "
            "the no-turns heuristic fails a good account over (t-8920)"
        )


async def _check_adoption_identity(failures: list[str]) -> None:
    """Ceilings are written into the session's scope, or into nothing at all."""
    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        # A cgroup that is NOT the session's scope: the shape of a spawn where
        # systemd-run failed and the child stayed in the bot's own cgroup.
        wrong = root / "claude-bot.service"
        wrong.mkdir()
        saved = cgroups.cgroup_of_pid
        saved_state = (cgroups._scope_supported, cgroups._scope_stale)
        cgroups._scope_supported = True
        try:
            cgroups.cgroup_of_pid = lambda pid: wrong   # type: ignore[assignment]
            got = await cgroups.adopt_session(1234, "t-99", timeout_s=0.0)
            if got is not None:
                failures.append(
                    "a session that did not land in its own scope was adopted "
                    "anyway; this writes a per-session memory ceiling onto the "
                    "supervisor's cgroup"
                )
            if (wrong / "memory.high").exists() or (wrong / "memory.max").exists():
                failures.append(
                    "a ceiling was written into a cgroup that is not the "
                    "session's scope"
                )

            # A scope systemd has already applied its properties to. Adoption
            # reads them back and writes nothing: a direct write into a
            # systemd-owned cgroup lasts only until the next daemon-reload.
            want_high = config.SESSION_MEM_HIGH_MB * 1024 * 1024
            want_max = config.SESSION_MEM_HARD_MB * 1024 * 1024
            right = root / cgroups.scope_unit_name("t-99")
            right.mkdir()
            (right / "memory.high").write_text(f"{want_high}\n", encoding="utf-8")
            (right / "memory.max").write_text(f"{want_max}\n", encoding="utf-8")
            cgroups.cgroup_of_pid = lambda pid: right   # type: ignore[assignment]
            cg = await cgroups.adopt_session(1234, "t-99")
            if cg is None:
                failures.append("a session in its own scope was not adopted")
            else:
                want_applied = (
                    f"high={config.SESSION_MEM_HIGH_MB / 1024:.1f}GB",
                    f"max={config.SESSION_MEM_HARD_MB / 1024:.1f}GB",
                )
                if cg.applied != want_applied:
                    failures.append(
                        f"the applied ceilings read back as {cg.applied}, "
                        f"expected {want_applied}"
                    )

                # A scope carrying no ceiling must be reported as carrying
                # none, and must not be written to: the log has to say what
                # is in force, not what was asked for.
                bare = root / "bare.scope"
                bare.mkdir()
                (bare / "memory.high").write_text("max\n", encoding="utf-8")
                (bare / "memory.max").write_text("max\n", encoding="utf-8")
                bare_cg = cgroups._read_ceilings(bare, "bare.scope")
                if bare_cg.applied:
                    failures.append(
                        f"a scope reading max was reported as {bare_cg.applied}"
                    )
                for name in ("memory.high", "memory.max"):
                    if (bare / name).read_text().strip() != "max":
                        failures.append(
                            f"adoption wrote {name} directly; the ceilings "
                            "belong in the systemd-run properties"
                        )
                # The per-session figure the tree walker cannot produce.
                (right / "memory.current").write_text(
                    str(3 * 1024 * 1024 * 1024), encoding="utf-8",
                )
                if cg.current_mb() != 3072.0:
                    failures.append(
                        f"memory.current read back as {cg.current_mb()!r}MB, "
                        "expected 3072.0"
                    )
                # An unreadable figure is None, never 0: a 0 reads as "this
                # session holds nothing" and would hide a runaway.
                (right / "memory.current").unlink()
                if cg.current_mb() is not None:
                    failures.append(
                        "an unreadable memory.current came back as a number"
                    )
                # No cgroup.kill (pre-5.14 kernel) has to answer False so the
                # caller falls back to walking the tree.
                if cg.kill():
                    failures.append(
                        "kill() claimed success with no cgroup.kill file; the "
                        "caller would skip the tree walk that is the whole "
                        "mechanism on an older kernel"
                    )
                (right / "cgroup.kill").write_text("", encoding="utf-8")
                if not cg.kill():
                    failures.append("kill() failed against a writable cgroup.kill")

            # The scope does not exist yet at the instant the spawn returns.
            # systemd-run registers the transient unit over D-Bus and only
            # then execs, so a single read at t=0 sees the bot's own cgroup
            # and rejects it on identity -- indistinguishable from "no scope",
            # which silently costs every session its ceilings, its cgroup
            # accounting and its atomic kill. Measured on this machine as
            # "arrives by 50ms"; adoption has to wait for it.
            cgroups._scope_stale = False
            seen = {"n": 0}

            def _late(pid: int) -> Path:
                seen["n"] += 1
                return right if seen["n"] > 3 else wrong

            cgroups.cgroup_of_pid = _late               # type: ignore[assignment]
            # A live pid, because adoption stops early for a process that has
            # already exited: one that is gone is finished, not late, and
            # there is nothing to conclude about the machine from it.
            cg = await cgroups.adopt_session(os.getpid(), "t-99", timeout_s=5.0)
            if cg is None:
                failures.append(
                    "a scope that formed a few milliseconds after the spawn "
                    "was never adopted; this is what systemd-run actually "
                    "does, so no session would ever get its ceilings"
                )
            if cgroups._scope_stale:
                failures.append(
                    "a successful late adoption invalidated the scope probe"
                )

            # Giving up has to distrust the cached probe: a wrapped session
            # that never reaches a scope is the shape of a wedged service
            # manager, where systemd-run blocks forever and every later spawn
            # would hang the same way.
            cgroups.cgroup_of_pid = lambda pid: wrong   # type: ignore[assignment]
            cgroups._scope_stale = False
            await cgroups.adopt_session(os.getpid(), "t-99", timeout_s=0.0)
            if not cgroups._scope_stale:
                failures.append(
                    "a session that never reached its scope left the cached "
                    "probe answer trusted; a wedged service manager would "
                    "hang every later spawn in systemd-run"
                )
        finally:
            cgroups.cgroup_of_pid = saved               # type: ignore[assignment]
            cgroups._scope_supported, cgroups._scope_stale = saved_state


def _check_orphan_roots(failures: list[str]) -> None:
    """The reclaim path still sees what moved out of the bot's own cgroup."""
    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        (root / "cgroup.procs").write_text("11\n12\n", encoding="utf-8")
        nested = root / "child.scope"
        nested.mkdir()
        (nested / "cgroup.procs").write_text("13\n", encoding="utf-8")

        saved = memory._own_cgroup_path
        try:
            memory._own_cgroup_path = lambda: root      # type: ignore[assignment]
            base = set(memory.cgroup_pids())
            if base != {11, 12, 13}:
                failures.append(
                    f"the cgroup scan missed nested scopes: {sorted(base)}"
                )
        finally:
            memory._own_cgroup_path = saved             # type: ignore[assignment]

        # An extra root is folded in, which is how a Roslyn server left behind
        # in a finished session's scope is still found.
        other = root.parent / "elsewhere"
        other.mkdir(exist_ok=True)
        (other / "cgroup.procs").write_text("21\n", encoding="utf-8")
        try:
            memory._own_cgroup_path = lambda: root      # type: ignore[assignment]
            with_extra = set(memory.cgroup_pids((other,)))
            if 21 not in with_extra:
                failures.append(
                    "an extra cgroup root was not scanned, so a build daemon "
                    "left behind in a finished session's scope is invisible to "
                    "the reclaim path"
                )
        finally:
            memory._own_cgroup_path = saved             # type: ignore[assignment]
            shutil.rmtree(other, ignore_errors=True)


def _check_slice_lookup(failures: list[str]) -> None:
    """The sessions slice is found by asking systemd, not by deriving it.

    It used to be "the bot's parent slice plus the slice name", which broke
    the day the slice moved to the top level and would have broken anyway
    whenever the bot ran outside claude-bot.service. The lookup is cached so
    the event-loop readers do not shell out per admission check.
    """
    import subprocess as _sp
    saved_run, saved_which = _sp.run, cgroups.shutil.which
    saved_cache = dict(cgroups._unit_cgroup_cache)
    calls: list[list[str]] = []
    with tempfile.TemporaryDirectory() as td:
        fake_root = Path(td)
        rel = "user.slice/user-1000.slice/user@1000.service/claudesessions.slice"
        (fake_root / rel).mkdir(parents=True)
        saved_root = cgroups._CGROUP_ROOT

        class _Res:
            returncode = 0
            stdout = "/" + rel + "\n"

        def _fake_run(cmd, **kwargs):
            calls.append(list(cmd))
            return _Res()

        try:
            cgroups._CGROUP_ROOT = fake_root
            cgroups._unit_cgroup_cache.clear()
            cgroups.shutil.which = lambda name: "/usr/bin/" + name  # type: ignore[assignment]
            _sp.run = _fake_run                                       # type: ignore[assignment]
            got = cgroups.unit_cgroup_path("claudesessions.slice")
            again = cgroups.unit_cgroup_path("claudesessions.slice")
        finally:
            _sp.run = saved_run                                       # type: ignore[assignment]
            cgroups.shutil.which = saved_which                        # type: ignore[assignment]
            cgroups._CGROUP_ROOT = saved_root
            cgroups._unit_cgroup_cache.clear()
            cgroups._unit_cgroup_cache.update(saved_cache)
    if got != fake_root / rel:
        failures.append(f"the systemd ControlGroup answer was mapped to {got}")
    if again != got or len(calls) != 1:
        failures.append(
            f"the slice lookup shelled out {len(calls)} times for two reads; "
            "it runs on the event loop and has to be cached"
        )
    if calls and "ControlGroup" not in calls[0]:
        failures.append(f"the lookup did not ask systemd for ControlGroup: {calls[0]}")

    # An inactive slice (systemd answers with an empty ControlGroup) is None,
    # not a guessed path.
    class _Empty:
        returncode = 0
        stdout = "\n"

    try:
        cgroups._unit_cgroup_cache.clear()
        cgroups.shutil.which = lambda name: "/usr/bin/" + name        # type: ignore[assignment]
        _sp.run = lambda cmd, **kw: _Empty()                          # type: ignore[assignment]
        inactive = cgroups.unit_cgroup_path("claudesessions.slice")
    finally:
        _sp.run = saved_run                                           # type: ignore[assignment]
        cgroups.shutil.which = saved_which                            # type: ignore[assignment]
        cgroups._unit_cgroup_cache.clear()
        cgroups._unit_cgroup_cache.update(saved_cache)
    if inactive is not None:
        failures.append(f"an inactive slice resolved to {inactive}")

    # The slice is top-level: a dash would nest it, and cpu.idle only ranks a
    # cgroup against its siblings.
    if "-" in config.SESSION_SLICE.removesuffix(".slice"):
        failures.append(
            f"{config.SESSION_SLICE} has a dash, so systemd nests it and "
            "CPUWeight=idle no longer ranks it against the whole desktop"
        )

    # The orphan scan covers the legacy slice while it exists, so a build
    # daemon left over from before the move is still reclaimable.
    saved_sp, saved_legacy = cgroups.session_slice_path, cgroups.legacy_session_slice_path
    try:
        cgroups.session_slice_path = lambda: Path("/x/new.slice")           # type: ignore[assignment]
        cgroups.legacy_session_slice_path = lambda: Path("/x/old.slice")    # type: ignore[assignment]
        roots = cgroups.session_slice_roots()
        cgroups.legacy_session_slice_path = lambda: None                    # type: ignore[assignment]
        roots_after = cgroups.session_slice_roots()
    finally:
        cgroups.session_slice_path = saved_sp                               # type: ignore[assignment]
        cgroups.legacy_session_slice_path = saved_legacy                    # type: ignore[assignment]
    if roots != (Path("/x/new.slice"), Path("/x/old.slice")):
        failures.append(f"the orphan scan roots during the move were {roots}")
    if roots_after != (Path("/x/new.slice"),):
        failures.append(f"the orphan scan roots after the move were {roots_after}")


async def _check_ceiling_survives_reload(path: Path, failures: list[str]) -> None:
    """A daemon-reload must not strip a live session of its ceilings.

    It did until 2026-10-08: the bot wrote memory.high and memory.max into
    the scope's cgroup directly, systemd re-applied the unit's own properties
    on the next reload, and the unit carried none, so every live session went
    back to ``max``. uresourced triggers the same re-apply many times a
    second here. Skipped when systemctl cannot be reached, since a wedged
    manager is a machine problem the checks above already report.
    """
    want = {
        "memory.high": config.SESSION_MEM_HIGH_MB,
        "memory.max": config.SESSION_MEM_HARD_MB,
    }
    try:
        res = await asyncio.to_thread(
            subprocess.run, ["systemctl", "--user", "daemon-reload"],
            capture_output=True, timeout=30,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        print(f"NOTE: daemon-reload could not run ({exc}); reload check skipped")
        return
    if res.returncode != 0:
        print(f"NOTE: daemon-reload failed (rc={res.returncode}); reload check skipped")
        return
    for name, mb in want.items():
        if mb <= 0:
            continue
        got = (path / name).read_text().strip()
        if got != str(mb * 1024 * 1024):
            failures.append(
                f"after systemctl --user daemon-reload the live scope's {name} "
                f"reads {got}, expected {mb * 1024 * 1024}. The ceiling has to "
                "be a unit property (systemd-run -p), or systemd resets it"
            )


async def _check_live_scope(failures: list[str]) -> None:
    """Against the real service manager, when there is one.

    Reported rather than asserted when scopes are unavailable: a machine
    without systemd is a supported configuration, and the fallback is the
    thing being relied on there.
    """
    cgroups._scope_supported = None
    cgroups._scope_reason = ""
    ok = await cgroups.ensure_scope_support()
    if not ok:
        print(f"NOTE: session scopes unavailable here ({cgroups.scope_status()[1]}); "
              "the fallback path is what runs, and the checks above cover it")
        return

    cmd = cgroups.wrap_command(
        [sys.executable, "-c",
         "import os,sys,time; sys.stdout.write(str(os.getpid())+'\\n'); "
         "sys.stdout.flush(); time.sleep(30)"],
        "t-livescope",
    )
    proc = await asyncio.create_subprocess_exec(
        *cmd, stdin=asyncio.subprocess.PIPE,
        stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
    )
    # Adopted here, before a single byte has been read back, because that is
    # where the runner does it. Waiting for the child's first line first is
    # what hid the adoption race: by then the scope has existed for a
    # comfortable margin, and a single read at t=0 passes a test it fails in
    # production every time.
    live_cg = await cgroups.adopt_session(proc.pid, "t-livescope")
    if live_cg is None:
        failures.append(
            "a real scoped session was not adopted at the moment the spawn "
            "returned, which is the moment the runner adopts it: systemd-run "
            "has not finished registering the scope yet, so the session runs "
            "with no cgroup accounting and no atomic kill (its ceilings are "
            "on the systemd-run command line and do not depend on adoption)"
        )
    try:
        line = await asyncio.wait_for(proc.stdout.readline(), timeout=20)
    except asyncio.TimeoutError:
        failures.append("a scoped child produced no output within 20s")
        proc.kill()
        await proc.wait()
        return

    child_pid = int(line.decode().strip())
    if child_pid != proc.pid:
        failures.append(
            f"the scoped child reports pid {child_pid} but asyncio holds "
            f"{proc.pid}. --scope must exec in place, or the kill path, the "
            "watchdog and the memory tree walk all address the wrong process"
        )

    path = cgroups.cgroup_of_pid(proc.pid)
    if path is None or path.name != cgroups.scope_unit_name("t-livescope"):
        failures.append(
            f"the child did not land in its own scope: {path}"
        )
    else:
        cg = live_cg if live_cg is not None else await cgroups.adopt_session(
            proc.pid, "t-livescope",
        )
        if cg is None:
            failures.append("a real scoped session was not adopted")
        else:
            if cg.current_mb() is None:
                failures.append("memory.current could not be read from a real scope")
            high = (path / "memory.high").read_text().strip()
            if high != str(config.SESSION_MEM_HIGH_MB * 1024 * 1024):
                failures.append(
                    f"the real scope's memory.high reads {high}, expected "
                    f"{config.SESSION_MEM_HIGH_MB * 1024 * 1024}"
                )
            if not (path / "cgroup.kill").exists():
                print("NOTE: this kernel has no cgroup.kill; reaps fall back "
                      "to walking the process tree")
            await _check_ceiling_survives_reload(path, failures)

    # The kill shape, through the scope. Getting this wrong makes every Kill
    # and Steer render as a red FAILED card -- and a failure with no turns is
    # the account-failover branch's signature, so the run can be restarted on
    # the backup subscription.
    proc.terminate()
    rc = await asyncio.wait_for(proc.wait(), timeout=20)
    if not runner_mod.is_kill_shape(rc):
        failures.append(
            f"terminate() through a scope produced returncode {rc}, which "
            "runner.is_kill_shape does not recognise as a kill"
        )

    # The slice really is the one oomd was armed on, and headroom is readable.
    slice_path = cgroups.session_slice_path()
    if slice_path is None:
        failures.append("scopes work but no sessions slice path resolved")
    else:
        if config.SESSION_SLICE not in str(slice_path):
            failures.append(f"the sessions slice resolved to {slice_path}")
        parent = slice_path.parent.name
        if not (parent.startswith("user@") and parent.endswith(".service")):
            failures.append(
                f"the sessions slice sits under {parent}, not at the top of "
                "the user manager, so cpu.idle ranks it only within that parent"
            )
        idle, _ = cgroups.parse_cpu_expectation(
            config.SESSION_SLICE_CPU_WEIGHT_EXPECTED
        )
        idle_live = cgroups._read_weight(slice_path / "cpu.idle")
        if idle and idle_live != 1:
            failures.append(
                f"{config.SESSION_SLICE} reads cpu.idle={idle_live}; install "
                f"scripts/{config.SESSION_SLICE} and daemon-reload"
            )
        head = cgroups.slice_headroom_mb()
        if head is not None and head < 0:
            failures.append(f"slice headroom reported as {head}MB")
        pol = memory.read_oomd_policy(config.SESSION_SLICE)
        if not pol.active():
            failures.append(
                f"systemd-oomd is not armed on {config.SESSION_SLICE} "
                f"({pol.summary()}). Install "
                f"scripts/{config.SESSION_SLICE}.d/50-oomd.conf"
            )
        else:
            outer = memory.read_oomd_policy("app.slice")
            if outer.active() and pol.limit_pct >= outer.limit_pct:
                failures.append(
                    f"the sessions slice is armed at {pol.limit_pct:.0f}% and "
                    f"app.slice at {outer.limit_pct:.0f}%. The sessions' limit "
                    "has to be reached first, so oomd kills one session "
                    "before it starts on the desktop's slice"
                )
            print(f"      oomd: {config.SESSION_SLICE} at "
                  f"{pol.limit_pct:.0f}%, app.slice at "
                  f"{outer.limit_pct:.0f}%" if outer.active() else "")


async def _amain() -> int:
    failures: list[str] = []

    _check_wrapper_shape(failures)
    _check_probe_seam(failures)
    _check_adoption_offpath(failures)
    await _check_scope_disabled_path(failures)
    await _check_stop_order(failures)
    await _check_adoption_identity(failures)
    await _check_unique_unit_per_spawn(failures)
    _check_orphan_roots(failures)
    _check_slice_lookup(failures)
    await _check_live_scope(failures)

    if failures:
        print("FAIL: per-session cgroups")
        for f in failures:
            print(f"  - {f}")
        return 1

    print("PASS: a session runs in its own scope inside "
          f"{config.SESSION_SLICE}, still as the")
    print("      bot's own child, with a "
          f"{config.SESSION_MEM_HIGH_MB / 1024:.0f} GB soft throttle and a "
          f"{config.SESSION_MEM_HARD_MB / 1024:.0f} GB hard ceiling of its own.")
    print("      A kill through the scope still reads as a kill, a machine "
          "without")
    print("      systemd-run runs exactly as before, and the reclaim path "
          "still")
    print("      finds build daemons left behind in a finished session's scope.")
    return 0


if __name__ == "__main__":
    sys.exit(asyncio.run(_amain()))
