"""Per-session cgroups, and proof that the machine's resource knobs are on.

Two jobs, both learned from the same incident.

**The supervisor must outlive the workload.** systemd-oomd picks its victim one
cgroup at a time. With every session running directly inside the bot's service
cgroup, the only victim available was the whole unit, so a single runaway build
took the supervisor and every other session with it: Sep 14 20:34:46, Sep 20
10:39:47, Sep 21 14:42:18, six live sessions each time. Spawning each session
into its own transient scope splits them apart. The scope also comes with the
two controls the tree walker never had: a soft memory ceiling that throttles
instead of killing, and an exact ``memory.current`` that counts a reparented
compiler server the process tree cannot see.

**A protection that is off must say so.** On 2026-09-21 the live cgroup read
``cpu.weight=100`` while both copies of the unit file said 20. The 2026-09-08
fix had been installed with ``systemctl --user set-property --runtime``, and
systemd resets a ``--runtime`` drop-in when the unit stops -- which is exactly
what an oomd kill does. The protection uninstalled itself on the one event it
exists for and nothing noticed for a week. ``check_weights`` reads the live
cgroup files, because that is the only source that would have been wrong.

Everything here is optional at runtime and fails toward today's behaviour. If
``systemd-run`` is missing, the slice will not start, or a limit will not
write, sessions spawn and run exactly as they did before. A resource
refinement that can stop work from starting is a worse bug than the one it
fixes.
"""

from __future__ import annotations

import asyncio
import logging
import os
import re
import secrets
import shutil
import subprocess
import sys
import time
from dataclasses import dataclass, field
from pathlib import Path

from bot import config
from bot.claude import memory
from bot.procutil import is_process_alive

log = logging.getLogger(__name__)

_MB = 1024 * 1024

# The tree every user application lives under, and the cgroup systemd-oomd
# is already armed on. Resolved by name; see app_slice_path().
_APP_SLICE = "app.slice"


# --- Layer 1: is the CPU/IO protection actually applied right now? ------------


@dataclass
class WeightCheck:
    """Live cgroup weights against the values the unit file is meant to give.

    ``None`` for a live reading means "could not be read", which is neither a
    pass nor a fail: a machine without cgroup v2, or a path that moved, must
    not produce a weekly warning nobody can act on.
    """

    cpu_live: int | None = None
    io_live: int | None = None
    cpu_expected: int = 0
    io_expected: int = 0
    error: str | None = None
    # Which cgroup was measured. Two are checked now: the supervisor's own
    # unit, which must run at the default 100, and the slice the sessions run
    # in, which carries the 20. They are separate checks rather than one
    # because a mismatch on each means a different thing and needs different
    # advice, and because either can be unreadable without invalidating the
    # other.
    label: str = "claude-bot.service"
    session_slice: bool = False
    # CPUWeight=idle is not a weight. systemd writes it as cpu.idle=1 and
    # leaves cpu.weight at its default, so a slice expected to be idle is
    # judged on cpu.idle alone and cpu_expected stays 0 for it.
    cpu_idle_expected: bool = False
    cpu_idle_live: int | None = None

    def mismatches(self) -> list[tuple[str, int, int]]:
        """``(knob, live, expected)`` for each weight that is demonstrably wrong."""
        out: list[tuple[str, int, int]] = []
        if self.cpu_idle_expected and self.cpu_idle_live is not None:
            if self.cpu_idle_live != 1:
                out.append(("cpu.idle", self.cpu_idle_live, 1))
        if self.cpu_expected and self.cpu_live is not None:
            if self.cpu_live != self.cpu_expected:
                out.append(("cpu.weight", self.cpu_live, self.cpu_expected))
        if self.io_expected and self.io_live is not None:
            if self.io_live != self.io_expected:
                out.append(("io.weight", self.io_live, self.io_expected))
        return out

    def ok(self) -> bool:
        return not self.mismatches()

    def summary(self) -> str:
        if self.error:
            return f"weights: {self.error}"
        if self.cpu_idle_expected:
            cpu_bit = (
                f"cpu.idle={self.cpu_idle_live if self.cpu_idle_live is not None else '?'}/1"
            )
        else:
            cpu_bit = (
                f"cpu.weight={self.cpu_live if self.cpu_live is not None else '?'}"
                f"/{self.cpu_expected or '-'}"
            )
        bits = [
            cpu_bit,
            f"io.weight={self.io_live if self.io_live is not None else '?'}"
            f"/{self.io_expected or '-'}",
        ]
        head = f"{self.label} weights ok: " if self.ok() else (
            f"{self.label} weights WRONG: "
        )
        return head + ", ".join(bits)

    def warning_text(self) -> str:
        """Plain sentence for a log line and for The Ark. Empty when fine."""
        bad = self.mismatches()
        if not bad:
            return ""
        parts = [
            f"{knob} is {live} but should be {want}" for knob, live, want in bad
        ]
        if self.session_slice:
            return (
                "The sessions' CPU/IO priority protection is not applied: "
                + ", ".join(parts)
                + f" on {self.label}. That slice is where every CLI, shell, "
                "dotnet and Roslyn process runs, so until it is fixed a build "
                "competes with the desktop on equal terms, which is how a "
                "build can freeze the machine. Check that "
                f"scripts/{self.label} is installed under "
                "~/.config/systemd/user/ and that `systemctl --user "
                "daemon-reload` has run since."
            )
        return (
            "The bot supervisor's CPU/IO shares are not what the unit file "
            "asks for: " + ", ".join(parts) + f" on {self.label}. The "
            "supervisor has to answer Discord inside three seconds and keep a "
            "gateway heartbeat alive, so running it below the desktop's "
            "default costs the bot its connection while buying the desktop "
            "nothing (the CPU-hungry work is in the sessions slice). This "
            "usually means a systemd drop-in is overriding the unit file: "
            "check `systemctl --user show claude-bot.service -p DropInPaths` "
            "and look under /run/user/*/systemd/user.control/."
        )


def parse_cpu_expectation(raw: object) -> tuple[bool, int]:
    """``(idle, weight)`` from a CPU expectation: ``"idle"`` or an integer.

    ``"idle"`` means cpu.idle=1 (systemd's CPUWeight=idle). An integer is a
    cpu.weight, and 0, empty or anything unparseable disables the CPU half of
    the check, the same rule the integer settings always had.
    """
    text = str(raw if raw is not None else "").strip().lower()
    if text == "idle":
        return True, 0
    try:
        return False, max(0, int(text))
    except ValueError:
        return False, 0


def _read_weight(path: Path) -> int | None:
    """Parse a cgroup weight file. ``io.weight`` spells it ``default 20``."""
    try:
        text = path.read_text(encoding="utf-8").strip()
    except OSError:
        return None
    # io.weight is "default N" plus optional per-device lines; cpu.weight is
    # a bare integer. Take the first integer anywhere in the first line.
    first = text.splitlines()[0] if text else ""
    match = re.search(r"\d+", first)
    if not match:
        return None
    try:
        return int(match.group())
    except ValueError:
        return None


def check_weights() -> WeightCheck:
    """Compare the live cgroup weights against the intended ones. Never raises.

    Reads the cgroup, deliberately, and not ``systemctl show`` or the unit
    file. Both of those reported the correct value throughout the week the
    protection was actually off: ``systemctl show`` was reporting the merged
    view at a moment the drop-in agreed, and the unit file is only ever an
    intention. ``cpu.weight`` is what the scheduler uses.
    """
    out = WeightCheck(
        cpu_expected=max(0, config.RESOURCE_CPU_WEIGHT_EXPECTED),
        io_expected=max(0, config.RESOURCE_IO_WEIGHT_EXPECTED),
    )
    if sys.platform != "linux":
        out.error = "not linux"
        return out
    cg = memory._own_cgroup_path()
    if cg is None:
        out.error = "no cgroup"
        return out
    out.cpu_live = _read_weight(cg / "cpu.weight")
    out.io_live = _read_weight(cg / "io.weight")
    if out.cpu_live is None and out.io_live is None:
        out.error = "weights unreadable"
    return out


def check_session_slice_weights() -> WeightCheck:
    """The same check, for the cgroup the protection actually lives in now.

    Since v0.101.27 the workload runs in its own slice and the low CPU share
    moved there with it, which left nothing checking the number that matters:
    the startup check was still proving a value on the supervisor, where a
    wrong reading now costs almost nothing, and saying nothing about the slice
    where a wrong reading is the 2026-09-08 incident all over again.

    Same rules as check_weights. Reads the live cgroup files, never a unit
    file. Never raises, and an unmeasurable machine is a pass: sessions that
    did not get a slice at all (no systemd-run, probe failed) run exactly as
    they did before scopes existed, and warning about a slice that is not in
    use would be noise.
    """
    idle, weight = parse_cpu_expectation(config.SESSION_SLICE_CPU_WEIGHT_EXPECTED)
    out = WeightCheck(
        cpu_expected=weight,
        io_expected=max(0, config.SESSION_SLICE_IO_WEIGHT_EXPECTED),
        label=config.SESSION_SLICE,
        session_slice=True,
        cpu_idle_expected=idle,
    )
    if sys.platform != "linux":
        out.error = "not linux"
        return out
    path = session_slice_path()
    if path is None:
        out.error = "no session slice"
        return out
    out.cpu_live = _read_weight(path / "cpu.weight")
    out.io_live = _read_weight(path / "io.weight")
    if idle:
        out.cpu_idle_live = _read_weight(path / "cpu.idle")
    if out.cpu_live is None and out.io_live is None and out.cpu_idle_live is None:
        out.error = "weights unreadable"
    return out


# --- Layer 2: is there a ceiling on the application tree at all? -------------


@dataclass
class CeilingCheck:
    """Live memory ceilings on app.slice against the ones we mean to have.

    Same contract as WeightCheck and for the same reason: the reading comes
    from the cgroup files, never from a unit file or ``systemctl show``, both
    of which reported the intended value throughout the week the CPU/IO
    protection was actually off.

    ``None`` for a live reading means unreadable, which is neither a pass nor
    a fail. ``max`` (the kernel's own spelling) means no limit is set, which
    *is* a fail: that is the exact state in which two global OOMs killed this
    machine.
    """

    high_live: int | None = None   # bytes, or None unreadable; -1 = "max"
    max_live: int | None = None
    high_expected_gb: float = 0.0
    max_expected_gb: float = 0.0
    error: str | None = None
    label: str = "app.slice"

    # A ceiling is allowed to be tighter than we asked for -- someone may have
    # sized one for a smaller machine, and tighter is still bounded. It is only
    # a finding when there is no ceiling, or when the ceiling is so far above
    # the intended one that it could never bind before the machine died. The
    # slack is generous on purpose: this check exists to catch "absent", not to
    # police a number.
    SLACK = 1.5

    def _verdict(self, live: int | None, want_gb: float) -> str | None:
        """``None`` = fine. Otherwise a phrase naming what is wrong."""
        if not want_gb or live is None:
            return None
        if live < 0:
            return "not set at all (reads 'max')"
        want = want_gb * 1024 ** 3
        if live > want * self.SLACK:
            return f"{live / 1024 ** 3:.0f}G, far above the intended {want_gb:g}G"
        return None

    def mismatches(self) -> list[tuple[str, str]]:
        out: list[tuple[str, str]] = []
        for knob, live, want in (
            ("memory.high", self.high_live, self.high_expected_gb),
            ("memory.max", self.max_live, self.max_expected_gb),
        ):
            bad = self._verdict(live, want)
            if bad:
                out.append((knob, bad))
        return out

    def ok(self) -> bool:
        return not self.mismatches()

    @staticmethod
    def _render(live: int | None) -> str:
        if live is None:
            return "?"
        if live < 0:
            return "max"
        return f"{live / 1024 ** 3:.0f}G"

    def summary(self) -> str:
        if self.error:
            return f"{self.label} ceilings: {self.error}"
        bits = [
            f"memory.high={self._render(self.high_live)}"
            f"/{self.high_expected_gb:g}G" if self.high_expected_gb
            else f"memory.high={self._render(self.high_live)}",
            f"memory.max={self._render(self.max_live)}"
            f"/{self.max_expected_gb:g}G" if self.max_expected_gb
            else f"memory.max={self._render(self.max_live)}",
        ]
        head = (
            f"{self.label} ceilings ok: " if self.ok()
            else f"{self.label} ceilings MISSING: "
        )
        return head + ", ".join(bits)

    def warning_text(self) -> str:
        bad = self.mismatches()
        if not bad:
            return ""
        parts = [f"{knob} is {why}" for knob, why in bad]
        return (
            "The application tree has no memory ceiling: "
            + ", ".join(parts)
            + f" on {self.label}. Without one, a leak anywhere under it -- any "
            "desktop app, any other user service, not just the bot -- runs "
            "until the machine is out of physical memory and the kernel's "
            "global OOM killer chooses a victim from the whole task table. "
            "That is what happened on 2026-09-21 and 2026-09-23. With the "
            "ceiling, the kill is scoped inside app.slice and the desktop "
            "(which lives in session.slice) survives it. Install "
            "scripts/app.slice.d/50-memory.conf under "
            "~/.config/systemd/user/app.slice.d/ and run `systemctl --user "
            "daemon-reload`."
        )


def _read_limit(path: Path) -> int | None:
    """Parse a cgroup memory limit file. ``max`` comes back as -1.

    -1 rather than None, because the two mean opposite things here: None is
    "this machine could not tell us", which is never a finding, and -1 is the
    kernel telling us plainly that no limit is set, which is the finding.
    """
    try:
        text = path.read_text(encoding="utf-8").strip()
    except OSError:
        return None
    if text == "max":
        return -1
    try:
        return int(text)
    except ValueError:
        return None


def app_slice_path() -> Path | None:
    """The application tree our cgroup sits somewhere under, or None.

    Asked of systemd first (``unit_cgroup_path``), which answers the same from
    the supervisor, from a session in the top-level sessions slice, and from
    anything else. The walk below is the fallback for a manager that will not
    answer.

    Deliberately *named*, and not ``memory.parent_slice_path()``. That helper
    answers "the slice one level up", which is the right question for the oomd
    verdict and the wrong one here: it resolves to app.slice only when read
    from the supervisor, and to app-claudesessions.slice when read from inside
    a session scope, so the check would silently measure the fleet's ceiling
    and report it as the tree's. Caught by the first live run of this check,
    which named app-claudesessions.slice in its own summary line.

    Walking up by name is correct from either place, and from a scope nested
    any deeper. The path is still never hardcoded -- it differs per uid and
    per machine, and a hardcoded one would read nothing and pass.
    """
    via_systemd = unit_cgroup_path(_APP_SLICE)
    if via_systemd is not None:
        return via_systemd
    cg = memory._own_cgroup_path()
    if cg is None:
        return None
    for node in (cg, *cg.parents):
        if node.name == _APP_SLICE and node.is_dir():
            return node
    # No app.slice above us: a machine that arranges its units differently, or
    # cgroup v1. Fall back to the slice we are directly in, which is at least
    # a real ceiling over this process, and let the label say which it was.
    return memory.parent_slice_path()


def check_app_slice_ceiling() -> CeilingCheck:
    """Is the application tree actually bounded? Never raises."""
    out = CeilingCheck(
        high_expected_gb=max(0.0, config.APP_SLICE_MEM_HIGH_GB_EXPECTED),
        max_expected_gb=max(0.0, config.APP_SLICE_MEM_MAX_GB_EXPECTED),
    )
    if sys.platform != "linux":
        out.error = "not linux"
        return out
    path = app_slice_path()
    if path is None:
        out.error = "no application slice"
        return out
    out.label = path.name
    out.high_live = _read_limit(path / "memory.high")
    out.max_live = _read_limit(path / "memory.max")
    if out.high_live is None and out.max_live is None:
        out.error = "ceilings unreadable"
    return out


# --- Layer 3: each session in its own scope ----------------------------------
#
# `systemd-run --user --scope` and not `--unit`. A scope execs the payload in
# the caller's own process context: the pipes asyncio handed it survive, the
# child stays the bot's child, and `proc.pid` is still the pid to renice, to
# signal and to walk a tree from. `--unit` would hand the command to the
# service manager and give back a pid that is nobody's child, which would
# break the stream-json reader, the kill path and the watchdog at once.
#
# Verified on this machine before it was built on: the wrapped child reported
# its own pid as the one asyncio returned, a 19-byte stdin write arrived, the
# scope's cgroup accepted a memory.high write, cgroup.kill was present, and
# terminate() produced -15 -- the shape runner.is_kill_shape already accepts.

# The transient unit name. Must end in .scope and must not collide. The
# instance id leads it, because it already appears in every log line about
# the session, which makes `systemd-cgls` readable next to `bot.log` with no
# translation step. The id alone is not unique, though: one instance spawns
# the CLI several times, so each spawn adds its own tag (new_scope_unit).
_SCOPE_PREFIX = "claude-session-"
# The hyphen is last so it is a literal, not a range. It was once spelled
# `\\-` inside a raw string, which is a literal backslash followed by a
# literal hyphen -- so the class allowed a backslash through into a
# systemd unit name, where it is an escape character.
_SCOPE_SAFE = re.compile(r"[^A-Za-z0-9_.-]")

# Three-state, deliberately: None means "not probed yet". Probing is a real
# subprocess, so it happens once per bot lifetime rather than once per spawn,
# and a machine where scopes do not work pays for the discovery exactly once.
_scope_supported: bool | None = None
_scope_probe_lock: asyncio.Lock | None = None
_scope_reason: str = ""
_scope_probed_at: float = 0.0
_scope_stale: bool = False
# Does systemd take the order in which the bot and a session stop?
_stop_order: bool = False


def scope_unit_name(instance_id: str, attempt: str = "") -> str:
    """Transient unit name for a session, e.g. ``claude-session-t-8658.scope``.

    ``attempt`` tags one spawn of that instance. See ``new_scope_unit``.
    """
    safe = _SCOPE_SAFE.sub("-", instance_id)[:64] or "unknown"
    tag = _SCOPE_SAFE.sub("-", attempt)[:16]
    return f"{_SCOPE_PREFIX}{safe}{'-' + tag if tag else ''}.scope"


def new_scope_unit(instance_id: str) -> str:
    """A unit name for *this* spawn of ``instance_id``, never reused.

    One instance spawns the CLI more than once: an autocompact-thrash resume,
    a context-overflow resume, the "No conversation found" recovery and an
    account failover all re-enter the runner under the same id, often within
    the same second. The previous attempt's scope can still be loaded then: a
    scope lives while anything spawned in it is alive (a build server, a
    straggling child), and ``--collect`` only removes it once it is empty. A
    name derived from the id alone then fails with "Unit ... was already
    loaded or has a fragment file" and the retry dies before it starts.
    t-8920 lost its resume that way on 2026-10-06.

    Random rather than a counter, because a counter restarts with the bot and
    ``/retry`` reuses the id, so the first attempt after a restart could land
    on a scope from before it. The id stays the readable prefix, so
    ``systemd-cgls`` still lines up with ``bot.log``.
    """
    return scope_unit_name(instance_id, secrets.token_hex(3))


def scope_status() -> tuple[bool, str]:
    """Whether scopes are in use, and why not when they are not."""
    return bool(_scope_supported), _scope_reason


def _probe_is_stale() -> bool:
    """Whether the cached probe answer has to be re-established before use."""
    if _scope_stale:
        return True
    ttl = config.SESSION_SCOPE_PROBE_TTL_SECS
    if ttl <= 0:
        return False
    return (time.monotonic() - _scope_probed_at) >= ttl


def invalidate_scope_probe() -> None:
    """Force the next ``ensure_scope_support`` to establish the answer again.

    Called when a session that *was* wrapped never reached a scope. That is
    the signature of a user service manager that has stopped running jobs,
    seen twice on 2026-09-21 (every job ``waiting``, none ``running``, behind
    a crash-looping unit), where ``systemd-run`` blocks on its D-Bus call
    forever and the wrapped session never execs at all. Without this, one
    cached "yes" keeps wrapping every later spawn into the same hang; with
    it, the next spawn pays one bounded probe and then runs unwrapped,
    exactly as a machine with no systemd at all does.
    """
    global _scope_stale
    _scope_stale = True


async def ensure_scope_support() -> bool:
    """Can we actually put a process in a scope? Cached, re-checked. Never raises.

    A probe rather than a try/except around the real spawn, because the real
    spawn is the one thing that must not be retried. By the time a session's
    `systemd-run` fails, the runner has already registered the process, told
    the thread it started, and armed the watchdog; unwinding all of that to
    try again is a far larger blast radius than running `true` once at boot.

    Cached with a TTL rather than answered once per bot lifetime, because the
    answer is a property of the *service manager*, which can change under a
    process that lives for weeks: a wedged manager makes a working machine
    stop working, and clearing the wedge makes it work again. A stale cache
    in the first direction hangs every spawn; in the second it leaves the
    protection off until the next reboot. The probe itself is a ``true``, and
    a cache miss costs one of those per TTL.
    """
    global _scope_supported, _scope_probe_lock, _scope_reason
    global _scope_probed_at, _scope_stale
    if _scope_supported is not None and not _probe_is_stale():
        return _scope_supported
    if _scope_probe_lock is None:
        _scope_probe_lock = asyncio.Lock()
    async with _scope_probe_lock:
        if _scope_supported is not None and not _probe_is_stale():
            return _scope_supported
        previous = _scope_supported
        _scope_supported, _scope_reason = await _probe_scope()
        _scope_probed_at = time.monotonic()
        _scope_stale = False
        changed = previous != _scope_supported
    # Only on a change of answer. Every TTL it would be a line that never
    # says anything, which is the same mistake the preflight valve flag
    # exists to avoid.
    if not changed:
        return _scope_supported
    if _scope_supported:
        log.info(
            "Session scopes enabled, sessions run in %s", config.SESSION_SLICE,
        )
    else:
        log.warning(
            "Session scopes unavailable (%s), sessions will run inside the "
            "bot's own cgroup, as they did before. An oomd kill will take the "
            "whole unit with them.",
            _scope_reason,
        )
    return _scope_supported


async def _probe_scope() -> tuple[bool, str]:
    if not config.SESSION_SCOPES_ENABLED:
        return False, "disabled by config"
    if sys.platform != "linux":
        return False, "not linux"
    if shutil.which("systemd-run") is None:
        return False, "systemd-run not found"
    if memory._own_cgroup_path() is None:
        return False, "no cgroup v2"
    global _stop_order
    order = _ordering_properties()
    ok, refused, why = await _try_scope(order)
    if refused and order:
        # The order is a help at a logout and no reason to lose the scopes.
        ok, _, second = await _try_scope([])
        if ok:
            log.warning(
                "Session scopes: systemd refuses %s (%s). At a logout the sessions "
                "stop at the same moment as the bot.", order[-1], why)
        why, order = second, []
    _stop_order = bool(order)
    return ok, why


async def _try_scope(extra: list[str]) -> tuple[bool, bool, str]:
    """Run ``true`` in a scope. Returns (it worked, systemd refused it, why)."""
    cmd = [
        "systemd-run", "--user", "--scope", "--quiet", "--collect",
        f"--slice={config.SESSION_SLICE}",
        # Unique per probe. A fixed name survives as a loaded unit after the
        # scope exits and every later probe fails with "already loaded",
        # which reads as "scopes do not work here" on a machine where they do.
        # The pid alone is not enough: one process re-probes on the TTL and
        # after every invalidate_scope_probe.
        f"--unit={new_scope_unit(f'probe-{os.getpid()}')}",
        # The same properties a session is spawned with, so a systemd that
        # rejects them fails here, as "no scopes", rather than failing every
        # session spawn.
        *_ceiling_properties(), *extra,
        "--", "true",
    ]
    # Deliberately blocking subprocess.run on a worker thread, and NOT
    # asyncio.create_subprocess_exec. The runner spawns sessions through the
    # asyncio API, and every harness that counts session spawns patches it; a
    # probe sharing that seam is recorded as a session start, which is how a
    # one-shot `true` turned into a phantom third attempt in the memory-guard
    # suite. Same rule the PSI readers follow: a diagnostic gets its own seam.
    try:
        res = await asyncio.to_thread(
            subprocess.run, cmd,
            capture_output=True, timeout=20,
        )
    except subprocess.TimeoutExpired:
        return False, False, "systemd-run probe timed out"
    except Exception as exc:
        return False, False, f"{type(exc).__name__} running systemd-run"
    if res.returncode != 0:
        detail = (res.stderr or b"").decode(errors="replace").strip().splitlines()
        return False, True, (detail[-1] if detail else f"rc={res.returncode}")
    return True, False, ""


def _ordering_properties() -> list[str]:
    """Let systemd stop the bot before it stops a session.

    When the whole user manager goes down (a logout, a shutdown, or somebody who
    ends it), every unit is stopped in one job. Without an order the sessions die
    at the same moment as the bot, or before it: on 2026-12-28 their stop began
    half a second before the bot noticed its own signal, so the time it gives
    running work to finish was of no use to them. An order between two units counts in
    reverse when they stop, so ``Before=`` makes the scope wait for the bot.
    It does nothing when only one of the two stops: a restart of the bot still
    leaves the sessions alone. docs/design/oomd-session-scopes.md

    Empty when the bot is no systemd service, as in a terminal.
    """
    own = memory._own_cgroup_path()
    return ["-p", f"Before={own.name}"] if own and own.name.endswith(".service") else []


def _ceiling_properties() -> list[str]:
    """The per-session ceilings as ``systemd-run -p`` arguments.

    Unit properties, not cgroup writes, because systemd owns the scope's
    cgroup and re-applies its unit properties when it re-realises the unit,
    which a ``daemon-reload`` does. Verified on 2026-10-08: one reload reset
    every live session's memory.high and memory.max from the bot-written
    8G/10G back to ``max``, because the transient unit itself carried none.
    0 leaves that limit unset.
    """
    props: list[str] = []
    if config.SESSION_MEM_HIGH_MB > 0:
        props += ["-p", f"MemoryHigh={int(config.SESSION_MEM_HIGH_MB)}M"]
    if config.SESSION_MEM_HARD_MB > 0:
        props += ["-p", f"MemoryMax={int(config.SESSION_MEM_HARD_MB)}M"]
    return props


def wrap_command(
    cmd: list[str], instance_id: str, unit: str | None = None,
) -> list[str]:
    """Prefix ``cmd`` with the scope wrapper, or hand it straight back.

    Returning the command unchanged is a supported outcome, not a failure
    path: it is what happens on Windows, on a machine without systemd, and
    whenever the probe said no. The caller does not branch on it.

    ``unit`` is the name for this spawn (``new_scope_unit``), and the same
    name has to be handed to ``adopt_session``: recomputing it there would
    look for a scope this spawn never asked for.
    """
    if not _scope_supported:
        return list(cmd)
    return [
        "systemd-run", "--user", "--scope", "--quiet", "--collect",
        f"--slice={config.SESSION_SLICE}",
        f"--unit={unit or scope_unit_name(instance_id)}",
        *_ceiling_properties(), *(_ordering_properties() if _stop_order else ()),
        "--", *cmd,
    ]


# --- Layer 4: what a session's own cgroup lets us do --------------------------


@dataclass
class SessionCgroup:
    """A live session's own cgroup, when it got one."""

    path: Path
    unit: str = ""
    applied: tuple[str, ...] = field(default_factory=tuple)

    def current_mb(self) -> float | None:
        """Memory charged to this session, including anything it reparented.

        The number the tree walker cannot produce. ``dotnet build`` leaves a
        Roslyn server detached and parented to PID 1 on purpose, so it leaves
        every process tree the bot holds while never leaving the cgroup it was
        charged to.
        """
        value = memory.read_cgroup_int(self.path / "memory.current")
        return None if value is None else value / _MB

    def kill(self) -> bool:
        """Kill every process in the subtree at once, via ``cgroup.kill``.

        Atomic where ``kill_tree`` is a walk: nothing can fork out from under
        it, and a process that reparented away is still in here. Returns False
        when the file is absent (pre-5.14 kernels) so the caller falls back.

        Absence is checked, not inferred from the write failing. On a real
        cgroupfs a missing attribute cannot be created, so the write would
        error by itself, but that is a property of the filesystem rather than
        of this code: anywhere else the open creates the file, this reports a
        kill that killed nothing, and the caller skips the tree walk that is
        the entire mechanism on an older kernel.
        """
        target = self.path / "cgroup.kill"
        if not target.is_file():
            return False
        try:
            target.write_text("1", encoding="utf-8")
            return True
        except OSError:
            return False


def cgroup_of_pid(pid: int) -> Path | None:
    """Filesystem path of the cgroup ``pid`` is in, or None."""
    if sys.platform != "linux":
        return None
    try:
        raw = Path(f"/proc/{pid}/cgroup").read_text(encoding="utf-8")
    except OSError:
        return None
    for line in raw.splitlines():
        parts = line.split(":", 2)
        if len(parts) == 3 and parts[0] == "0":
            path = Path("/sys/fs/cgroup") / parts[2].lstrip("/")
            return path if path.is_dir() else None
    return None


def _read_limit_mb(path: Path, name: str) -> float | None:
    """A memory limit in MB, or None when it reads ``max`` or not at all."""
    value = memory.read_cgroup_int(path / name)
    return None if value is None else value / _MB


def _read_ceilings(path: Path, unit: str) -> SessionCgroup:
    """Record the ceilings the scope actually carries.

    Nothing is written here any more. The ceilings arrive as unit properties
    on the ``systemd-run`` command line (``_ceiling_properties``), and a
    direct write into a systemd-owned cgroup lasts only until the next
    daemon-reload. ``applied`` is read back from the cgroup so the log says
    what is in force, not what was asked for.
    """
    cg = SessionCgroup(path=path, unit=unit)
    applied: list[str] = []
    high = _read_limit_mb(path, "memory.high")
    if high is not None:
        applied.append(f"high={high / 1024:.1f}GB")
    hard = _read_limit_mb(path, "memory.max")
    if hard is not None:
        applied.append(f"max={hard / 1024:.1f}GB")
    cg.applied = tuple(applied)
    return cg


async def adopt_session(
    pid: int, instance_id: str, timeout_s: float | None = None,
    unit: str | None = None,
) -> SessionCgroup | None:
    """Wait for a freshly spawned session's scope, then read its ceilings.

    **Polled, not read once, and that is the whole correctness of it.**
    ``systemd-run --scope`` registers the transient unit over D-Bus and only
    execs the payload once the manager has answered, so at the instant
    ``create_subprocess_exec`` returns, the pid is still charged to the bot's
    own cgroup. Measured on this machine, three trials out of three: still in
    ``claude-bot.service`` at t=0, in its own scope by t=50ms. A single read
    at t=0 therefore fails the identity check every single time, and fails it
    *silently* -- it is indistinguishable from "this session got no scope", so
    no cgroup accounting replaces the tree walk and no atomic kill is
    available, on a machine where both were working.

    Returns None when the process never lands in a scope of its own, which the
    caller treats as "carry on exactly as before". The identity check stays:
    without it a failed scope would leave the session in the bot's own cgroup
    and the supervisor's cgroup would be reported, and later killed through
    ``cgroup.kill``, as if it were the session's. Waiting is skipped entirely
    when scopes are not in use, so the machines that never had one do not pay
    the budget on every spawn.
    """
    if not _scope_supported:
        return None
    unit = unit or scope_unit_name(instance_id)
    budget = (
        config.SESSION_SCOPE_ADOPT_SECS if timeout_s is None else timeout_s
    )
    deadline = time.monotonic() + max(0.0, budget)
    while True:
        path = cgroup_of_pid(pid)
        if path is not None and path.name == unit:
            return _read_ceilings(path, unit)
        # A process that is already gone is not late, it is finished, and
        # there is nothing to adopt or to conclude about the machine.
        if not is_process_alive(pid):
            return None
        if time.monotonic() >= deadline:
            # It was wrapped and it never arrived. Distrust the cached probe:
            # on a wedged service manager systemd-run blocks forever and the
            # session has not even execed yet, so every later spawn would
            # hang the same way. See invalidate_scope_probe.
            log.warning(
                "%s did not reach its own scope within %.1fs (cgroup is %s); "
                "re-checking whether scopes work before the next spawn",
                instance_id, budget, path.name if path else "unreadable",
            )
            invalidate_scope_probe()
            return None
        await asyncio.sleep(config.SESSION_SCOPE_ADOPT_POLL_SECS)


# What the user service manager writes into a scope's journal when something
# outside the bot killed it for memory. Verified on 2026-10-08 against the
# t-8999 and q-19143 kills: "claude-session-t-8999.scope: systemd-oomd killed
# 7 process(es) in this unit." followed by "Failed with result 'oom-kill'".
# The kernel's own kill logs "The kernel OOM killer killed some processes in
# this unit." (same day, systemd 259, a test scope overrunning its
# MemoryMax). That line is written at the kill, before systemd stops the
# scope; "Failed with result" only once the scope is gone, which can be after
# the CLI's exit is read, so the kernel line is the one to rely on.
_OOMD_MARKER = "systemd-oomd killed"
_KERNEL_OOM_MARKER = "kernel OOM killer killed"
_OOM_RESULT_MARKER = "oom-kill"


async def oom_kill_evidence(unit: str) -> str | None:
    """Who killed ``unit`` for memory, per its journal, or None.

    Returns "systemd-oomd" or "the kernel's OOM killer" when the scope's own
    journal says so, and None when it says nothing, cannot be read, or the
    read times out. Corroboration, never a gate: the caller treats an
    unexplained SIGKILL on a scoped run as an out-of-memory kill anyway, so
    this only decides how confidently the failure is worded. The journal can
    lag the process exit by a moment, which is one more reason it cannot be
    the gate.

    ``subprocess.run`` on a worker thread for the same reason as
    ``_probe_scope``: the session-spawn API is a harness seam, and a
    diagnostic sharing it is counted as a session start.
    """
    if sys.platform != "linux" or not unit or shutil.which("journalctl") is None:
        return None
    cmd = ["journalctl", "--user", "-u", unit, "-o", "cat", "-n", "20", "--no-pager"]
    try:
        res = await asyncio.to_thread(
            subprocess.run, cmd, capture_output=True, timeout=5,
        )
    except Exception:
        log.debug("journal read for %s failed", unit, exc_info=True)
        return None
    text = (res.stdout or b"").decode(errors="replace")
    if _OOMD_MARKER in text:
        return "systemd-oomd"
    if _KERNEL_OOM_MARKER in text or _OOM_RESULT_MARKER in text:
        return "the kernel's OOM killer"
    return None


# --- Where a unit's cgroup is: asked of systemd, not derived from ours ------
#
# Until 2026-12-09 the sessions slice was found as "the bot's parent slice,
# plus the sessions slice's name". That only held while the slice was nested
# in the same parent as the bot, and while the bot ran where it was meant to:
# for two days it ran in a desktop launcher's transient unit instead of
# claude-bot.service, and a derived path silently pointed nowhere. The slice
# is top-level now, so no derivation from the bot's own cgroup is right any
# more. systemd knows where every unit's cgroup is, so it is asked.
#
# Cached, because the headroom and pressure readers run on the event loop on
# every admission check. A found path is trusted until its directory goes
# away (a slice is removed when its last scope ends and recreated on the next
# spawn, at the same path). "Not there" and "could not ask" are retried after
# _UNIT_CGROUP_NEG_TTL_SECS, so a slice that comes into being on the first
# spawn is seen within that time and a wedged manager costs one bounded call
# per interval, not one per read.
_UNIT_CGROUP_NEG_TTL_SECS = 30.0
_UNIT_CGROUP_TIMEOUT_SECS = 3.0
_CGROUP_ROOT = Path("/sys/fs/cgroup")
_unit_cgroup_cache: dict[str, tuple[float, Path | None]] = {}


def _systemctl_control_group(unit: str) -> tuple[bool, str]:
    """``(asked, ControlGroup)`` from the user manager. Never raises.

    ``asked`` is False when the question could not be put (no systemctl, a
    timeout, a non-zero exit), which is what lets the caller fall back to a
    derivation. An empty answer with ``asked`` True is systemd saying the unit
    has no cgroup right now: an inactive slice, which is a real answer.
    """
    if shutil.which("systemctl") is None:
        return False, ""
    try:
        res = subprocess.run(
            ["systemctl", "--user", "show", unit, "-p", "ControlGroup", "--value"],
            capture_output=True, text=True, timeout=_UNIT_CGROUP_TIMEOUT_SECS,
        )
    except Exception:
        log.debug("systemctl show %s failed", unit, exc_info=True)
        return False, ""
    if res.returncode != 0:
        return False, ""
    return True, (res.stdout or "").strip()


def _derive_slice_cgroup(unit: str) -> Path | None:
    """Where systemd would put a user slice, for when the manager will not say.

    systemd nests a slice by the dashes in its name (``a-b.slice`` lives at
    ``a.slice/a-b.slice``) under the user manager's own cgroup, which is the
    ``user@<uid>.service`` above ours. Only used when ``systemctl`` could not
    be asked at all; an answer of "no cgroup" is never second-guessed.
    """
    if not unit.endswith(".slice"):
        return None
    own = memory._own_cgroup_path()
    if own is None:
        return None
    root = next(
        (n for n in (own, *own.parents)
         if n.name.startswith("user@") and n.name.endswith(".service")),
        None,
    )
    if root is None:
        return None
    stem = unit[: -len(".slice")]
    parts = stem.split("-")
    path = root
    for i in range(1, len(parts)):
        path = path / ("-".join(parts[:i]) + ".slice")
    path = path / unit
    return path if path.is_dir() else None


def unit_cgroup_path(unit: str, *, refresh: bool = False) -> Path | None:
    """Directory of a user unit's cgroup, from systemd, or None. Never raises.

    None when the unit has no cgroup right now (a slice with nothing in it is
    inactive and has none) and when neither systemd nor the fallback
    derivation can place it.
    """
    if sys.platform != "linux" or not unit:
        return None
    now = time.monotonic()
    hit = _unit_cgroup_cache.get(unit)
    if hit is not None and not refresh:
        at, path = hit
        if path is not None and path.is_dir():
            return path
        if path is None and (now - at) < _UNIT_CGROUP_NEG_TTL_SECS:
            return None
    asked, rel = _systemctl_control_group(unit)
    if asked:
        path = (_CGROUP_ROOT / rel.lstrip("/")) if rel else None
        if path is not None and not path.is_dir():
            path = None
    else:
        path = _derive_slice_cgroup(unit)
    _unit_cgroup_cache[unit] = (now, path)
    return path


def session_slice_path() -> Path | None:
    """Directory of the slice sessions run in, or None when there isn't one.

    Asked of systemd (``unit_cgroup_path``), so the answer is the same from
    the supervisor, from inside a session, and from a bot that is running
    somewhere it should not be. It used to be derived from the bot's parent
    slice, which stopped being right the moment the slice moved out of
    app.slice to become top-level.
    """
    if not _scope_supported:
        return None
    return unit_cgroup_path(config.SESSION_SLICE)


def legacy_session_slice_path() -> Path | None:
    """The slice sessions ran in before 2026-12-09, while anything is in it.

    Scopes started before the move keep running there until they end, and so
    do the build daemons they left behind. None once systemd has removed it.
    """
    legacy = config.SESSION_SLICE_LEGACY
    if not legacy or legacy == config.SESSION_SLICE:
        return None
    return unit_cgroup_path(legacy)


def session_slice_roots() -> tuple[Path, ...]:
    """Extra cgroup roots the orphan scan has to cover, now that sessions moved.

    Before scopes, "our cgroup minus our process tree" found every reparented
    build daemon, because there was only one cgroup. A session's Roslyn server
    now stays in that session's scope after the session ends, where the bot's
    own ``cgroup.procs`` will never list it. Handing these roots to the scan
    keeps the reclaim path seeing exactly what it saw before. The legacy slice
    is included while it exists, so a daemon left over from before the move
    stays reclaimable.
    """
    roots: list[Path] = []
    for path in (session_slice_path(), legacy_session_slice_path()):
        if path is not None and path not in roots:
            roots.append(path)
    return tuple(roots)


def slice_headroom_mb() -> float | None:
    """MB left before the session slice's throttle line, or None.

    The line measured is ``memory.high`` when the slice carries one, falling
    back to ``memory.max`` when it does not. That preference is the whole
    point of the function and it was the other way round until 2026-09-22:
    measuring against the hard cap meant admission only engaged once the slice
    was already thousands of MB *above* its throttle line, where every cgroup
    in it is being reclaimed continuously and oomd is reading exactly that as
    stall pressure. By the time the old check fired, the kill it exists to
    prevent was already being decided. ``memory.high`` is where the kernel
    starts pushing back, so it is the budget a new session has to fit inside.

    None when sessions are not in a slice, when the slice carries neither
    limit, or when the files will not read. Admission treats None as "no
    finding", the same rule the pressure readers follow: a budget check that
    cannot measure must not refuse work. ``read_cgroup_int`` already maps the
    literal ``max`` that an unset limit reads as onto None, so an unset
    ``memory.high`` falls through to ``memory.max`` on its own.
    """
    path = session_slice_path()
    if path is None:
        return None
    limit = memory.read_cgroup_int(path / "memory.high")
    if limit is None:
        limit = memory.read_cgroup_int(path / "memory.max")
    current = memory.read_cgroup_int(path / "memory.current")
    if limit is None or current is None:
        return None
    return max(0.0, (limit - current) / _MB)
