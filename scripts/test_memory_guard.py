#!/usr/bin/env python3
"""Regression test: a session that eats the machine's RAM is reaped by the bot,
instead of the kernel reaping the bot.

The incident (2026-08-17, twice — 01:09 and 02:34): a build session in the
Ev-nova-remake repo was running diffusion upscale experiments. One of its
Python subprocesses reached ~13.7 GB resident on a 31 GB box whose 8 GB of
zram swap was already full, so the kernel's global OOM killer fired. It picked
the right victim — the experiment, not the ~220 MB bot — but every process a
session spawns lives inside the bot's systemd cgroup, and the unit's default
``OOMPolicy=stop`` meant systemd then tore down the whole unit. The bot and
every other session died with it. It happened a second time ninety minutes
later because the restart resumed the same session, which re-ran the same job.

Two things had to change, and both are asserted here.

  * The unit must survive a descendant being killed (``OOMPolicy=continue``)
    and must have a ceiling at all (``MemoryMax``), so one runaway cannot take
    the machine down to where the *global* killer has to choose.
  * The bot must notice and reap first, below that ceiling, and then tell the
    resumed session what the ceiling is — because a silent re-run is exactly
    what turned one OOM into two.

Asserted here:

  * a real three-level process tree is measured through its *descendants*: the
    grandchild holding the memory is found and named as the offender. This is
    the specific blindness that made the incident hard to see — the existing
    stall diagnostics reported "336MB" for this session, because they measured
    only the CLI supervisor and never what it had spawned
  * ``kill_tree`` reaps that grandchild, and the control case shows why it has
    to: signalling only the root leaves the runaway alive, holding all of it
  * descendants are signalled before the root, so the runaway is never
    orphaned out of the tree it was about to be reaped from
  * the reap never *waits* on the root, because asyncio spawned it and waiting
    collects the exit status the runner is still expecting: driven against real
    subprocesses, a reaped run must come back as the signal it was sent (-15,
    or -9 for a root that ignores SIGTERM) and not as 255, since the runner's
    "was this an intentional kill" test is a negative-returncode test and a
    Kill racing a reap otherwise renders as a red failure
  * the journal verdict is read correctly off the *real* recorded output of
    both kills, including the trap that systemd logs its ``memory peak``
    summary line *after* the ``oom-kill`` verdict
  * a clean previous exit is not reported as an OOM just because an older run
    in the same window died of one
  * the thresholds are ordered warn < kill < the unit's own ``MemoryMax``, so
    the bot always acts before systemd does — and, when the unit is installed on
    this machine, that the *installed* copy really carries those settings, since
    an edit to the file in git that was never copied into
    ~/.config/systemd/user reads exactly like a fix and is not one
  * the session is warned even when the kill is switched off
    (``SESSION_MEM_KILL_MB=0`` is documented as "warnings only", and a warning
    only bot.log can see is not that), without threatening to stop it at 0.0 GB
  * a reap that lands in the same instant as a finishing turn stands down, so a
    build whose edits are already on disk is not failed and re-run
  * the failure a reap reports still carries what the killed attempt got done —
    its tool calls, its commands, its cost — because that record is assigned
    onto the instance and the resumed attempt may never touch a file again, so
    losing it makes a finished build read as "no changes made"
  * the note handed to the resumed session states the numbers, says a
    re-run unchanged will die again, and warns that ``&``/``nohup`` jobs count
    against the same ceiling — the failure mode that started this
  * a reaped run auto-resumes exactly once (``MEMORY_KILL_MAX_RETRIES``),
    prefixes the note onto the resumed prompt, carries ``--resume``, tells the
    user, and gives up rather than looping
  * an ordinary build failure never enters this path

The process-tree cases spawn real processes and allocate real memory (~220 MB,
briefly). Everything else is pure.

Run: ``python scripts/test_memory_guard.py``  (exit 0 on pass).
"""

from __future__ import annotations

import _bootstrap  # noqa: F401  -- relaunches under .venv if deps are missing

import asyncio
import contextlib
import copy
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

# Same reasoning as test_context_thrash: importing bot.config runs a real
# path-map init that would drop a root marker in whoever's home this runs
# under. Nothing here depends on the map.
os.environ.setdefault("BOT_PATHS_DISABLED", "1")

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

REPO_ROOT = Path(__file__).resolve().parents[1]

from bot import config
from bot.claude import cgroups
from bot.claude import memory
from bot.claude import runner as runner_mod
from bot.claude.runner import accounts as runner_accounts
from bot.claude.runner import ClaudeRunner
from bot.claude.types import Instance, InstanceStatus, InstanceType, RunResult

# How much the planted runaway allocates. Big enough to stand out from any
# interpreter's baseline, small enough to be rude to nobody.
HOG_MB = 220

# Verbatim from `journalctl --user -u claude-bot.service -o cat`, the 01:09:56
# kill. Kept exactly as recorded, noise lines included: the "Stopping at
# filesystem boundary" line is git complaining from inside a child process, and
# it is here on purpose because it starts with "Stopping" and a start-marker
# match that is even slightly loose will trip over it.
JOURNAL_OOM = """\
2026-08-17 01:09:11 INFO    bot.claude.runner: Streaming output for t-7376
claude-bot.service: A process of this unit has been killed by the OOM killer.
claude-bot.service: The kernel OOM killer killed some processes in this unit.
Stopping at filesystem boundary (GIT_DISCOVERY_ACROSS_FILESYSTEM not set).
claude-bot.service: Failed with result 'oom-kill'.
claude-bot.service: Consumed 3h 5min 25.371s CPU time over 5h 26min 6.303s \
wall clock time, 13.9G memory peak, 96.2M memory swap peak.
claude-bot.service: Scheduled restart job, restart counter is at 1.
Starting claude-bot.service - Claude Code Discord bot...
Started claude-bot.service - Claude Code Discord bot.
2026-08-17 01:10:40 INFO    bot.app: Starting Claude Bot...
"""

# The same shape, but the run that just ended stopped cleanly. An older run in
# the window did die of OOM — reporting that one would blame a restart the user
# performed themselves on a kill from hours earlier.
JOURNAL_CLEAN_AFTER_OOM = """\
claude-bot.service: Failed with result 'oom-kill'.
claude-bot.service: Consumed 1min CPU time, 13.8G memory peak.
claude-bot.service: Scheduled restart job, restart counter is at 2.
Starting claude-bot.service - Claude Code Discord bot...
Started claude-bot.service - Claude Code Discord bot.
2026-08-17 02:35:01 INFO    bot.app: Starting Claude Bot...
2026-08-17 09:12:00 INFO    bot.app: Reboot requested, shutting down
Stopping claude-bot.service - Claude Code Discord bot...
claude-bot.service: Deactivated successfully.
claude-bot.service: Consumed 4min CPU time, 402.1M memory peak.
Stopped claude-bot.service - Claude Code Discord bot.
Starting claude-bot.service - Claude Code Discord bot...
Started claude-bot.service - Claude Code Discord bot.
2026-08-17 09:12:20 INFO    bot.app: Starting Claude Bot...
"""

# First boot after the machine came up: nothing to say about a previous run.
JOURNAL_FIRST_BOOT = """\
Starting claude-bot.service - Claude Code Discord bot...
Started claude-bot.service - Claude Code Discord bot.
2026-08-17 09:30:00 INFO    bot.app: Starting Claude Bot...
"""

# The same kill, but the unit's own "Starting" and "Started" are not adjacent --
# ExecStartPre waits up to two minutes for the NTFS volume to mount and can say
# so. A parser that bounds its search by assuming those two lines are next to
# each other reads this as a clean restart and says nothing about the OOM.
JOURNAL_OOM_SLOW_START = """\
claude-bot.service: Failed with result 'oom-kill'.
claude-bot.service: Consumed 3h 5min CPU time, 13.9G memory peak.
claude-bot.service: Scheduled restart job, restart counter is at 1.
Starting claude-bot.service - Claude Code Discord bot...
waiting for bot volume (attempt 3)
waiting for bot volume (attempt 4)
Started claude-bot.service - Claude Code Discord bot.
"""

# OOMPolicy=continue doing its job: a session's subprocess was OOM-killed and
# the unit carried on running, then was restarted deliberately hours later. The
# bot was never the victim, so nothing here should be blamed on memory -- saying
# otherwise would report an outage that did not happen.
JOURNAL_DESCENDANT_KILLED = """\
claude-bot.service: A process of this unit has been killed by the OOM killer.
claude-bot.service: The kernel OOM killer killed some processes in this unit.
2026-08-18 03:10:00 ERROR   bot.claude.runner: Memory limit for t-8001
2026-08-18 09:00:00 INFO    bot.app: Reboot requested, shutting down
Stopping claude-bot.service - Claude Code Discord bot...
claude-bot.service: Deactivated successfully.
Stopped claude-bot.service - Claude Code Discord bot.
Starting claude-bot.service - Claude Code Discord bot...
Started claude-bot.service - Claude Code Discord bot.
"""

# The bot's own stdout shares this journal, and journald orders by receipt, so a
# buffered log line can land after systemd's verdict. One containing the word
# "Succeeded" must not read as the unit having exited cleanly.
JOURNAL_OOM_NOISY_LOG = """\
claude-bot.service: Failed with result 'oom-kill'.
claude-bot.service: Consumed 13.9G memory peak.
2026-08-17 01:09:59 INFO    bot.engine.workflows: verify step Succeeded for t-7376
Starting claude-bot.service - Claude Code Discord bot...
Started claude-bot.service - Claude Code Discord bot.
"""


# --- Part 1: measuring and reaping a real process tree ------------------------
#
# The runaway is planted two levels down, under a shell, because that is the
# shape the incident had: the bot spawns the Claude CLI, the CLI runs a tool
# through a shell, and the shell runs the thing that allocates. Every level
# matters -- a walk that stops at the child finds nothing.


# The two scripts the planted tree runs, written once per test process. They
# take their arguments rather than baking them in, so the files are constant and
# a single temp dir serves every case.
_TREE_SCRIPTS: tuple[Path, Path] | None = None
_TREE_DIR: tempfile.TemporaryDirectory | None = None


def _tree_scripts() -> tuple[Path, Path]:
    """Write the inner shell and the allocating python, returning both paths."""
    global _TREE_SCRIPTS, _TREE_DIR
    if _TREE_SCRIPTS is not None:
        return _TREE_SCRIPTS

    _TREE_DIR = tempfile.TemporaryDirectory(prefix="memguard-tree-")
    base = Path(_TREE_DIR.name)

    hog = base / "hog.py"
    hog.write_text(
        "import sys, time\n"
        "buf = bytearray(int(sys.argv[1]) * 1024 * 1024)\n"
        "# Touch every page: an untouched bytearray on Linux may not be\n"
        "# resident yet, and RSS is what both the guard and the kernel count.\n"
        "for i in range(0, len(buf), 4096):\n"
        "    buf[i] = 1\n"
        "time.sleep(float(sys.argv[2]))\n",
        encoding="utf-8",
    )

    inner = base / "inner.sh"
    inner.write_text(
        "# Two statements, not one. Given a single command dash exec()s it and\n"
        "# replaces itself, which would collapse this level out of the tree and\n"
        "# quietly turn a three-level test into a two-level one.\n"
        '"$1" "$2" "$3" "$4"\n'
        "exit $?\n",
        encoding="utf-8",
    )

    _TREE_SCRIPTS = (inner, hog)
    return _TREE_SCRIPTS


def _plant_tree(hold_secs: int = 60) -> subprocess.Popen:
    """Three real processes deep: shell -> shell -> python holding HOG_MB.

    Three levels, not two, because that is the shape the incident had -- the
    bot spawns the Claude CLI, the CLI runs a tool through a shell, and the
    shell runs the thing that allocates. A walk that only looks at direct
    children finds nothing, and that is precisely the blindness being tested.
    """
    inner, hog = _tree_scripts()
    return subprocess.Popen(
        # Same exec-optimisation trap at this level: hence the trailing exit.
        [
            "/bin/sh", "-c", '/bin/sh "$1" "$2" "$3" "$4" "$5"; exit $?', "sh",
            str(inner), sys.executable, str(hog), str(HOG_MB), str(hold_secs),
        ],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )


def _wait_for_tree(pid: int, want_mb: float, timeout: float = 30.0) -> memory.TreeMemory:
    """Poll until the planted allocation is resident, or give up.

    Asks for it in one process. The shells count towards the total, so that one
    is there a few MB before the runaway itself is.
    """
    deadline = time.monotonic() + timeout
    sample = memory.sample_tree(pid)
    while time.monotonic() < deadline and sample.biggest_mb < want_mb:
        time.sleep(0.25)
        sample = memory.sample_tree(pid)
    return sample


def _check_tree_measurement(failures: list[str]) -> None:
    import psutil

    proc = _plant_tree()
    try:
        sample = _wait_for_tree(proc.pid, HOG_MB * 0.8)

        if sample.total_mb < HOG_MB * 0.8:
            failures.append(
                f"a {HOG_MB}MB runaway two levels down measured as only "
                f"{sample.total_mb:.0f}MB ({sample.proc_count} procs) — this is "
                "the 336MB blindness the incident was invisible behind"
            )
        if sample.proc_count < 3:
            failures.append(
                f"tree walk saw {sample.proc_count} process(es); the planted "
                "tree is three deep (shell, shell, python), so either the walk "
                "stopped at direct children or the tree collapsed and this case "
                "is no longer testing depth at all"
            )
        if sample.error:
            failures.append(f"tree walk reported an error: {sample.error!r}")

        # The root shell holds almost nothing. If the guard measured only the
        # root -- which is what the old diagnostics did -- it would see this.
        try:
            root_only = psutil.Process(proc.pid).memory_info().rss / (1024 * 1024)
        except psutil.Error as exc:
            failures.append(f"could not read the root's own RSS: {exc}")
            root_only = 0.0
        if root_only > HOG_MB * 0.5:
            failures.append(
                "the planted tree holds its memory in the root, so this case "
                "cannot show that descendants are counted"
            )

        # The offender has to be nameable: the message the user reads says
        # which process it was, and "python" is the whole point.
        if sample.biggest_mb < HOG_MB * 0.8:
            failures.append(
                f"biggest process reported as {sample.biggest_mb:.0f}MB, but the "
                f"runaway holds ~{HOG_MB}MB — the offender was misidentified"
            )
        if sample.biggest_pid == proc.pid:
            failures.append(
                "the root shell was named as the biggest process; the "
                "grandchild holding the memory should be"
            )
        offender = sample.offender()
        if not offender or str(sample.biggest_pid) not in offender:
            failures.append(f"offender() is not usable text: {offender!r}")
        summary = sample.summary()
        if "GB" not in summary and "MB" not in summary:
            failures.append(f"summary() carries no size: {summary!r}")
    finally:
        _hard_kill(proc)


def _hard_kill(proc: subprocess.Popen) -> None:
    """Leave nothing behind, whatever the test did or didn't get to."""
    import psutil

    try:
        parent = psutil.Process(proc.pid)
        for child in parent.children(recursive=True):
            try:
                child.kill()
            except psutil.Error:
                pass
    except psutil.Error:
        pass
    try:
        proc.kill()
    except OSError:
        pass
    try:
        proc.wait(timeout=5)
    except subprocess.TimeoutExpired:
        pass


def _check_tree_reap(failures: list[str]) -> None:
    """kill_tree takes the whole tree; killing the root alone does not."""
    import psutil

    # Control: signal only the root, the way a plain proc.terminate() would.
    proc = _plant_tree()
    orphan_pid = None
    try:
        _wait_for_tree(proc.pid, HOG_MB * 0.8)
        try:
            kids = psutil.Process(proc.pid).children(recursive=True)
            orphan_pid = kids[-1].pid if kids else None
        except psutil.Error:
            pass
        proc.terminate()
        try:
            proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            pass
        time.sleep(0.5)
        if orphan_pid is None:
            failures.append("control case could not find the grandchild to watch")
        elif not psutil.pid_exists(orphan_pid):
            failures.append(
                "signalling only the root also took the grandchild down, so "
                "this case cannot show why kill_tree walks the tree"
            )
    finally:
        _hard_kill(proc)
        if orphan_pid is not None:
            try:
                psutil.Process(orphan_pid).kill()
            except psutil.Error:
                pass

    # The real thing.
    proc = _plant_tree()
    try:
        _wait_for_tree(proc.pid, HOG_MB * 0.8)
        try:
            watched = [c.pid for c in psutil.Process(proc.pid).children(recursive=True)]
        except psutil.Error:
            watched = []
        if not watched:
            failures.append("kill_tree case could not find any descendant to watch")

        signalled = memory.kill_tree(proc.pid, grace_secs=2.0)
        if not signalled:
            failures.append("kill_tree reported signalling nothing at all")
        # Every signalled name should be recognisable text, not a repr.
        if any(not isinstance(s, str) or not s for s in signalled):
            failures.append(f"kill_tree returned unusable labels: {signalled!r}")

        time.sleep(0.5)
        alive = [pid for pid in watched if psutil.pid_exists(pid)]
        # A zombie still "exists" until reaped; the parent is gone, so check it
        # is not actually running.
        still_running = []
        for pid in alive:
            try:
                if psutil.Process(pid).status() != psutil.STATUS_ZOMBIE:
                    still_running.append(pid)
            except psutil.Error:
                pass
        if still_running:
            failures.append(
                f"kill_tree left the runaway alive (pids {still_running}) — it "
                "would keep its memory and drop out of every later tree walk"
            )
        if psutil.pid_exists(proc.pid):
            try:
                if psutil.Process(proc.pid).status() != psutil.STATUS_ZOMBIE:
                    failures.append("kill_tree left the root process running")
            except psutil.Error:
                pass
    finally:
        _hard_kill(proc)


def _check_descendants_signalled_first(failures: list[str]) -> None:
    """Order matters: the root must not be signalled before its children.

    Kill the CLI first and the runaway is reparented to init — still holding
    every byte, and no longer a descendant of anything the guard walks. It
    would then be invisible to the check that was about to reap it.
    """
    import types

    order: list[str] = []

    class _NoSuchProcess(Exception):
        pass

    class _Recorder:
        """Stands in for one process; records the order it is signalled in."""

        def __init__(self, pid, label):
            self.pid = pid
            self.label = label

        def name(self):
            return self.label

        def children(self, recursive=False):
            # Root has two levels below it, so "signal descendants first" has
            # to mean deepest-first, not merely "before the root".
            if self.label != "root":
                return []
            return [_Recorder(2, "child"), _Recorder(3, "grandchild")]

        def memory_info(self):
            return types.SimpleNamespace(rss=1024 * 1024)

        def status(self):
            # Everything obeyed SIGTERM. A process that has exited but not yet
            # been reaped reads as a zombie, which is what tells the escalation
            # to leave it alone.
            return "zombie"

        def terminate(self):
            order.append(self.label)

        def kill(self):
            order.append(self.label + ":kill")

    waited_on: list[int] = []

    def _wait_procs(procs, timeout=None):
        procs = list(procs)
        waited_on.extend(p.pid for p in procs)
        return procs, []

    fake = types.ModuleType("psutil")
    fake.Process = lambda pid: _Recorder(pid, "root")  # type: ignore[attr-defined]
    fake.NoSuchProcess = _NoSuchProcess  # type: ignore[attr-defined]
    fake.AccessDenied = _NoSuchProcess  # type: ignore[attr-defined]
    fake.Error = _NoSuchProcess  # type: ignore[attr-defined]
    fake.STATUS_ZOMBIE = "zombie"  # type: ignore[attr-defined]
    # Everything died on SIGTERM, so no SIGKILL round is expected.
    fake.wait_procs = _wait_procs  # type: ignore[attr-defined]

    saved = sys.modules.get("psutil")
    sys.modules["psutil"] = fake
    try:
        memory.kill_tree(1, grace_secs=0.0)
    except Exception as exc:
        failures.append(f"kill_tree raised against a stubbed tree: {exc!r}")
    finally:
        if saved is not None:
            sys.modules["psutil"] = saved
        else:  # pragma: no cover -- psutil is a hard dependency here
            del sys.modules["psutil"]

    terminated = [o for o in order if not o.endswith(":kill")]
    if terminated and terminated[-1] != "root":
        failures.append(
            "kill_tree signalled the root before its descendants "
            f"(order: {order}) — that orphans the runaway instead of reaping it"
        )
    if set(terminated) != {"root", "child", "grandchild"}:
        failures.append(
            f"kill_tree did not signal the whole tree, only {terminated}"
        )
    # Root-last is not enough. Signalling the middle level before the bottom
    # one reparents the bottom one to init just as surely as signalling the root
    # first would, and that is where the memory actually is.
    if "grandchild" in terminated and "child" in terminated:
        if terminated.index("grandchild") > terminated.index("child"):
            failures.append(
                "kill_tree signalled a parent before the process below it "
                f"(order: {order}) — the deepest process is reparented out of "
                "the tree while its parent is still dying"
            )
    # The root is asyncio's child, and psutil.wait_procs calls waitpid on any
    # child of this process. See _check_root_reaping_left_to_asyncio for the
    # observable damage; this pins the mechanism at the call itself, where the
    # mistake would actually be reintroduced.
    if 1 in waited_on:
        failures.append(
            "kill_tree waited on the tree's root (pids waited on: "
            f"{waited_on}) — that reaps the CLI's exit status out from under "
            "asyncio, which then reports 255 instead of the signal"
        )
    if "root:kill" in order:
        failures.append(
            "kill_tree SIGKILLed a root that had already exited — a no-op "
            "signal with a log line claiming it ignored SIGTERM"
        )


# --- Part 2: reading the previous run's verdict off the journal ---------------


def _naive_reverse_scan(text: str) -> str | None:
    """The logic this module was first written with, kept as a regression pin.

    It walked backwards from the newest line and treated systemd's
    "Consumed ... memory peak" summary as the boundary of the previous run.
    systemd emits that summary *after* its "Failed with result" verdict, so on
    the real journal of a real OOM kill this stops one line too early and
    reports no OOM -- silently, for the exact incident it was written for.
    """
    for line in reversed(text.splitlines()):
        if "Consumed" in line and "memory peak" in line:
            return None
        if "Failed with result 'oom-kill'" in line:
            return "oom"
    return None


def _check_journal_verdict(failures: list[str]) -> None:
    # The fixture has to keep the shape that broke the original parser,
    # otherwise the cases below stop guarding anything. If this ever passes,
    # the fixture was edited into a journal systemd does not actually produce.
    if _naive_reverse_scan(JOURNAL_OOM) is not None:
        failures.append(
            "the OOM fixture no longer has the verdict-before-memory-peak "
            "ordering that systemd really emits, so it has stopped covering "
            "the bug the current parser exists to fix"
        )

    verdict = memory._verdict_from_journal(JOURNAL_OOM)
    if not verdict:
        failures.append(
            "the real recorded journal of the 01:09 OOM kill was read as "
            "'not an OOM' — the sessions it interrupted would still be told "
            "only 'interrupted by bot restart'"
        )
    elif "memory" not in verdict.lower():
        failures.append(f"OOM verdict text does not mention memory: {verdict!r}")

    if memory._verdict_from_journal(JOURNAL_CLEAN_AFTER_OOM) is not None:
        failures.append(
            "a clean restart was blamed on an OOM kill from an earlier run in "
            "the same window"
        )
    if memory._verdict_from_journal(JOURNAL_FIRST_BOOT) is not None:
        failures.append("a first boot was reported as following an OOM kill")

    if not memory._verdict_from_journal(JOURNAL_OOM_SLOW_START):
        failures.append(
            "an OOM kill was missed because ExecStartPre logged something "
            "between the unit's 'Starting' and 'Started' lines — on a slow "
            "volume mount, which is exactly when the bot restarts, the reason "
            "would go unreported"
        )
    if memory._verdict_from_journal(JOURNAL_DESCENDANT_KILLED) is not None:
        failures.append(
            "a session subprocess being OOM-killed was reported as the BOT "
            "having been killed; under OOMPolicy=continue the unit survives "
            "that, so this would announce an outage that never happened"
        )
    if not memory._verdict_from_journal(JOURNAL_OOM_NOISY_LOG):
        failures.append(
            "a bot log line containing 'Succeeded' was mistaken for the unit "
            "exiting cleanly, masking the real OOM verdict behind it"
        )
    if memory._verdict_from_journal("") is not None:
        failures.append("empty journal output produced a verdict")
    # No systemd start line at all: started by hand, nothing can be concluded.
    if memory._verdict_from_journal(
        "claude-bot.service: Failed with result 'oom-kill'.\n"
    ) is not None:
        failures.append(
            "a verdict was returned with no start marker in the window, so it "
            "cannot know which run that kill belonged to"
        )

    # And against the live system, which must at least not throw or hang.
    try:
        memory.previous_run_was_oom_killed()
    except Exception as exc:
        failures.append(f"previous_run_was_oom_killed raised: {exc!r}")


def _check_marker_roundtrip(failures: list[str]) -> None:
    tmp = Path(tempfile.mkdtemp(prefix="oom-marker-"))
    try:
        reason = "the machine ran out of memory and the kernel killed the bot"
        memory.write_oom_marker(tmp, reason)
        got = memory.read_oom_marker(tmp)
        if got != reason:
            failures.append(f"OOM marker did not survive a round trip: {got!r}")
        # Stale markers must not re-announce an old outage on every restart.
        if memory.read_oom_marker(tmp, max_age_secs=0) is not None:
            failures.append("an expired OOM marker was still reported as news")
        memory.clear_oom_marker(tmp)
        if memory.read_oom_marker(tmp) is not None:
            failures.append("clear_oom_marker left the marker readable")
        # A missing marker is the common case and must be quiet.
        if memory.read_oom_marker(Path(tmp) / "nope") is not None:
            failures.append("a missing marker produced a reason")
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


# --- Part 3: the ceiling, and where the bot's own limits sit relative to it ---


def _unit_settings() -> dict[str, str]:
    text = (REPO_ROOT / "scripts" / "claude-bot.service").read_text(encoding="utf-8")
    out: dict[str, str] = {}
    for line in text.splitlines():
        line = line.strip()
        if line.startswith("#") or "=" not in line:
            continue
        key, _, val = line.partition("=")
        out[key.strip()] = val.strip()
    return out


def _as_mb(value: str) -> float | None:
    m = re.fullmatch(r"(\d+(?:\.\d+)?)\s*([KMGT]?)", value.strip())
    if not m:
        return None
    scale = {"": 1 / (1024 * 1024), "K": 1 / 1024, "M": 1.0,
             "G": 1024.0, "T": 1024.0 * 1024}[m.group(2)]
    return float(m.group(1)) * scale


def _check_unit_file(failures: list[str]) -> None:
    settings = _unit_settings()

    if settings.get("OOMPolicy") != "continue":
        failures.append(
            "the unit does not set OOMPolicy=continue, so a descendant being "
            "OOM-killed still takes the whole bot down — which is exactly what "
            "happened twice on 2026-08-17"
        )
    if settings.get("Restart") not in ("always", "on-failure"):
        failures.append(
            f"the unit's Restart= is {settings.get('Restart')!r}; the bot has "
            "to come back on its own after a kill"
        )

    max_mb = _as_mb(settings.get("MemoryMax", ""))
    high_mb = _as_mb(settings.get("MemoryHigh", ""))
    if max_mb is None:
        failures.append(
            "the unit has no MemoryMax, so one runaway can still push the "
            "machine to where the *global* OOM killer has to choose a victim"
        )
    if high_mb is None:
        failures.append("the unit has no MemoryHigh to throttle against")
    if max_mb is not None and high_mb is not None and not high_mb < max_mb:
        failures.append(
            f"MemoryHigh ({high_mb:.0f}MB) is not below MemoryMax "
            f"({max_mb:.0f}MB), so the throttle never applies before the cap"
        )

    # The ordering that matters: the bot reaps one session before systemd caps
    # the whole unit, so the blast radius is one job rather than everything.
    if not config.SESSION_MEM_WARN_MB < config.SESSION_MEM_KILL_MB:
        failures.append(
            f"warn ({config.SESSION_MEM_WARN_MB}MB) is not below kill "
            f"({config.SESSION_MEM_KILL_MB}MB), so the warning is useless"
        )
    if max_mb is not None and not config.SESSION_MEM_KILL_MB < max_mb:
        failures.append(
            f"the bot's own kill threshold ({config.SESSION_MEM_KILL_MB}MB) is "
            f"not below the unit's MemoryMax ({max_mb:.0f}MB) — systemd would "
            "cap the unit before the bot ever reaped the one session at fault"
        )
    if config.SESSION_MEM_CHECK_SECS <= 0 or config.SESSION_MEM_CHECK_SECS > 120:
        failures.append(
            f"memory is sampled every {config.SESSION_MEM_CHECK_SECS}s; that is "
            "either never or constantly"
        )


def _check_runtime_readings(failures: list[str]) -> None:
    """The two readings the guard's decisions and messages are built from."""
    avail = memory.available_mb()
    if avail is not None and avail <= 0:
        failures.append(f"available_mb() reported {avail}MB of usable memory")
    if sys.platform == "linux" and avail is None:
        failures.append("available_mb() returned nothing on Linux")

    # cgroup_memory() always returns a record; it is the *fields* that can be
    # missing, so that is what has to be checked. If there is a cgroup v2 path
    # to read at all, the anon figure has to come back: the guard's own log
    # line and the over-high comparison are built on it.
    cg = memory.cgroup_memory()
    if memory._own_cgroup_path() is not None and cg.anon_mb is None:
        failures.append(
            "this process has a cgroup v2 path but no anonymous-memory figure "
            "was read from it"
        )
    for field in ("anon_mb", "file_mb", "max_mb"):
        val = getattr(cg, field)
        if val is not None and val < 0:
            failures.append(f"cgroup {field} read as negative: {val}")


def _installed_unit_settings() -> dict[str, str] | None:
    """What systemd is *actually* enforcing, or None if it can't be asked.

    The repo file is a template; the copy under ~/.config/systemd/user is what
    protects the running bot, and nothing keeps them in step. An edit to the
    template that is never installed reads as a fix and is not one.
    """
    if sys.platform != "linux" or not shutil.which("systemctl"):
        return None
    props = ("LoadState", "OOMPolicy", "MemoryMax", "MemoryHigh")
    try:
        proc = subprocess.run(
            ["systemctl", "--user", "show", "claude-bot.service",
             *[f"-p{p}" for p in props]],
            capture_output=True, text=True, timeout=15,
        )
    except (subprocess.SubprocessError, OSError):
        return None
    if proc.returncode != 0:
        return None
    out: dict[str, str] = {}
    for line in proc.stdout.splitlines():
        key, _, val = line.partition("=")
        out[key.strip()] = val.strip()
    # not-found / masked / no user manager reachable — nothing to compare against
    if out.get("LoadState") != "loaded":
        return None
    return out


def _check_installed_unit(failures: list[str]) -> None:
    """The live unit must carry the settings, not just the file in git."""
    live = _installed_unit_settings()
    if live is None:
        return  # not installed here (CI, another host) — nothing to check

    if live.get("OOMPolicy") != "continue":
        failures.append(
            f"the INSTALLED unit has OOMPolicy={live.get('OOMPolicy')!r} even "
            "though scripts/claude-bot.service says continue — the running bot "
            "still dies whenever a session's subprocess is OOM-killed. Copy the "
            "file to ~/.config/systemd/user/ and run "
            "`systemctl --user daemon-reload`"
        )
    # systemd reports these in bytes, or the literal "infinity" when unset.
    for prop in ("MemoryMax", "MemoryHigh"):
        raw = live.get(prop, "")
        if raw in ("", "infinity"):
            failures.append(
                f"the INSTALLED unit has no {prop}, so the running bot has no "
                "ceiling regardless of what the repo file says"
            )
            continue
        try:
            live_mb = int(raw) / (1024 * 1024)
        except ValueError:
            failures.append(f"could not read the installed {prop}: {raw!r}")
            continue
        want_mb = _as_mb(_unit_settings().get(prop, ""))
        if want_mb is not None and abs(live_mb - want_mb) > 1.0:
            failures.append(
                f"the installed unit's {prop} is {live_mb:.0f}MB but the repo "
                f"file says {want_mb:.0f}MB — they have drifted apart, so the "
                "harness above is checking a number nothing enforces"
            )


def _check_guard_messages(failures: list[str]) -> None:
    """The two things the user reads, and the one decision that cancels a reap."""
    tree = memory.TreeMemory(
        total_mb=13721.0, proc_count=7,
        biggest_pid=282313, biggest_name="python", biggest_mb=13001.0,
    )

    killed = runner_mod._memory_kill_detail(tree, config.SESSION_MEM_KILL_MB)
    if "13.4 GB" not in killed:
        failures.append(f"the kill notice omits what the tree reached: {killed!r}")
    if "7 processes" not in killed:
        failures.append(
            f"the kill notice does not say the figure is a sum over the "
            f"session's processes: {killed!r}"
        )
    if "282313" not in killed:
        failures.append(f"the kill notice does not name the offender: {killed!r}")
    # The figure is a SUM. Calling the biggest process "most of it" would
    # misdirect the reader on exactly the sessions that are hardest to diagnose.
    if "most of it" in killed.lower():
        failures.append(
            "the kill notice calls the largest process 'most of it', but the "
            "headline number is a sum across the whole tree"
        )

    armed = runner_mod._memory_warning_detail(tree, 12288)
    if "12.0 GB" not in armed:
        failures.append(
            f"the warning does not say where the session will be stopped: {armed!r}"
        )
    # SESSION_MEM_KILL_MB=0 is documented as "warnings only". The session still
    # has to hear the warning -- it was once gated on the kill being armed, so
    # the only place it landed in that mode was bot.log, where nobody is looking.
    unarmed = runner_mod._memory_warning_detail(tree, 0)
    if "13.4 GB" not in unarmed or "282313" not in unarmed:
        failures.append(
            f"with the kill switched off the warning lost its numbers: {unarmed!r}"
        )
    if "0.0 GB" in unarmed:
        failures.append(
            "with the kill switched off the warning still threatens to stop the "
            f"session, at 0.0 GB: {unarmed!r}"
        )
    if "switched off" not in unarmed.lower():
        failures.append(
            f"warnings-only mode does not say that nothing will stop it: {unarmed!r}"
        )

    # A reap decided on a 30s cadence can land while the CLI is flushing the
    # result that says the turn finished. Failing that run would auto-resume a
    # build whose edits are already on disk and whose answer is already captured.
    done = [{"type": "assistant"}, {"type": "result", "is_error": False}]
    if not runner_mod._turn_completed_successfully(done):
        failures.append(
            "a completed turn was not recognised, so a reap landing in the same "
            "instant would report the finished run as a memory failure and "
            "re-run work that is already on disk"
        )
    # A result event with no is_error field is a completed turn -- extract_result
    # reads the same default, and the two must not disagree about it.
    if not runner_mod._turn_completed_successfully([{"type": "result"}]):
        failures.append(
            "a result event without an is_error field was read as a failure, "
            "which is the opposite of what extract_result does with it"
        )
    if runner_mod._turn_completed_successfully(
        [{"type": "result", "is_error": True}]
    ):
        failures.append(
            "a FAILED result event cancelled the reap, so a session killed for "
            "memory would be reported as an ordinary error with no note and no "
            "resume"
        )
    if runner_mod._turn_completed_successfully([{"type": "assistant"}]):
        failures.append(
            "a reap was cancelled by a stream with no result event at all — "
            "that is the normal shape of a killed run, so no memory kill would "
            "ever be reported"
        )
    # A run that waited on a background job has two result events, and the tie
    # has to break the same way extract_result breaks it (the last one wins).
    # Breaking it the other way would stand the reap down on a run that is then
    # reported as an ordinary failure, with no explanation and no resume.
    if runner_mod._turn_completed_successfully([
        {"type": "result", "is_error": False},
        {"type": "result", "is_error": True},
    ]):
        failures.append(
            "an early success result outvoted the final failure result, which "
            "is not how extract_result reads the same stream"
        )
    # A result written before a background job finished is not the end of the
    # run: the job can be what blew the ceiling, and the model has not seen it.
    job = {"type": "system", "subtype": "background_tasks_changed",
           "tasks": [{"task_id": "b1", "description": "Run the tests"}]}
    job_ended = {"type": "system", "subtype": "background_tasks_changed", "tasks": []}
    started = {"type": "result", "is_error": False}
    if runner_mod._turn_completed_successfully([job, started]):
        failures.append(
            "a reap was cancelled while a background job was still open, so a job "
            "that hit the memory ceiling is reported as the message written when "
            "it started"
        )
    if runner_mod._turn_completed_successfully([job, started, job_ended]):
        failures.append(
            "a reap was cancelled in the gap after a background job ended, before "
            "the model had been woken to read its outcome"
        )
    if not runner_mod._turn_completed_successfully([job, started, job_ended, started]):
        failures.append(
            "the result that follows a background job was not recognised as "
            "completing the run"
        )


def _check_kill_result_keeps_the_work_record(failures: list[str]) -> None:
    """A reaped attempt still has to report what it got done before it died.

    ``_carry_forward_work_record`` folds the aborted attempt's record into the
    attempt that replaces it, and it can only forward what the aborted result
    carries. Built from scratch instead of from the captured events, the reap
    result carries nothing — so a build that made every one of its edits and was
    then reaped comes back with an empty tool list, and the chain reads that list
    to decide whether a build changed code at all.
    """
    tree = memory.TreeMemory(
        total_mb=13721.0, proc_count=7,
        biggest_pid=282313, biggest_name="python", biggest_mb=13001.0,
    )
    # The shape a reaped run really leaves behind: turns of real work, tool
    # calls, and NO `result` event, because the CLI never got to emit one.
    events = [
        {"type": "system", "subtype": "init", "session_id": BORN_SESSION},
        {"type": "assistant", "message": {"content": [
            {"type": "tool_use", "name": "Edit", "input": {"file_path": "a.py"}},
        ]}},
        {"type": "assistant", "message": {"content": [
            {"type": "tool_use", "name": "Bash",
             "input": {"command": "python upscale.py --tile 512"}},
        ]}},
    ]

    result = runner_mod._memory_kill_result(
        events, tree, avail_mb=1200.0,
        session_id=BORN_SESSION, poisoning=["/main/repo/a.py"],
    )

    if not result.is_error:
        failures.append("a reaped run was not reported as a failure")
    if "Edit" not in (result.tools_used or []):
        failures.append(
            "the reaped attempt's tool list came back empty, so the resumed "
            "attempt inherits nothing and a build that made all of its edits "
            f"before being reaped renders as 'no changes made': "
            f"{result.tools_used!r}"
        )
    if not any("upscale.py" in c for c in (result.bash_commands or [])):
        failures.append(
            f"the reaped attempt's command log was lost: {result.bash_commands!r}"
        )
    if result.session_id != BORN_SESSION:
        failures.append(
            f"the reaped result carries no resumable session id: "
            f"{result.session_id!r}"
        )
    if result.path_poisoning != ["/main/repo/a.py"]:
        failures.append(
            f"main-repo path hits detected before the reap were dropped: "
            f"{result.path_poisoning!r}"
        )
    # And the message the user actually reads — finalize_run prefers
    # error_message over result_text, so this is the sentence that lands.
    msg = result.error_message or ""
    if "13.4 GB" not in msg or "282313" not in msg:
        failures.append(f"the reap failure does not say what happened: {msg!r}")
    if "1.2 GB" not in msg:
        failures.append(
            f"the reap failure omits how little was free machine-wide: {msg!r}"
        )
    note = result.memory_kill_note or ""
    if "{" in note or "}" in note or "13.4" not in note:
        failures.append(f"the resume note is unfilled or wrong: {note!r}")

    # No reading of free memory available: the note must still be a sentence.
    bare = runner_mod._memory_kill_result([], tree, None, None, None)
    if "{" in (bare.memory_kill_note or ""):
        failures.append("the resume note left a placeholder when free RAM was unknown")
    if "None" in (bare.error_message or ""):
        failures.append(
            f"the reap failure printed a None: {bare.error_message!r}"
        )


def _check_nudge_text(failures: list[str]) -> None:
    note = config.MEMORY_KILL_NUDGE_TEMPLATE.format(
        peak_gb="13.7", limit_gb="12.0",
        offender="python (pid 282313)", avail_gb="1.2",
    )
    if "{" in note or "}" in note:
        failures.append(f"nudge template left an unfilled placeholder: {note!r}")
    for needed, why in (
        ("13.7", "the peak it actually reached"),
        ("12.0", "the ceiling it has to fit under"),
        ("282313", "which process was at fault"),
    ):
        if needed not in note:
            failures.append(f"the note handed to the session omits {why}")
    low = note.lower()
    if "again" not in low:
        failures.append(
            "the note does not warn that re-running unchanged will be killed "
            "again — the agent's default move is to retry verbatim"
        )
    if "nohup" not in low and "background" not in low:
        failures.append(
            "the note does not mention that background jobs count against the "
            "same ceiling, which is how the original runaway outlived its turn"
        )
    if "git status" not in low and "not lost" not in low:
        failures.append(
            "the note does not tell the session its edits are still on disk, "
            "so it may redo work it already finished"
        )


# --- Part 4: the reaped run resumes itself, once ------------------------------


class _FakeStdin:
    def __init__(self, sink: list[str]) -> None:
        self._sink = sink

    def write(self, data):
        self._sink.append(
            data.decode("utf-8") if isinstance(data, bytes) else str(data)
        )
        return None

    async def drain(self):
        return None

    def close(self):
        return None

    async def wait_closed(self):
        return None


class _FakeProc:
    _next_pid = 94001

    def __init__(self, sink: list[str]):
        self.pid = _FakeProc._next_pid
        _FakeProc._next_pid += 1
        self.returncode = 0
        self.stdin = _FakeStdin(sink)
        self.stdout = None
        self.stderr = None

    def kill(self):
        return None

    async def wait(self):
        return 0


INSTANCE_ID = "t-memhog"
BORN_SESSION = "9c31f0de-4a55-4a1e-9d0b-2f7a51c6b8e3"


class _Harness:
    """One scripted run of the real recovery cascade, stubbed at the subprocess
    boundary only — so the branch under test is the shipped one."""

    def __init__(self, tmp: str, outcomes: list[RunResult]):
        self.account = os.path.join(tmp, "acct_primary")
        self.repo = os.path.join(tmp, "repo")
        for p in (self.account, self.repo):
            os.makedirs(p, exist_ok=True)
        self.outcomes = outcomes
        self.spawn_argvs: list[list[str]] = []
        self.prompts: list[str] = []
        self.progress: list[tuple[str, str]] = []

    async def run(self, *, session_id: str | None = None) -> tuple[RunResult, Instance]:
        saved_accounts = list(config.CLAUDE_ACCOUNTS)
        saved_spawn = asyncio.create_subprocess_exec
        saved_unusable = runner_accounts.unusable_reason
        config.CLAUDE_ACCOUNTS[:] = [self.account]
        runner_accounts.unusable_reason = lambda acct: None  # type: ignore[assignment]

        async def fake_spawn(*args, **kwargs):
            self.spawn_argvs.append(list(args))
            return _FakeProc(self.prompts)

        asyncio.create_subprocess_exec = fake_spawn  # type: ignore[assignment]

        runner = ClaudeRunner()
        calls = {"n": 0}

        async def fake_stream_output(proc, instance, on_progress, on_stall, **kw):
            i = calls["n"]
            calls["n"] += 1
            # Past the script, keep returning the last outcome: a repeat
            # offender has to be stopped by the retry cap, not by the script
            # running out of answers.
            return copy.deepcopy(self.outcomes[min(i, len(self.outcomes) - 1)])

        runner._stream_output = fake_stream_output  # type: ignore[assignment]

        async def on_progress(headline, detail="", **kw):
            self.progress.append((headline, detail))

        instance = Instance(
            id=INSTANCE_ID,
            name=None,
            instance_type=InstanceType.TASK,
            prompt="Upscale every sprite sheet to 4x and compare the tilings.",
            repo_name="Ev-nova-remake",
            repo_path=self.repo,
            status=InstanceStatus.RUNNING,
            session_id=session_id,
            mode="build",
        )
        runner._active_tasks.add(instance.id)
        try:
            result = await runner.run(instance, on_progress=on_progress)
        finally:
            runner._active_tasks.discard(instance.id)
            asyncio.create_subprocess_exec = saved_spawn  # type: ignore[assignment]
            runner_accounts.unusable_reason = saved_unusable  # type: ignore[assignment]
            config.CLAUDE_ACCOUNTS[:] = saved_accounts
        return result, instance

    def resume_ids(self) -> list[str | None]:
        out: list[str | None] = []
        for argv in self.spawn_argvs:
            out.append(argv[argv.index("--resume") + 1] if "--resume" in argv else None)
        return out


def _reap_result() -> RunResult:
    """What the runner produces after it reaps a session for memory."""
    return RunResult(
        is_error=True,
        error_message=(
            "Stopped: this session's processes reached 13.7 GB of memory, over "
            "the 12.0 GB ceiling for one session."
        ),
        session_id=BORN_SESSION,
        num_turns=31,
        # The reaped attempt did the editing. Whether that survives into the
        # attempt that replaces it decides whether the chain sees a build that
        # changed code or one that changed nothing.
        tools_used=["Read", "Edit", "Bash"],
        bash_commands=["python upscale.py --tile 512"],
        memory_kill_note=config.MEMORY_KILL_NUDGE_TEMPLATE.format(
            peak_gb="13.7", limit_gb="12.0",
            offender="python (pid 282313)", avail_gb="1.2",
        ),
    )


def _success() -> RunResult:
    return RunResult(
        is_error=False,
        result_text="Reduced the tile size to 96 and processed the sheets in batches of 4.",
        session_id=BORN_SESSION,
        num_turns=12,
    )


async def _check_root_reaping_left_to_asyncio(failures: list[str]) -> None:
    """The reap must not steal the CLI's exit status from asyncio.

    ``psutil.wait_procs`` calls ``os.waitpid`` on any process that is a child of
    this one, and the tree's root is precisely that — asyncio spawned it. Waiting
    on it there means asyncio's own watcher finds the status already collected
    and falls back to reporting **255**, which is not a signal-shaped returncode.
    The runner's intentional-kill classifier requires one (``rc < 0``), so the
    visible damage is a Kill or Steer landing in the same moment as a reap
    rendering as a red failure instead of the quiet stop the user asked for.

    Driven against real subprocesses because that is the only place the bug
    lives: every stub of ``wait_procs`` in this file returns without calling
    ``waitpid``, so a stub can only pin the call, never the consequence.
    """
    # A root with a child, so the descendant branch runs too.
    spawn = (
        "import subprocess,sys,time; "
        "subprocess.Popen([sys.executable,'-c','import time; time.sleep(60)']); "
        "print('up', flush=True); time.sleep(60)"
    )
    ignores_sigterm = (
        "import signal,time; signal.signal(signal.SIGTERM, signal.SIG_IGN); "
        "print('up', flush=True); time.sleep(60)"
    )

    async def _reap(code: str, grace: float) -> tuple[int | None, float, int]:
        proc = await asyncio.create_subprocess_exec(
            sys.executable, "-u", "-c", code,
            stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
        )
        try:
            await asyncio.wait_for(proc.stdout.readline(), timeout=20)
            started = time.monotonic()
            signalled = await asyncio.to_thread(memory.kill_tree, proc.pid, grace)
            waited = time.monotonic() - started
            rc = await asyncio.wait_for(proc.wait(), timeout=20)
            return rc, waited, len(signalled)
        finally:
            if proc.returncode is None:  # pragma: no cover -- cleanup only
                proc.kill()
                await proc.wait()

    try:
        rc, _waited, count = await _reap(spawn, 5.0)
    except (asyncio.TimeoutError, OSError) as exc:
        failures.append(f"could not drive a real reap: {exc!r}")
        return
    if rc != -15:
        failures.append(
            f"after a reap, asyncio reported returncode {rc} rather than -15 "
            "(SIGTERM). 255 means psutil collected the exit status first, which "
            "costs the runner its 'was this an intentional kill' test"
        )
    if count < 2:
        failures.append(
            f"reaped a two-process tree but only signalled {count}"
        )

    # A root that ignores SIGTERM must still be escalated — the poll that
    # replaced the wait has to have a deadline, not just a zombie check.
    try:
        rc, waited, _count = await _reap(ignores_sigterm, 1.0)
    except (asyncio.TimeoutError, OSError) as exc:
        failures.append(f"could not drive a SIGTERM-ignoring reap: {exc!r}")
        return
    if rc != -9:
        failures.append(
            f"a root that ignores SIGTERM ended with returncode {rc}, not -9 — "
            "it was never escalated to SIGKILL, so the memory it holds survives "
            "the reap that was supposed to free it"
        )
    if waited >= 4.0:
        failures.append(
            f"escalating a 1s grace took {waited:.1f}s — the root is being "
            "waited on for longer than its grace period"
        )


async def _check_auto_resume(failures: list[str]) -> None:
    tmp = tempfile.mkdtemp(prefix="memguard-")
    try:
        # A reap on attempt 1, then the session fits the job into the ceiling.
        h = _Harness(tmp, [_reap_result(), _success()])
        result, instance = await h.run(session_id=None)

        if result.is_error:
            failures.append(
                "a reaped run was not auto-resumed; it dead-ended on a Retry "
                f"button instead: {result.error_message!r}"
            )
        if len(h.spawn_argvs) != 2:
            failures.append(
                f"expected 2 attempts (reap then resume), got {len(h.spawn_argvs)}"
            )
        if h.resume_ids()[1:2] != [BORN_SESSION]:
            failures.append(
                "the resumed attempt did not carry --resume with the session "
                f"the reaped process created: {h.resume_ids()}"
            )
        if len(h.prompts) >= 2:
            first, second = h.prompts[0], h.prompts[1]
            if "13.7" in first:
                failures.append("the first attempt was told about a kill that hadn't happened")
            if "13.7" not in second or "12.0" not in second:
                failures.append(
                    "the resumed attempt's prompt does not carry the memory "
                    "note, so it will size the job exactly the same way again"
                )
            if instance.prompt not in second:
                failures.append("the resumed prompt lost the original task text")
        else:
            failures.append(f"only {len(h.prompts)} prompt(s) were written")
        if not any("memory" in head.lower() for head, _ in h.progress):
            failures.append(
                f"the user was never told why it restarted: {h.progress}"
            )
        if getattr(instance, "_memory_kill_note", None):
            failures.append(
                "the memory note was left on the instance after the resume; a "
                "cooldown re-queue hours later would open with stale news"
            )
        # The resumed attempt reported no tools of its own (it only confirmed
        # the work was already there), so everything in this list has to have
        # been carried forward from the attempt that was reaped. finalize_run
        # ASSIGNS this onto the Instance, so whatever is missing here is gone.
        if "Edit" not in (result.tools_used or []):
            failures.append(
                "the reaped attempt's tool list did not survive into the run "
                "that replaced it, so a build that made every edit before "
                "being reaped reports as having changed no code: "
                f"{result.tools_used!r}"
            )
        if not any("upscale.py" in c for c in (result.bash_commands or [])):
            failures.append(
                "the reaped attempt's command log was dropped on resume: "
                f"{result.bash_commands!r}"
            )

        # A session that keeps hitting the wall must stop, not loop.
        h2 = _Harness(tmp, [_reap_result()])
        result2, _ = await h2.run(session_id=BORN_SESSION)
        expected = config.MEMORY_KILL_MAX_RETRIES + 1
        if len(h2.spawn_argvs) != expected:
            failures.append(
                f"a repeat offender ran {len(h2.spawn_argvs)} times; "
                f"MEMORY_KILL_MAX_RETRIES={config.MEMORY_KILL_MAX_RETRIES} "
                f"allows {expected}"
            )
        if not result2.is_error:
            failures.append("a run that never fit the ceiling was reported as success")
        if result2.is_error and "memory" not in (result2.error_message or "").lower():
            failures.append(
                f"the surfaced error hides the real cause: {result2.error_message!r}"
            )
        if result2.killed_intentionally:
            failures.append(
                "a memory reap was reported as a user-requested stop; nobody "
                "asked for it and it is a real failure"
            )

        # An ordinary failure must not touch any of this.
        h3 = _Harness(tmp, [RunResult(
            is_error=True, error_message="error: pathspec 'main' did not match",
            session_id=BORN_SESSION,
        )])
        result3, _ = await h3.run(session_id=BORN_SESSION)
        if len(h3.spawn_argvs) != 1:
            failures.append(
                f"an ordinary build failure was retried as a memory reap "
                f"({len(h3.spawn_argvs)} attempts)"
            )
        if not result3.is_error:
            failures.append("an ordinary build failure was swallowed")
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


# --- Part 5: the machine, not just the session --------------------------------
#
# The 2026-08-21 event is the one everything above structurally cannot catch.
# No session breached its ceiling; the bot's cgroup recorded oom_kill 0 and
# stayed inside its own policy the whole time. The machine still died. The
# kernel's dump at 16:55:50 is the record: under 230 MB free on a 31 GB box,
# `Free swap = 68kB`, page cache squeezed to ~180 MB, then a GLOBAL
# out-of-memory kill that shot a 5.44 GB Chrome and froze the desktop.
#
# Three separate blindnesses produced that, and each has a check below.
#
#   * Nothing ever asked what the MACHINE had left. Every limit in the guard
#     above is an absolute number sized for an idle box. read_pressure() is the
#     first reading that is about the machine rather than about us — and 230 MB
#     free is unambiguous by any of its rules.
#   * The big process was not a session. In that same task table a detached
#     `dotnet` at 4.10 GB was the second-largest process on the whole machine,
#     while the three `claude` sessions held 0.30, 0.31 and 0.34 GB. It was
#     parented to PID 1: outside every tree the guard walks, inside the cgroup
#     the whole time. Reaping every session would have freed under a gigabyte.
#   * Sessions can still finish a machine collectively without any one of them
#     misbehaving — not what happened here, but the per-session ceiling cannot
#     see it either, and only the kernel could act on the sum.


def _pressure(
    avail: float | None,
    swap: float | None,
    psi: float | None,
    anon: float | None = None,
    high: float | None = None,
) -> memory.MemoryPressure:
    """Drive the REAL classifier at fixed readings and fixed thresholds.

    Thresholds are arguments to read_pressure() rather than config reads
    precisely so this can exist: the cases that matter are edges the live
    machine will not be sitting on when the harness happens to run.
    """
    saved = (
        memory.available_mb, memory.swap_used_pct,
        memory.psi_some_avg10, memory.cgroup_memory,
    )
    memory.available_mb = lambda: avail            # type: ignore[assignment]
    memory.swap_used_pct = lambda: swap            # type: ignore[assignment]
    memory.psi_some_avg10 = lambda: psi            # type: ignore[assignment]
    memory.cgroup_memory = lambda cgroup=None: memory.CgroupMemory(  # type: ignore[assignment]
        anon_mb=anon, high_mb=high,
    )
    try:
        return memory.read_pressure(
            critical_avail_mb=1024.0, tight_avail_mb=2560.0,
            critical_swap_pct=90.0, critical_psi_pct=40.0, tight_psi_pct=10.0,
        )
    finally:
        (memory.available_mb, memory.swap_used_pct,
         memory.psi_some_avg10, memory.cgroup_memory) = saved  # type: ignore[assignment]


def _check_pressure_classifier(failures: list[str]) -> None:
    """The verdict that gates admission and cross-session reaping."""
    cases = [
        # readings                        expected  what it is
        ((8000.0, 10.0, 0.0), memory.PRESSURE_OK,
         "a roomy machine"),
        ((2000.0, 10.0, 0.0), memory.PRESSURE_TIGHT,
         "2 GB free, below the tight watermark"),
        ((800.0, 10.0, 0.0), memory.PRESSURE_CRITICAL,
         "0.8 GB free — critical on its own, nothing else needs to agree"),
        ((8000.0, 100.0, 0.0), memory.PRESSURE_TIGHT,
         "full swap on a machine with 8 GB free"),
        ((2000.0, 100.0, 0.0), memory.PRESSURE_CRITICAL,
         "full swap AND low available — the pair that means the next "
         "allocation may not land"),
        ((8000.0, 10.0, 61.0), memory.PRESSURE_CRITICAL,
         "thrashing at 61% stall while available still reads 8 GB"),
        ((8000.0, 10.0, 20.0), memory.PRESSURE_TIGHT,
         "stalling but not thrashing"),
    ]
    for (avail, swap, psi), want, what in cases:
        got = _pressure(avail, swap, psi)
        if got.level != want:
            failures.append(
                f"{what}: read as {got.level!r}, expected {want!r} "
                f"({got.summary()})"
            )
        if want != memory.PRESSURE_OK and not got.reasons:
            failures.append(
                f"{what}: verdict {got.level!r} with no evidence — a hold that "
                "says 'waiting for memory' and nothing else is noise the user "
                "cannot act on"
            )

    # Full swap alone must NOT be critical. On zram — which is what this
    # machine swaps to — a 100% figure is ordinary on any busy day, and
    # treating it as a crisis would hold every session start permanently.
    swap_only = _pressure(8000.0, 100.0, 0.0)
    if swap_only.is_critical():
        failures.append(
            "full swap alone was read as critical; on zram that is the normal "
            "state of a busy machine and would hold every session forever"
        )

    # No readings at all (not Linux, or /proc unreadable) must be OK and must
    # say so. A None reading treated as 0 would read as "0 MB free" and hold
    # every session on a machine that is perfectly fine.
    blind = _pressure(None, None, None)
    if blind.level != memory.PRESSURE_OK:
        failures.append(
            f"a reading with no data came back {blind.level!r}; missing "
            "readings must not be mistaken for bad ones"
        )
    if "no readings" not in blind.summary():
        failures.append(
            f"a blind pressure read summarised as {blind.summary()!r} instead "
            "of saying it had nothing to go on"
        )
    if blind.human() != "memory looks fine" and blind.reasons:
        failures.append("a blind read invented evidence it does not have")

    # Ordering helper, used by every pressure gate.
    if not memory.pressure_at_least(memory.PRESSURE_CRITICAL, memory.PRESSURE_TIGHT):
        failures.append("critical did not satisfy an at-least-tight test")
    if memory.pressure_at_least(memory.PRESSURE_TIGHT, memory.PRESSURE_CRITICAL):
        failures.append("tight satisfied an at-least-critical test")

    # The live machine, at the configured thresholds: not asserting a verdict
    # (it depends on what the user has open), only that it produces one.
    live = memory.read_pressure()
    if live.level not in memory._PRESSURE_ORDER:
        failures.append(f"live pressure read produced an unknown level {live.level!r}")
    if sys.platform == "linux" and live.avail_mb is None:
        failures.append("live pressure read got no available-memory figure on Linux")
    swap_now = memory.swap_used_pct()
    if swap_now is not None and not (0.0 <= swap_now <= 100.0):
        failures.append(f"swap_used_pct() reported {swap_now}%")
    psi_now = memory.psi_some_avg10()
    if psi_now is not None and not (0.0 <= psi_now <= 100.0):
        failures.append(f"psi_some_avg10() reported {psi_now}%")


def _check_over_own_high(failures: list[str]) -> None:
    """"Are WE the ones filling it" — the gate that stops a wrong reap.

    Machine-wide pressure caused by something outside this cgroup is not ours
    to solve by killing our own work: the real offender would re-take the
    memory immediately and the session's run would be gone for nothing. So a
    fleet reap requires both a starving machine and our own cgroup being past
    its MemoryHigh.
    """
    cases = [
        ((11000.0, 10240.0), True, "past MemoryHigh"),
        ((10240.0, 10240.0), True, "exactly at MemoryHigh"),
        ((5000.0, 10240.0), False, "half of MemoryHigh"),
        ((11000.0, None), False, "no MemoryHigh to compare against"),
        ((None, 10240.0), False, "no anonymous-memory reading"),
    ]
    for (anon, high), want, what in cases:
        got = memory.MemoryPressure(cgroup_anon_mb=anon, cgroup_high_mb=high).over_own_high()
        if got is not want:
            failures.append(
                f"over_own_high() said {got} for {what}; expected {want}"
            )
    # Unknown must not read as "yes". A missing reading answering True would
    # let a fleet reap fire on a machine whose memory nothing here is using.
    if memory.MemoryPressure().over_own_high():
        failures.append(
            "a pressure reading with no cgroup figures claimed we were over "
            "our own limit — that is a reap on no evidence"
        )


# --- Memory nobody owns -------------------------------------------------------


_ORPHAN_DIR: tempfile.TemporaryDirectory | None = None


def _orphan_scripts() -> tuple[Path, Path]:
    """Two idle sleepers: one named like a build daemon, one not.

    The name is the whole point. `find_orphans` matches against the full
    command line, so a python script *called* VBCSCompiler.py is exactly as
    reclaimable as the real Roslyn server and needs no .NET installed to test.

    Each says when it is up, in a file with its pid in the name. One that is
    still starting is not idle, and before its exec it is not a python yet.
    """
    global _ORPHAN_DIR
    if _ORPHAN_DIR is None:
        _ORPHAN_DIR = tempfile.TemporaryDirectory(prefix="memguard-orphan-")
    base = Path(_ORPHAN_DIR.name)
    up = "import os, sys, time\nopen(f'{sys.argv[0]}.{os.getpid()}.up', 'w').close()\n"
    body = up + "time.sleep(120)\n"
    daemon = base / "VBCSCompiler.py"
    plain = base / "somebody-elses-job.py"
    for path in (daemon, plain):
        if not path.exists():
            path.write_text(body, encoding="utf-8")
    # Named like a daemon and burning CPU: a compiler server mid-compile.
    busy = base / "MSBuildTaskHost.py"
    if not busy.exists():
        busy.write_text(
            up +
            "end = time.time() + 120\n"
            "while time.time() < end:\n"
            "    pass\n",
            encoding="utf-8",
        )
    return daemon, plain


def _busy_orphan_script() -> Path:
    """The daemon-named spinner planted by _orphan_scripts()."""
    _orphan_scripts()
    assert _ORPHAN_DIR is not None
    return Path(_ORPHAN_DIR.name) / "MSBuildTaskHost.py"


def _plant_orphan(script: Path) -> int | None:
    """A process in our cgroup that is NOT a descendant of this one.

    `setsid` forks and its parent exits immediately, so the surviving process
    is reparented away and leaves every process tree the guard can walk — while
    staying in the cgroup it was charged to, because cgroup membership is
    inherited at fork and setsid does not change it. That is precisely the
    shape the leaked compiler server had.
    """
    for old in script.parent.glob(f"{script.name}.*.up"):
        old.unlink()  # of an earlier one, or of a plain child on this script
    # --fork is load-bearing: setsid only forks on its own when it is already
    # a process group leader, and without a fork it just exec()s in place and
    # the "orphan" stays a plain child of this process.
    proc = subprocess.Popen(
        ["setsid", "--fork", sys.executable, str(script)],
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
    )
    proc.wait(timeout=10)
    # setsid's own pid is gone and the survivor's is not reported back to us,
    # so it names itself, once it is up.
    deadline = time.monotonic() + 30.0
    while time.monotonic() < deadline:
        for up in script.parent.glob(f"{script.name}.*.up"):
            up.unlink()
            return int(up.name.split(".")[-2])
        time.sleep(0.05)
    return None


def _kill_pid(pid: int | None) -> None:
    if not pid:
        return
    try:
        os.kill(pid, 9)
    except OSError:
        pass


def _check_orphan_detection(failures: list[str]) -> None:
    """The gigabytes nobody could see, and the gates that stop a wrong kill."""
    if memory._own_cgroup_path() is None or not memory.cgroup_pids():
        print("  (skipping orphan checks — no readable cgroup v2 on this host)")
        return

    daemon_script, plain_script = _orphan_scripts()
    daemon_pid = _plant_orphan(daemon_script)
    plain_pid = _plant_orphan(plain_script)
    # A direct child, NOT reparented: the control case. It is unowned by
    # parentage in exactly no sense, and must never be a candidate.
    owned = subprocess.Popen(
        [sys.executable, str(daemon_script)],
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
    )
    try:
        if daemon_pid is None or plain_pid is None:
            failures.append(
                "could not plant a reparented test process, so the orphan "
                "scan was never exercised"
            )
            return

        # min_rss 1 MB / min_age 0: an idle interpreter is a few MB and seconds
        # old. The thresholds themselves are asserted separately below.
        found = memory.find_orphans(
            root_pid=os.getpid(), protected_pids=set(),
            min_rss_mb=1.0, min_age_secs=0.0, cpu_idle_pct=50.0,
        )
        by_pid = {o.pid: o for o in found}

        if daemon_pid not in by_pid:
            failures.append(
                "a reparented build daemon inside our own cgroup was not "
                "found — this is the exact shape of process the 2026-08-21 "
                "incident hid 4.10 GB in"
            )
        elif not by_pid[daemon_pid].reclaimable:
            failures.append(
                "an idle, reparented build daemon was found but judged "
                "unreclaimable, so nothing would ever free it"
            )

        if plain_pid not in by_pid:
            failures.append(
                "an unowned process that is not a known daemon was not even "
                "reported; the log line is half the value here"
            )
        elif by_pid[plain_pid].reclaimable:
            failures.append(
                "an unrecognised unowned process was marked reclaimable — the "
                "name allowlist is the only thing standing between this "
                "sweep and killing a user's detached job"
            )

        if owned.pid in by_pid:
            failures.append(
                "a live direct child of the caller was reported as unowned; "
                "every running session would look orphaned"
            )

        # Gate: an armed /watch pid. A session that launched a long job with
        # `setsid nohup ... &` — which is what the watch feature tells it to
        # do — is reparented and unowned by exactly the same test.
        watched = memory.find_orphans(
            root_pid=os.getpid(), protected_pids={daemon_pid},
            min_rss_mb=1.0, min_age_secs=0.0, cpu_idle_pct=50.0,
        )
        prot = {o.pid: o for o in watched}.get(daemon_pid)
        if prot is None or prot.reclaimable:
            failures.append(
                "a pid an armed watch is waiting on was still reclaimable; "
                "reaping it would silently destroy the job the thread is "
                "visibly sitting and waiting for"
            )

        # Gate: age. Mid-startup is indistinguishable from leaked.
        young = memory.find_orphans(
            root_pid=os.getpid(), protected_pids=set(),
            min_rss_mb=1.0, min_age_secs=3600.0, cpu_idle_pct=50.0,
        )
        fresh = {o.pid: o for o in young}.get(daemon_pid)
        if fresh is None or fresh.reclaimable:
            failures.append(
                "a daemon seconds old was reclaimable despite a one-hour "
                "minimum age; a compiler server is at its youngest exactly "
                "when a build is starting"
            )

        # Gate: busy. A compiler server mid-compile burns CPU; killing it
        # fails the build that is running right now.
        busy = memory.find_orphans(
            root_pid=os.getpid(), protected_pids=set(),
            min_rss_mb=1.0, min_age_secs=0.0, cpu_idle_pct=0.0,
        )
        working = {o.pid: o for o in busy}.get(daemon_pid)
        if working is None or working.reclaimable:
            failures.append(
                "a daemon was reclaimable at a zero-percent idle threshold, so "
                "the busy check is not actually gating anything"
            )

        # Gate: size. Below the floor it is not reported at all.
        big = memory.find_orphans(
            root_pid=os.getpid(), protected_pids=set(),
            min_rss_mb=100_000.0, min_age_secs=0.0, cpu_idle_pct=50.0,
        )
        if any(o.pid == daemon_pid for o in big):
            failures.append("a few-MB process was reported above a 100 GB floor")

        # reap_orphans re-filters on `reclaimable` itself. It is a function
        # that kills things: a caller that forgot to filter must reap nothing,
        # not everything.
        decoy = memory.OrphanProcess(pid=owned.pid, name="python", reclaimable=False)
        if memory.reap_orphans([decoy]):
            failures.append(
                "reap_orphans killed an entry flagged unreclaimable — the "
                "second filter that makes a caller's mistake harmless is gone"
            )
        if owned.poll() is not None:
            failures.append("reap_orphans killed a process it was told not to")

        # Same pid is not the same process. The scan samples CPU for a third of
        # a second per candidate, so a daemon can exit and its number be handed
        # to something else before the reap runs — and this code sends SIGKILL.
        reused = memory.OrphanProcess(
            pid=owned.pid, name="VBCSCompiler", reclaimable=True,
            create_time=1.0,   # nothing on this machine started in 1970
        )
        if memory.reap_orphans([reused]):
            failures.append(
                "reap_orphans killed a pid whose start time had moved since "
                "the scan; a recycled pid means it is signalling a process it "
                "never examined"
            )
        if owned.poll() is not None:
            failures.append(
                "an unrelated process holding a recycled pid was killed by the "
                "orphan sweep"
            )

        # A daemon that was idle when scanned and is compiling by the time the
        # reap runs. The scan samples 0.3s per candidate, serially, and the
        # caller logs and hops threads afterwards — long enough for a real
        # VBCSCompiler to go from 0% to 840% and back, which is what happened
        # on this machine while this feature was being verified. Killing it
        # here fails the build that is using it right now.
        busy_pid = _plant_orphan(_busy_orphan_script())
        if busy_pid is None:
            failures.append("could not plant a busy daemon to test the reap-time idle check")
        else:
            try:
                # Scanned at an unreachable busy threshold, so it comes back
                # flagged reclaimable with a real pid and a real start time —
                # exactly the entry a scan would produce if it had sampled the
                # 0.3s in which this process happened to be idle.
                stale = next(
                    (o for o in memory.find_orphans(
                        root_pid=os.getpid(), protected_pids=set(),
                        min_rss_mb=1.0, min_age_secs=0.0,
                        cpu_idle_pct=100_000.0,
                    ) if o.pid == busy_pid),
                    None,
                )
                if stale is None or not stale.reclaimable:
                    failures.append(
                        "could not produce a reclaimable entry for the busy "
                        "daemon, so the reap-time idle check was never exercised"
                    )
                    stale = memory.OrphanProcess(
                        pid=busy_pid, name="MSBuildTaskHost", reclaimable=True,
                    )
                if memory.reap_orphans([stale], cpu_idle_pct=5.0):
                    failures.append(
                        "a daemon that went busy between the scan and the reap "
                        "was still killed; the idle verdict it was killed on "
                        "was seconds stale and a build was using it"
                    )
                if not _pid_alive(busy_pid):
                    failures.append("a compiler server mid-compile was killed by the reap")
                # ...and the same entry IS reaped once it goes quiet, so the
                # new check is a gate and not a blanket refusal.
                if memory.reap_orphans([stale], cpu_idle_pct=100_000.0):
                    pass
                else:
                    failures.append(
                        "the reap-time idle check refused a daemon even at an "
                        "unreachable busy threshold, so it never reaps anything"
                    )
            finally:
                _kill_pid(busy_pid)

        target = by_pid.get(daemon_pid)
        if target is not None and target.reclaimable:
            reaped = memory.reap_orphans([target], grace_secs=3.0)
            if not reaped:
                failures.append("reap_orphans reported reaping nothing")
            deadline = time.monotonic() + 8.0
            while time.monotonic() < deadline and _pid_alive(daemon_pid):
                time.sleep(0.2)
            if _pid_alive(daemon_pid):
                failures.append(
                    f"the leaked daemon (pid {daemon_pid}) survived its reap"
                )
            if plain_pid and not _pid_alive(plain_pid):
                failures.append(
                    "reaping the daemon also took out the unrelated unowned "
                    "process next to it"
                )
    finally:
        _kill_pid(daemon_pid)
        _kill_pid(plain_pid)
        _hard_kill(owned)


def _pid_alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    # A zombie answers signal 0. Read its state to tell reaped from finished.
    try:
        stat = Path(f"/proc/{pid}/stat").read_text(encoding="utf-8")
        return stat.rsplit(")", 1)[1].split()[0] != "Z"
    except OSError:
        return False
    except IndexError:
        return True


# --- Five well-behaved sessions ----------------------------------------------


def _fleet_runner(
    samples: dict[str, float], pressure: memory.MemoryPressure,
) -> ClaudeRunner:
    """A runner holding one memory sample per live session, with a fixed verdict."""
    runner = ClaudeRunner()
    for iid, mb in samples.items():
        runner._tree_samples[iid] = memory.TreeMemory(
            total_mb=mb, biggest_mb=mb, proc_count=3, biggest_name="python",
            biggest_pid=1234,
        )
        runner._processes[iid] = object()  # type: ignore[assignment]
    runner._read_pressure = lambda: pressure   # type: ignore[assignment]

    async def no_reclaim(why: str) -> list[str]:
        return []

    runner._reclaim_idle_daemons = no_reclaim   # type: ignore[assignment]
    return runner


def _tree(mb: float) -> memory.TreeMemory:
    return memory.TreeMemory(
        total_mb=mb, biggest_mb=mb, proc_count=3, biggest_name="python",
        biggest_pid=1234,
    )


async def _check_fleet_arbitration(failures: list[str]) -> None:
    """Exactly one of five well-behaved sessions is chosen, and only when it helps."""
    crisis = memory.MemoryPressure(
        avail_mb=700.0, swap_pct=100.0, psi_pct=55.0,
        cgroup_anon_mb=11000.0, cgroup_high_mb=10240.0,
        level=memory.PRESSURE_CRITICAL,
        reasons=("only 0.7 GB of memory is free machine-wide",),
    )
    calm = memory.MemoryPressure(
        avail_mb=9000.0, cgroup_anon_mb=3000.0, cgroup_high_mb=10240.0,
        level=memory.PRESSURE_OK,
    )
    # Machine starving, but the memory is not ours — a browser did this.
    not_ours = memory.MemoryPressure(
        avail_mb=700.0, cgroup_anon_mb=3000.0, cgroup_high_mb=10240.0,
        level=memory.PRESSURE_CRITICAL, reasons=("only 0.7 GB free",),
    )
    fleet = {"a": 2600.0, "b": 3100.0, "c": 900.0}

    # The largest live session is the one that goes.
    r = _fleet_runner(fleet, crisis)
    if await r._fleet_arbitration("b", _tree(3100.0)) is None:
        failures.append(
            "a starving machine with our own cgroup over its limit did not "
            "pick the largest session; the kernel would choose instead, and "
            "the session it killed would never be told why"
        )
    # ...and only that one. Two watchdogs must not both volunteer.
    r = _fleet_runner(fleet, crisis)
    if await r._fleet_arbitration("a", _tree(2600.0)) is not None:
        failures.append(
            "a session that is not the largest volunteered itself; with five "
            "watchdogs running that unwinds the whole fleet over one spike"
        )

    # A calm machine reaps nobody, however big the session is.
    r = _fleet_runner(fleet, calm)
    if await r._fleet_arbitration("b", _tree(3100.0)) is not None:
        failures.append("a session was reaped for the machine while the machine was fine")

    # Starving, but not because of us.
    r = _fleet_runner(fleet, not_ours)
    if await r._fleet_arbitration("b", _tree(3100.0)) is not None:
        failures.append(
            "a session was killed for pressure created outside this cgroup — "
            "the real offender would re-take the memory immediately and the "
            "session's work would be gone for nothing"
        )

    # Too small to be worth taking.
    small = {"a": 300.0, "b": 400.0}
    r = _fleet_runner(small, crisis)
    if await r._fleet_arbitration("b", _tree(400.0)) is not None:
        failures.append(
            f"a {400}MB session was reaped for the machine; below "
            f"SESSION_MEM_FLEET_MIN_VICTIM_MB="
            f"{config.SESSION_MEM_FLEET_MIN_VICTIM_MB} that frees nothing "
            "worth having and destroys real work"
        )

    # Reclaim first: if giving up an idle daemon clears it, no session dies.
    r = _fleet_runner(fleet, crisis)
    state = {"reclaimed": False}

    async def reclaim_fixes_it(why: str) -> list[str]:
        state["reclaimed"] = True
        r._read_pressure = lambda: calm       # type: ignore[assignment]
        return ["VBCSCompiler (pid 1, 4.1GB)"]

    r._reclaim_idle_daemons = reclaim_fixes_it   # type: ignore[assignment]
    if await r._fleet_arbitration("b", _tree(3100.0)) is not None:
        failures.append(
            "a session was reaped even though reclaiming an idle build daemon "
            "had already cleared the pressure for free"
        )
    if not state["reclaimed"]:
        failures.append(
            "cross-session arbitration never tried reclaiming first; a build "
            "server sitting on gigabytes of nothing costs nothing to give up "
            "and a session's run does not"
        )

    # SESSION_MEM_KILL_MB=0 is documented as "warnings only". The fleet path
    # must honour that too, or the off switch only turns off half the guard.
    saved_kill = config.SESSION_MEM_KILL_MB
    config.SESSION_MEM_KILL_MB = 0
    try:
        r = _fleet_runner(fleet, crisis)
        if await r._fleet_arbitration("b", _tree(3100.0)) is not None:
            failures.append(
                "a session was reaped for the fleet while SESSION_MEM_KILL_MB=0 "
                "had switched killing off entirely"
            )
    finally:
        config.SESSION_MEM_KILL_MB = saved_kill

    # Cooldown: a crunch does not clear the instant a victim dies.
    r = _fleet_runner(fleet, crisis)
    r._fleet_last_reap = asyncio.get_event_loop().time()
    if await r._fleet_arbitration("b", _tree(3100.0)) is not None:
        failures.append(
            f"a second session was reaped inside the "
            f"{config.FLEET_REAP_COOLDOWN_SECS}s cooldown; the kernel needs "
            "time to reclaim and the fleet would unwind in a minute"
        )

    # A finished session's lingering sample must not win the largest contest
    # and thereby spare a live one that is genuinely the problem.
    r = _fleet_runner({"b": 3100.0}, crisis)
    r._tree_samples["dead"] = _tree(9000.0)   # no entry in _processes
    if await r._fleet_arbitration("b", _tree(3100.0)) is None:
        failures.append(
            "a dead session's stale sample won the largest contest and spared "
            "the live session that was actually filling the machine"
        )

    # Switched off means off.
    saved = config.SESSION_MEM_FLEET_ARBITRATION
    config.SESSION_MEM_FLEET_ARBITRATION = False
    try:
        r = _fleet_runner(fleet, crisis)
        if await r._fleet_arbitration("b", _tree(3100.0)) is not None:
            failures.append(
                "cross-session arbitration fired with "
                "SESSION_MEM_FLEET_ARBITRATION off"
            )
    finally:
        config.SESSION_MEM_FLEET_ARBITRATION = saved


@contextlib.contextmanager
def _pinned_headroom(mb: float | None):
    """Pin what the session slice's headroom reads for the duration.

    The admission gate reads it live, so without this every case below would
    depend on what the machine running the suite happens to be doing, and a
    loaded laptop would turn "a healthy machine starts immediately" into a
    failure that says nothing about the code.
    """
    saved = cgroups.slice_headroom_mb
    cgroups.slice_headroom_mb = lambda: mb   # type: ignore[assignment]
    try:
        yield
    finally:
        cgroups.slice_headroom_mb = saved   # type: ignore[assignment]


async def _check_admission_gate(failures: list[str]) -> None:
    """A starving machine's answer to 'start another session' is not 'yes'."""
    instance = Instance(
        id="t-admit", name=None, instance_type=InstanceType.TASK,
        prompt="build it", repo_name="bot", repo_path="/tmp",
        status=InstanceStatus.RUNNING, mode="build",
    )
    crisis = memory.MemoryPressure(
        avail_mb=600.0, swap_pct=100.0, psi_pct=70.0,
        level=memory.PRESSURE_CRITICAL,
        reasons=("only 0.6 GB of memory is free machine-wide",),
    )
    calm = memory.MemoryPressure(avail_mb=9000.0, level=memory.PRESSURE_OK)
    tight = memory.MemoryPressure(
        avail_mb=2000.0, level=memory.PRESSURE_TIGHT, reasons=("2.0 GB free",),
    )

    async def drive(
        readings: list[memory.MemoryPressure], wait_secs: int, poll: int,
        own_wait: int | None = None, notify: int | None = None,
        headroom: float | None = 9000.0,
    ):
        posts: list[tuple[str, str]] = []
        runner = ClaudeRunner()
        seq = list(readings)
        runner._read_pressure = lambda: seq.pop(0) if len(seq) > 1 else seq[0]  # type: ignore[assignment]

        async def no_reclaim(why: str) -> list[str]:
            return []

        runner._reclaim_idle_daemons = no_reclaim   # type: ignore[assignment]

        async def on_progress(headline, detail="", **kw):
            posts.append((headline, detail))

        saved = (
            config.MEM_ADMISSION_MAX_WAIT_SECS,
            config.MEM_ADMISSION_POLL_SECS,
            config.MEM_ADMISSION_OWN_MAX_WAIT_SECS,
            config.MEM_ADMISSION_NOTIFY_SECS,
        )
        config.MEM_ADMISSION_MAX_WAIT_SECS = wait_secs
        config.MEM_ADMISSION_POLL_SECS = poll
        config.MEM_ADMISSION_OWN_MAX_WAIT_SECS = (
            wait_secs if own_wait is None else own_wait
        )
        if notify is not None:
            config.MEM_ADMISSION_NOTIFY_SECS = notify
        started = time.monotonic()
        try:
            with _pinned_headroom(headroom):
                await runner._await_memory_headroom(instance, on_progress)
        finally:
            (config.MEM_ADMISSION_MAX_WAIT_SECS,
             config.MEM_ADMISSION_POLL_SECS,
             config.MEM_ADMISSION_OWN_MAX_WAIT_SECS,
             config.MEM_ADMISSION_NOTIFY_SECS) = saved
        return posts, time.monotonic() - started

    # A machine with room starts the session immediately and says nothing.
    posts, elapsed = await drive([calm], 60, 1)
    if posts:
        failures.append(f"a healthy machine posted a memory hold: {posts!r}")
    if elapsed > 2.0:
        failures.append(f"a healthy machine still took {elapsed:.1f}s to admit a session")

    # TIGHT is not a hold. On this machine tight is most of the time, and a
    # message the user learns to ignore is worse than no message.
    posts, elapsed = await drive([tight], 60, 1)
    if posts:
        failures.append(
            "a merely tight machine held a session start; holding on tight "
            "means holding most of the time here"
        )

    # CRITICAL holds, tells the thread why, and releases when it clears.
    posts, elapsed = await drive([crisis, crisis, calm], 60, 1)
    if not posts:
        failures.append(
            "a session was started onto a machine with 0.6 GB free without a "
            "word; adding another process is the bot's whole response"
        )
    else:
        first = " ".join(posts[0])
        if "0.6" not in first:
            failures.append(
                f"the hold message does not say how bad it is: {first!r} — "
                "'waiting for memory' is noise, '0.6 GB free' is a fact"
            )
        if len(posts) < 2:
            failures.append("the thread was told about the hold but never that it ended")
    if elapsed > 20.0:
        failures.append(f"a hold that should clear on the first poll took {elapsed:.1f}s")

    # The wait is bounded: pressure the bot did not create must not block work
    # forever. It proceeds, and says plainly that it gave up waiting.
    posts, elapsed = await drive([crisis], 2, 1)
    if elapsed > 12.0:
        failures.append(
            f"a bounded 2s hold ran {elapsed:.1f}s; a browser eating the "
            "machine would block every session indefinitely"
        )
    if len(posts) < 2:
        failures.append(
            "a hold that timed out never told the thread it was starting "
            "anyway, so the last thing the user read was 'held'"
        )

    # The hold is one more window with no process to signal. A Kill landing
    # here must end the wait, not be swallowed while the session sits for
    # minutes and then spawns into a thread that already said it stopped.
    runner = ClaudeRunner()
    runner._read_pressure = lambda: crisis   # type: ignore[assignment]

    async def no_reclaim(why: str) -> list[str]:
        return []

    runner._reclaim_idle_daemons = no_reclaim   # type: ignore[assignment]
    runner._intentional_kills.add(instance.id)
    saved_wait = (config.MEM_ADMISSION_MAX_WAIT_SECS, config.MEM_ADMISSION_POLL_SECS)
    config.MEM_ADMISSION_MAX_WAIT_SECS = 60
    config.MEM_ADMISSION_POLL_SECS = 1
    try:
        started = time.monotonic()
        with _pinned_headroom(9000.0):
            await asyncio.wait_for(
                runner._await_memory_headroom(instance, None), timeout=10,
            )
        held = time.monotonic() - started
    except asyncio.TimeoutError:
        held = 999.0
    finally:
        (config.MEM_ADMISSION_MAX_WAIT_SECS,
         config.MEM_ADMISSION_POLL_SECS) = saved_wait
        runner._intentional_kills.discard(instance.id)
    if held > 2.0:
        failures.append(
            f"a Kill during the memory hold was ignored for {held:.0f}s; the "
            "thread says the session stopped and it spawns anyway minutes later"
        )

    # The bounded-wait wording must survive a sub-minute setting; integer
    # minutes render a 30s hold as "up to 0 min".
    posts, _ = await drive([crisis], 2, 1)
    joined = " ".join(" ".join(p) for p in posts)
    if "0 min" in joined:
        failures.append(
            f"a short admission wait was described as '0 min': {joined!r}"
        )

    # --- Whose shortage is it? -----------------------------------------
    #
    # Pressure the bot created clears when a running session finishes, so
    # waiting for it is waiting for something that reliably happens. Pressure
    # it did not create may never clear. Proceeding anyway under our own
    # pressure is what manufactured the 2026-09-22 oomd kill, so the two get
    # very different deadlines.
    # Our sessions carry 45 of the slice's 50% stall, so this one is ours.
    ours = memory.MemoryPressure(
        avail_mb=9000.0, slice_psi_pct=50.0, own_psi_pct=45.0,
        oomd_limit_pct=70.0,
        oomd_level=memory.PRESSURE_TIGHT, level=memory.PRESSURE_TIGHT,
        reasons=("the session slice is at 50% of the stall limit oomd kills on",),
    )
    with _pinned_headroom(9000.0):
        block = ClaudeRunner()._admission_blocked(ours)
    if block is None or not block.ours:
        failures.append(
            "a slice stall our own sessions are carrying was not classified "
            f"as the bot's own doing: {block!r}"
        )
    with _pinned_headroom(9000.0):
        block = ClaudeRunner()._admission_blocked(crisis)
    if block is None or block.ours:
        failures.append(
            "a machine-wide shortage with our cgroup well under its watermark "
            f"was blamed on the bot: {block!r}"
        )

    # The trap this classification has to avoid. The oomd verdict is the stall
    # in the *parent* slice, which holds the browser and the desktop too, so
    # reading `ours` off it hands a foreign shortage our own long deadline and
    # blocks work for half an hour on something that will never clear. Same
    # numbers as `ours` above, except our own cgroup is barely stalling.
    foreign = memory.MemoryPressure(
        avail_mb=9000.0, slice_psi_pct=50.0, own_psi_pct=2.0,
        oomd_limit_pct=70.0,
        oomd_level=memory.PRESSURE_TIGHT, level=memory.PRESSURE_TIGHT,
        reasons=("the slice is stalling at 50% of a 70% oomd kill limit",),
    )
    with _pinned_headroom(9000.0):
        block = ClaudeRunner()._admission_blocked(foreign)
    if block is None:
        failures.append("oomd-tight pressure did not hold a session start")
    elif block.ours:
        failures.append(
            "a slice stall our own sessions are not causing was blamed on the "
            f"bot; a browser's shortage now blocks work for half an hour: {block!r}"
        )

    # Out of session budget is ours by definition, whatever the stall says.
    with _pinned_headroom(100.0):
        block = ClaudeRunner()._admission_blocked(foreign)
    if block is None or not block.ours:
        failures.append(
            "the session slice being out of budget was not the bot's own "
            f"doing: {block!r}"
        )
    # And it holds even when no pressure rule fired at all.
    with _pinned_headroom(100.0):
        block = ClaudeRunner()._admission_blocked(calm)
    if block is None or not block.ours:
        failures.append(
            f"a session started with the slice budget nearly spent: {block!r}"
        )
    # A slice that cannot be measured must not refuse work.
    with _pinned_headroom(None):
        block = ClaudeRunner()._admission_blocked(calm)
    if block is not None:
        failures.append(
            f"an unreadable slice budget blocked a healthy machine: {block!r}"
        )

    # Our own pressure outlasts the short bound and still releases.
    posts, elapsed = await drive([ours, ours, ours, calm], 1, 1, own_wait=30)
    joined = " ".join(" ".join(p) for p in posts)
    if "never freed up" in joined:
        failures.append(
            "a hold on the bot's own memory pressure gave up after the "
            "foreign-pressure bound and started anyway; starting one more "
            "session into our own slice pressure is what gets it oomd-killed"
        )
    if "freed up" not in joined:
        failures.append(
            f"an own-pressure hold never reported that it released: {posts!r}"
        )
    if elapsed > 20.0:
        failures.append(f"an own-pressure hold that should clear took {elapsed:.1f}s")

    # Foreign pressure keeps the short bound, even with a long own-budget set.
    posts, elapsed = await drive([crisis], 2, 1, own_wait=60)
    if elapsed > 12.0:
        failures.append(
            f"a foreign-pressure hold ran {elapsed:.1f}s against a 2s bound; "
            "a browser eating the machine must not block work for the "
            "own-pressure budget"
        )

    # A Kill during the long own-pressure hold still ends it immediately.
    runner = ClaudeRunner()
    runner._read_pressure = lambda: ours   # type: ignore[assignment]
    runner._reclaim_idle_daemons = no_reclaim   # type: ignore[assignment]
    runner._intentional_kills.add(instance.id)
    saved_wait = (
        config.MEM_ADMISSION_MAX_WAIT_SECS,
        config.MEM_ADMISSION_POLL_SECS,
        config.MEM_ADMISSION_OWN_MAX_WAIT_SECS,
    )
    config.MEM_ADMISSION_MAX_WAIT_SECS = 60
    config.MEM_ADMISSION_POLL_SECS = 1
    config.MEM_ADMISSION_OWN_MAX_WAIT_SECS = 600
    try:
        started = time.monotonic()
        with _pinned_headroom(9000.0):
            await asyncio.wait_for(
                runner._await_memory_headroom(instance, None), timeout=10,
            )
        held = time.monotonic() - started
    except asyncio.TimeoutError:
        held = 999.0
    finally:
        (config.MEM_ADMISSION_MAX_WAIT_SECS,
         config.MEM_ADMISSION_POLL_SECS,
         config.MEM_ADMISSION_OWN_MAX_WAIT_SECS) = saved_wait
        runner._intentional_kills.discard(instance.id)
    if held > 2.0:
        failures.append(
            f"a Kill during a long own-pressure hold was ignored for "
            f"{held:.0f}s; the longer wait must not cost the Kill button"
        )

    # A long hold keeps talking. One message and then half an hour of silence
    # is indistinguishable from a thread that died.
    posts, _ = await drive([ours] * 6 + [calm], 1, 1, own_wait=30, notify=1)
    if len(posts) < 3:
        failures.append(
            f"a multi-poll hold posted {len(posts)} messages; a thirty-minute "
            "wait that says nothing after the first line reads as a dead thread"
        )
    joined = " ".join(" ".join(p) for p in posts)
    if "Still waiting" not in joined:
        failures.append(
            f"the hold refresh does not say it is still waiting: {posts!r}"
        )

    # Switched off means off.
    saved_on = config.MEM_ADMISSION_ENABLED
    config.MEM_ADMISSION_ENABLED = False
    try:
        posts, _ = await drive([crisis], 60, 1)
        if posts:
            failures.append("admission control held a session with MEM_ADMISSION_ENABLED off")
    finally:
        config.MEM_ADMISSION_ENABLED = saved_on


def _check_fleet_kill_wording(failures: list[str]) -> None:
    """A session reaped for the machine must not be told it misbehaved."""
    pressure = memory.MemoryPressure(
        avail_mb=700.0, swap_pct=100.0, psi_pct=55.0,
        cgroup_anon_mb=11000.0, cgroup_high_mb=10240.0,
        level=memory.PRESSURE_CRITICAL,
        reasons=("only 0.7 GB of memory is free machine-wide", "swap is 100% full"),
    )
    detail = runner_mod._fleet_kill_detail(_tree(3100.0), pressure)
    low = detail.lower()
    if "machine ran out" not in low:
        failures.append(
            "the fleet-kill notice does not lead with the machine running out; "
            "leading with this session's number invites the reader to conclude "
            "it misbehaved when it did not"
        )
    if "not over its own" not in low:
        failures.append(
            "the fleet-kill notice never says the session was inside its own "
            "ceiling, which is the one fact that distinguishes it from a "
            "runaway"
        )
    if "0.7 GB" not in detail and "0.7" not in detail:
        failures.append("the fleet-kill notice omits how short the machine actually was")
    if "on disk" not in low:
        failures.append("the fleet-kill notice does not say the work survived")

    note = config.MEMORY_FLEET_KILL_NUDGE_TEMPLATE.format(
        peak_gb="3.1", limit_gb="8.0", avail_gb="0.7", pressure=pressure.human(),
    )
    if "{" in note or "}" in note:
        failures.append(f"fleet nudge left an unfilled placeholder: {note!r}")
    low = note.lower()
    for needed, why in (
        ("3.1", "what this session was actually holding"),
        ("8.0", "the ceiling it was NOT over"),
        ("not over your own", "that this was not the usual over-limit kill"),
        ("not lost", "that its edits are still on disk"),
        ("nohup", "that a detached background job counts against the same ceiling"),
    ):
        if needed not in low and needed not in note:
            failures.append(f"the fleet nudge omits {why}")
    # The two nudges must not be interchangeable: "your job is too big" and
    # "your job was the biggest of several" call for different next steps.
    if note == config.MEMORY_KILL_NUDGE_TEMPLATE:
        failures.append("the fleet nudge is the same text as the over-limit nudge")


def _check_budget_told_up_front(failures: list[str]) -> None:
    """The ceiling is stated before it is enforced, not only after a kill."""
    kill_gb = f"{config.SESSION_MEM_KILL_MB / 1024:.0f}"
    budget = config.MEMORY_BUDGET_CONTEXT_TEMPLATE.format(
        kill_gb=kill_gb, warn_line=" You get one warning at 4 GB.",
    )
    if "{" in budget or "}" in budget:
        failures.append(f"budget block left an unfilled placeholder: {budget!r}")
    if kill_gb not in budget:
        failures.append(
            f"the budget block does not state the actual ceiling ({kill_gb} GB); "
            "a number written into the prose would go stale the moment it is retuned"
        )
    # SESSION_MEM_WARN_MB=0 is a legal setting; promising a warning "at 0 GB"
    # is worse than saying nothing about warnings.
    silent = config.MEMORY_BUDGET_CONTEXT_TEMPLATE.format(kill_gb=kill_gb, warn_line="")
    if "0 GB" in silent:
        failures.append("the budget block promises a warning at 0 GB when warnings are off")

    instance = Instance(
        id="t-budget", name=None, instance_type=InstanceType.TASK,
        prompt="do the thing", repo_name="bot",
        repo_path=str(Path(__file__).resolve().parent.parent),
        status=InstanceStatus.RUNNING, mode="build",
    )
    try:
        prompt = ClaudeRunner()._build_system_prompt(instance)
    except Exception as exc:
        failures.append(f"could not build a system prompt to check the budget block: {exc}")
        return
    if config.SESSION_MEM_KILL_MB > 0 and "Memory Budget" not in prompt:
        failures.append(
            "the session's system prompt never mentions the memory budget, so "
            "the first thing an agent hears about the ceiling is still that "
            "its run was destroyed for exceeding it"
        )
    if f"{kill_gb} GB" not in prompt:
        failures.append(
            f"the system prompt does not carry the live ceiling ({kill_gb} GB)"
        )
    saved_warn = config.SESSION_MEM_WARN_MB
    config.SESSION_MEM_WARN_MB = 0
    try:
        silent_prompt = ClaudeRunner()._build_system_prompt(instance)
    finally:
        config.SESSION_MEM_WARN_MB = saved_warn
    if "warning in this thread at 0 GB" in silent_prompt:
        failures.append(
            "with warnings switched off the prompt still promises one at 0 GB"
        )
    if "Memory Budget" not in silent_prompt:
        failures.append(
            "switching warnings off also removed the ceiling from the prompt"
        )


async def _check_sensor_cleanup(failures: list[str]) -> None:
    """The leak is closed where it is made, not swept up afterwards.

    `dotnet build` deliberately leaves a Roslyn compiler server and MSBuild
    worker nodes running when it finishes, detached, so the next build is
    faster. Reparented to PID 1, they sit outside every process tree the guard
    walks while staying charged to the bot's cgroup — which is how one of them
    came to hold gigabytes owned by nobody. The sweep above can reclaim it, but
    the sweep only runs once memory is already short; the step that started it
    knows exactly when it is done with it and can hand it back for free.
    """
    from bot.engine import sensors

    dotnet = next(
        (s for s in sensors._default_sensors(["dotnet"])
         if "dotnet" in str(s.get("command", ""))),
        None,
    )
    if dotnet is None:
        failures.append("the .NET stack no longer has a default sensor to clean up after")
    elif "build-server shutdown" not in str(dotnet.get("cleanup", "")):
        failures.append(
            "the .NET sensor does not shut its build server down afterwards; "
            "a detached dotnet was the second-largest process on the machine "
            "when it OOMed on 2026-08-21"
        )

    tmp = tempfile.mkdtemp(prefix="memguard-sensor-")
    try:
        marker = os.path.join(tmp, "cleaned")
        # A sensor that FAILS still has to release what it started — a failed
        # build leaves exactly the same compiler server behind as a passing one.
        result = await sensors._run_one(
            {"name": "fails", "command": "false",
             "cleanup": f"touch {marker}", "timeout_s": 30},
            tmp, 60.0,
        )
        if not os.path.exists(marker):
            failures.append(
                "a sensor that failed never ran its cleanup, so a failed "
                "build leaks the compiler server a passing one hands back"
            )
        if result.status != "fail":
            failures.append(
                f"a sensor whose command exited non-zero was reported "
                f"{result.status!r}"
            )

        # A skipped sensor never invoked the tool, so there is nothing to
        # release — and on a machine without dotnet the cleanup command does
        # not exist either.
        skip_marker = os.path.join(tmp, "should-not-exist")
        skipped = await sensors._run_one(
            {"name": "absent", "command": "definitely-not-a-real-tool-xyz",
             "auto": True, "cleanup": f"touch {skip_marker}", "timeout_s": 30},
            tmp, 60.0,
        )
        if skipped.status == "skipped" and os.path.exists(skip_marker):
            failures.append(
                "cleanup ran for a sensor that was never invoked"
            )

        # A cleanup that itself fails must change nothing. It leaves things as
        # they already were, which is the status quo and not a regression worth
        # failing a build over.
        ok = await sensors._run_one(
            {"name": "passes", "command": "true",
             "cleanup": "definitely-not-a-real-tool-xyz", "timeout_s": 30},
            tmp, 60.0,
        )
        if ok.status not in ("pass", "skipped"):
            failures.append(
                f"a passing sensor was reported {ok.status!r} because its "
                "cleanup command did not exist"
            )
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def _check_thresholds_fit_the_machine(failures: list[str]) -> None:
    """A ceiling above the machine's spare capacity can only fire too late."""
    total = None
    try:
        import psutil
        total = psutil.virtual_memory().total / (1024 * 1024)
    except Exception:
        pass
    if total is None:
        return
    if config.SESSION_MEM_KILL_MB > total / 2:
        failures.append(
            f"the per-session ceiling ({config.SESSION_MEM_KILL_MB}MB) is more "
            f"than half of this machine's {total / 1024:.0f}GB — a single "
            "session may not exceed it until the machine is already lost"
        )
    if config.MEM_PRESSURE_TIGHT_AVAIL_MB <= config.MEM_PRESSURE_CRITICAL_AVAIL_MB:
        failures.append(
            "the tight watermark is not above the critical one, so nothing can "
            "ever read as merely tight"
        )
    if config.SESSION_MEM_FLEET_MIN_VICTIM_MB >= config.SESSION_MEM_KILL_MB:
        failures.append(
            "the smallest session worth reaping for the machine is at or above "
            "the per-session ceiling, so cross-session arbitration can only "
            "fire on sessions the per-session guard already killed"
        )


# --- The criterion that actually kills us (2026-09-21) -----------------------
#
# Every check above this line measures the machine: available memory, swap,
# machine-wide PSI. On 2026-09-21 at 14:42:20 systemd-oomd SIGKILLed the whole
# unit while available memory had never dropped below about 9 GB and every one
# of those rules scored OK. oomd does not read any of them. It reads the *
# slice's* memory.pressure and kills when it passes ManagedOOMMemoryPressureLimit
# -- 94.76% against a limit of 80% that day. The guard structurally could not
# see the number that killed it.
#
# What follows pins the readers for that number, the parse of the limit, and
# the escalation points derived from it.


def _write_pressure_file(dirpath: Path, avg10: float) -> None:
    (dirpath / "memory.pressure").write_text(
        f"some avg10={avg10:.2f} avg60=0.00 avg300=0.00 total=1\n"
        f"full avg10=0.00 avg60=0.00 avg300=0.00 total=0\n",
        encoding="utf-8",
    )


def _check_cgroup_psi_readers(failures: list[str]) -> None:
    """Reading the stall figure of a specific cgroup, and failing to."""
    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        good = root / "good"
        good.mkdir()
        _write_pressure_file(good, 94.76)
        if memory._cgroup_psi_some_avg10(good) != 94.76:
            failures.append(
                "the cgroup PSI reader did not parse a real memory.pressure "
                f"file: got {memory._cgroup_psi_some_avg10(good)!r} for 94.76"
            )

        # Every way of failing has to answer None. A 0.0 here reads as "this
        # slice is perfectly calm" and would stand the whole oomd rule down on
        # exactly the machines where it cannot measure -- the same rule
        # _is_ancestor follows in the release-ancestry code.
        empty = root / "empty"
        empty.mkdir()
        cases = [
            (None, "a None cgroup path"),
            (empty, "a cgroup with no memory.pressure file"),
        ]
        garbage = root / "garbage"
        garbage.mkdir()
        (garbage / "memory.pressure").write_text("nonsense\n", encoding="utf-8")
        cases.append((garbage, "a memory.pressure file with no 'some' line"))
        unparseable = root / "unparseable"
        unparseable.mkdir()
        (unparseable / "memory.pressure").write_text(
            "some avg10=NaNish avg60=0.00\n", encoding="utf-8",
        )
        cases.append((unparseable, "a memory.pressure file with a bad number"))
        for path, what in cases:
            got = memory._cgroup_psi_some_avg10(path)
            if got is not None:
                failures.append(
                    f"{what} read as {got!r} instead of None; a guard that "
                    "cannot measure must not vote"
                )

    # Seam independence. docs/design/cpu-io-weights.md requires each PSI
    # signal to keep its own reader, because the harness stubs one of them and
    # a shared entry point lets that stub silently decide the others' answers
    # too. Assert it structurally rather than trusting the current wiring.
    saved = memory.psi_some_avg10
    memory.psi_some_avg10 = lambda: 7.0    # type: ignore[assignment]
    try:
        for name in ("own_cgroup_psi_avg10", "slice_cgroup_psi_avg10",
                     "cpu_psi_avg10", "io_psi_avg10"):
            if getattr(memory, name)() == 7.0:
                failures.append(
                    f"{name}() returned the stubbed machine-wide memory PSI; "
                    "the readers share a seam, so a test can describe the "
                    "machine two contradictory ways at once"
                )
    finally:
        memory.psi_some_avg10 = saved      # type: ignore[assignment]

    # The live machine: not asserting a value, only that the readers produce a
    # percentage or an honest None, and that the parent slice resolves.
    for name in ("own_cgroup_psi_avg10", "slice_cgroup_psi_avg10"):
        val = getattr(memory, name)()
        if val is not None and not (0.0 <= val <= 100.0):
            failures.append(f"{name}() reported {val}%")
    if sys.platform == "linux" and memory._own_cgroup_path() is not None:
        if memory.parent_slice_path() is None:
            failures.append(
                "this process has a cgroup but no parent slice was resolved, "
                "so the oomd rule can never measure the cgroup oomd judges"
            )
        if memory._slice_unit_name() is None:
            failures.append(
                "the parent slice did not resolve to a .slice unit name, so "
                "oomd's configuration can never be looked up"
            )


def _fake_systemctl(payload: str, rc: int = 0):
    """Stand in for `systemctl --user show`, returning fixed property lines."""
    class _Res:
        returncode = rc
        stdout = payload
        stderr = ""

    def _run(cmd, **kwargs):
        return _Res()

    return _run


def _check_oomd_policy_parse(failures: list[str]) -> None:
    """systemd reports the limit as a fraction of UINT32_MAX, not as a percent."""
    import subprocess as _sp

    saved = _sp.run
    try:
        # The two real values on this machine: app.slice as Fedora ships it,
        # and the sessions slice this work installs one rung tighter.
        for raw, want, what in (
            (3435973836, 80.0, "app.slice as Fedora arms it"),
            (3006477107, 70.0, "the sessions slice at 70%"),
        ):
            _sp.run = _fake_systemctl(
                f"ManagedOOMMemoryPressure=kill\n"
                f"ManagedOOMMemoryPressureLimit={raw}\n"
            )
            pol = memory.read_oomd_policy("app.slice")
            if pol.limit_pct is None or abs(pol.limit_pct - want) > 0.01:
                failures.append(
                    f"{what}: {raw} parsed as {pol.limit_pct!r}, expected "
                    f"{want} -- the limit is a fraction of 2^32 and hardcoding "
                    "a percentage would put the bot's back-off point somewhere "
                    "oomd is not"
                )
            if not pol.armed or not pol.active():
                failures.append(f"{what}: parsed as not armed ({pol.summary()})")

        # Not armed: no limit to measure against, so the whole rule stands down
        # rather than guessing oomd's built-in default.
        _sp.run = _fake_systemctl(
            "ManagedOOMMemoryPressure=auto\nManagedOOMMemoryPressureLimit=0\n"
        )
        pol = memory.read_oomd_policy("app.slice")
        if pol.active():
            failures.append(
                "an unarmed slice read as an active oomd policy, so the bot "
                "would back off against a limit nothing enforces"
            )

        # Armed but with no limit set is equally inert.
        _sp.run = _fake_systemctl(
            "ManagedOOMMemoryPressure=kill\nManagedOOMMemoryPressureLimit=0\n"
        )
        if memory.read_oomd_policy("app.slice").active():
            failures.append("an armed slice with no limit read as active")

        # A failing systemctl must be an error, never a silent zero.
        _sp.run = _fake_systemctl("", rc=1)
        pol = memory.read_oomd_policy("app.slice")
        if pol.active() or not pol.error:
            failures.append(
                "a failed systemctl call did not record an error; an "
                "unreadable policy has to stand the rule down, not arm it at 0"
            )

        # Never raises, whatever systemctl does.
        def _boom(cmd, **kwargs):
            raise OSError("no such thing")
        _sp.run = _boom
        pol = memory.read_oomd_policy("app.slice")
        if pol.active() or not pol.error:
            failures.append("read_oomd_policy() swallowed an exception badly")
    finally:
        _sp.run = saved

    # The cache exists so admission does not shell out per session start.
    memory._oomd_cache = None
    first = memory.oomd_policy()
    import subprocess as _sp2
    saved2 = _sp2.run

    def _explode(cmd, **kwargs):
        raise AssertionError("oomd policy was re-read instead of cached")

    _sp2.run = _explode
    try:
        second = memory.oomd_policy()
    except AssertionError as exc:
        failures.append(str(exc))
        second = first
    finally:
        _sp2.run = saved2
    if second.slice_unit != first.slice_unit:
        failures.append("the cached oomd policy did not match the first read")

    # On this machine, with oomd running, the real read has to come back armed.
    # Skipped where it cannot apply rather than asserted blindly.
    if sys.platform == "linux" and shutil.which("systemctl") is not None:
        live = memory.read_oomd_policy()
        if live.error and live.slice_unit:
            failures.append(
                f"reading the real oomd policy for {live.slice_unit} failed: "
                f"{live.error}"
            )


def _oomd_pressure(
    slice_psi: float | None,
    own_psi: float | None,
    limit: float | None,
    avail: float | None = 8000.0,
    swap: float | None = 10.0,
    psi: float | None = 0.0,
    own_limit: float | None = None,
) -> memory.MemoryPressure:
    """Drive the real classifier with only the oomd rule able to fire."""
    saved = (
        memory.available_mb, memory.swap_used_pct, memory.psi_some_avg10,
        memory.cgroup_memory, memory.slice_cgroup_psi_avg10,
        memory.own_cgroup_psi_avg10,
    )
    memory.available_mb = lambda: avail                      # type: ignore[assignment]
    memory.swap_used_pct = lambda: swap                      # type: ignore[assignment]
    memory.psi_some_avg10 = lambda: psi                      # type: ignore[assignment]
    memory.cgroup_memory = lambda cgroup=None: memory.CgroupMemory()   # type: ignore[assignment]
    memory.slice_cgroup_psi_avg10 = lambda: slice_psi        # type: ignore[assignment]
    memory.own_cgroup_psi_avg10 = lambda cgroup=None: own_psi          # type: ignore[assignment]
    try:
        return memory.read_pressure(
            critical_avail_mb=1024.0, tight_avail_mb=2560.0,
            critical_swap_pct=90.0, critical_psi_pct=40.0, tight_psi_pct=10.0,
            oomd_limit_pct=limit,
            oomd_tight_fraction=0.6, oomd_critical_fraction=0.8,
            own_cgroup=Path("/nonexistent/claudesessions.slice") if own_limit else None,
            own_oomd_limit_pct=own_limit,
        )
    finally:
        (memory.available_mb, memory.swap_used_pct, memory.psi_some_avg10,
         memory.cgroup_memory, memory.slice_cgroup_psi_avg10,
         memory.own_cgroup_psi_avg10) = saved                # type: ignore[assignment]


def _check_own_slice_oomd(failures: list[str]) -> None:
    """The sessions slice's own oomd limit is read on its own.

    Since 2026-12-09 the sessions run in a top-level slice, so app.slice's
    stall no longer contains theirs. A fleet thrashing toward its own 70%
    kill line while app.slice reads calm must still hold new sessions.
    """
    calm_parent = _oomd_pressure(2.0, 50.0, 80.0, own_limit=70.0)
    if not calm_parent.oomd_at_least(memory.PRESSURE_TIGHT):
        failures.append(
            "the sessions slice at 50% stall against its own 70% oomd limit "
            f"did not hold admission: {calm_parent.summary()}"
        )
    crit = _oomd_pressure(2.0, 60.0, 80.0, own_limit=70.0)
    if crit.oomd_level != memory.PRESSURE_CRITICAL:
        failures.append(
            "the sessions slice at 60% of a 70% oomd limit (past the 0.8 "
            f"fraction) was not critical: {crit.summary()}"
        )
    quiet = _oomd_pressure(2.0, 5.0, 80.0, own_limit=70.0)
    if quiet.oomd_level != memory.PRESSURE_OK:
        failures.append(
            f"a quiet sessions slice was escalated: {quiet.summary()}"
        )
    # The worse verdict stands: a critical parent is not downgraded by a
    # merely tight sessions slice.
    both = _oomd_pressure(70.0, 45.0, 80.0, own_limit=70.0)
    if both.oomd_level != memory.PRESSURE_CRITICAL:
        failures.append(
            "a tight sessions slice downgraded a critical parent slice: "
            f"{both.summary()}"
        )
    # No own limit: the classifier is exactly the old one.
    old = _oomd_pressure(2.0, 50.0, 80.0)
    if old.oomd_level != memory.PRESSURE_OK:
        failures.append(
            "without an own-slice limit the sessions' stall escalated anyway: "
            f"{old.summary()}"
        )


def _check_oomd_escalation(failures: list[str]) -> None:
    """The verdict points derived from oomd's own limit."""
    # Against an 80% limit: tight from 48%, critical from 64%.
    cases = [
        ((30.0, 5.0, 80.0), memory.PRESSURE_OK,
         "a calm slice well under the back-off point"),
        ((47.0, 5.0, 80.0), memory.PRESSURE_OK,
         "just under the tight fraction"),
        ((50.0, 40.0, 80.0), memory.PRESSURE_TIGHT,
         "past 60% of the kill limit"),
        ((66.0, 60.0, 80.0), memory.PRESSURE_CRITICAL,
         "past 80% of the kill limit"),
        ((94.76, 80.0, 80.0), memory.PRESSURE_CRITICAL,
         "the reading taken during the 2026-09-21 kill"),
    ]
    for (slice_psi, own_psi, limit), want, what in cases:
        got = _oomd_pressure(slice_psi, own_psi, limit)
        if got.level != want:
            failures.append(
                f"{what}: slice at {slice_psi}% against a {limit}% oomd limit "
                f"read as {got.level!r}, expected {want!r} ({got.summary()})"
            )
        if want != memory.PRESSURE_OK:
            if got.oomd_level != want:
                failures.append(
                    f"{what}: the oomd verdict was recorded as "
                    f"{got.oomd_level!r} rather than {want!r}; admission reads "
                    "that field on its own and would not hold"
                )
            if not any("oomd" in r or "slice" in r for r in got.reasons):
                failures.append(
                    f"{what}: escalated with no reason mentioning the slice or "
                    f"oomd ({got.reasons!r})"
                )

    # The 2026-09-21 reading against the rules that existed that day: nothing
    # fires. This is the regression, stated as a test.
    old = _pressure(9000.0, 62.0, 3.0)
    if old.level != memory.PRESSURE_OK:
        failures.append(
            "the machine-wide readings from the 2026-09-21 kill no longer read "
            "as OK, so this case no longer demonstrates the blind spot"
        )

    # Whose fault it is, said out loud. The hold message is the only place the
    # user learns whether to close Chrome or wait for a build.
    ours = _oomd_pressure(66.0, 60.0, 80.0)
    if not any("our own sessions" in r for r in ours.reasons):
        failures.append(
            "a slice stalling mostly from our own sessions did not say so: "
            f"{ours.reasons!r}"
        )
    theirs = _oomd_pressure(50.0, 2.0, 80.0)
    if not any("not us" in r for r in theirs.reasons):
        failures.append(
            f"a slice stalling from something else did not say so: {theirs.reasons!r}"
        )
    blind = _oomd_pressure(66.0, None, 80.0)
    if any("not us" in r or "our own" in r for r in blind.reasons):
        failures.append(
            "blame was assigned without an own-cgroup reading to assign it "
            f"from: {blind.reasons!r}"
        )

    # Stand-downs. No limit, no reading, no rule: a machine without oomd, or
    # one whose configuration could not be read, must behave exactly as before.
    for slice_psi, limit, what in (
        (94.76, None, "no oomd limit known"),
        (None, 80.0, "no slice PSI reading"),
        (None, None, "neither"),
    ):
        got = _oomd_pressure(slice_psi, 90.0, limit)
        if got.level != memory.PRESSURE_OK or got.oomd_level != memory.PRESSURE_OK:
            failures.append(
                f"{what}: read as {got.level!r}/{got.oomd_level!r} instead of "
                "standing the oomd rule down"
            )

    # oomd_at_least() is what admission gates on.
    if not _oomd_pressure(66.0, 60.0, 80.0).oomd_at_least(memory.PRESSURE_TIGHT):
        failures.append("a critical oomd verdict did not satisfy at-least-tight")
    if _oomd_pressure(30.0, 5.0, 80.0).oomd_at_least(memory.PRESSURE_TIGHT):
        failures.append("a calm slice satisfied an at-least-tight oomd test")

    # summary() still refuses to look healthy on no readings. cpu-io-weights.md pins
    # this for cpu/io; the slice figure joins the same rule, since a summary
    # built only from context bits describes a machine nothing was measured on.
    nothing = _oomd_pressure(None, None, None, avail=None, swap=None, psi=None)
    if "no readings" not in nothing.summary():
        failures.append(
            "a pressure read with nothing measurable summarised as though it "
            "had data"
        )
    with_slice = _oomd_pressure(50.0, 40.0, 80.0)
    if "slice-psi" not in with_slice.summary():
        failures.append(
            f"the slice stall figure is not in the summary: {with_slice.summary()!r}"
        )

    # The fractions have to be ordered and inside the limit, or the two rungs
    # collapse into one and the bot backs off only once oomd is already firing.
    if not 0 < config.OOMD_TIGHT_FRACTION < config.OOMD_CRITICAL_FRACTION <= 1.0:
        failures.append(
            f"the oomd fractions are not ordered inside (0, 1]: tight="
            f"{config.OOMD_TIGHT_FRACTION}, critical={config.OOMD_CRITICAL_FRACTION}"
        )


def _check_weight_selfcheck(failures: list[str]) -> None:
    """Layer 1: the live cgroup, not the unit file, is the source of truth.

    The 2026-09-08 CPUWeight/IOWeight fix was installed with `systemctl --user
    set-property --runtime`, and systemd drops a --runtime drop-in when the
    unit stops -- which is what an oomd kill does. The protection uninstalled
    itself on the one event it exists for. Both the unit file and `systemctl
    show` read 20 throughout. Only the cgroup read 100.
    """
    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        saved = memory._own_cgroup_path
        want_cpu = config.RESOURCE_CPU_WEIGHT_EXPECTED
        want_io = config.RESOURCE_IO_WEIGHT_EXPECTED
        wrong = 20 if want_cpu != 20 else 100
        try:
            # io.weight really is spelled "default N"; cpu.weight is bare.
            (root / "cpu.weight").write_text(f"{want_cpu}\n", encoding="utf-8")
            (root / "io.weight").write_text(
                f"default {want_io}\n", encoding="utf-8",
            )
            memory._own_cgroup_path = lambda: root   # type: ignore[assignment]
            good = cgroups.check_weights()
            if good.cpu_live != want_cpu or good.io_live != want_io:
                failures.append(
                    f"live weights parsed as cpu={good.cpu_live!r} "
                    f"io={good.io_live!r}; io.weight's 'default N' spelling is "
                    "the one that has to survive"
                )
            if not good.ok() or good.warning_text():
                failures.append(
                    f"matching weights were reported as wrong: {good.summary()}"
                )

            # The regression itself: the cgroup disagreeing with the unit file.
            # The numbers swapped places on 2026-09-22 (the supervisor now runs
            # at the default and the sessions slice carries the 20), so the
            # case is written against the configured value rather than against
            # a literal, which is what let it keep testing the same property.
            (root / "cpu.weight").write_text(f"{wrong}\n", encoding="utf-8")
            (root / "io.weight").write_text(
                f"default {wrong}\n", encoding="utf-8",
            )
            bad = cgroups.check_weights()
            if bad.ok():
                failures.append(
                    f"a live weight of {wrong} against an expected {want_cpu} "
                    "was reported as fine; a cgroup disagreeing with the unit "
                    "file is the exact state the machine was in for a week "
                    "with nothing noticing"
                )
            text = bad.warning_text()
            for needed in (
                str(wrong), str(want_cpu), "cpu.weight", "io.weight", "drop-in",
            ):
                if needed not in text:
                    failures.append(
                        f"the weight warning does not name {needed!r}, so it "
                        f"cannot be acted on: {text!r}"
                    )

            # Unreadable is not wrong. A machine without cgroup v2 must not
            # produce a warning nobody can act on.
            (root / "cpu.weight").unlink()
            (root / "io.weight").unlink()
            blank = cgroups.check_weights()
            if not blank.ok() or blank.warning_text():
                failures.append(
                    "unreadable weights were reported as a mismatch: "
                    f"{blank.summary()}"
                )
            if not blank.error:
                failures.append(
                    "unreadable weights recorded no error, so the summary "
                    "cannot say why it has nothing"
                )
        finally:
            memory._own_cgroup_path = saved          # type: ignore[assignment]

    # The live machine, reported and deliberately NOT asserted. A wrong live
    # weight is a fact about the machine right now, not a defect in this code,
    # and it is precisely the fact the startup check exists to surface. Failing
    # the suite on it would make the harness unusable as a gate on exactly the
    # days the feature is earning its keep, and the pressure to "fix the test"
    # would be pressure to delete the check.
    live = cgroups.check_weights()
    if not live.ok():
        print(f"NOTE: {live.summary()} -- {live.warning_text()}")


def _check_slice_weight_selfcheck(failures: list[str]) -> None:
    """The low CPU share moved to the sessions slice, so the check follows it.

    Until 2026-09-22 the only weight anything verified was the supervisor's,
    which is now the one where a wrong reading costs the least. The number
    that keeps a compile farm off the desktop lives on the sessions slice and
    had nothing looking at it at all. Since 2026-12-09 that number is
    CPUWeight=idle, which the kernel shows as cpu.idle=1, not as a weight.
    """
    want_idle, want_cpu = cgroups.parse_cpu_expectation(
        config.SESSION_SLICE_CPU_WEIGHT_EXPECTED
    )
    want_io = config.SESSION_SLICE_IO_WEIGHT_EXPECTED
    wrong = 100 if want_cpu != 100 else 20
    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        saved = cgroups.session_slice_path
        try:
            cgroups.session_slice_path = lambda: root   # type: ignore[assignment]
            # An idle slice keeps cpu.weight at its default 100, which must
            # not read as wrong.
            (root / "cpu.weight").write_text(
                f"{100 if want_idle else want_cpu}\n", encoding="utf-8",
            )
            if want_idle:
                (root / "cpu.idle").write_text("1\n", encoding="utf-8")
            (root / "io.weight").write_text(
                f"default {want_io}\n", encoding="utf-8",
            )
            good = cgroups.check_session_slice_weights()
            if not good.ok() or good.warning_text():
                failures.append(
                    f"a correctly weighted sessions slice was reported as "
                    f"wrong: {good.summary()}"
                )

            if want_idle:
                (root / "cpu.idle").write_text("0\n", encoding="utf-8")
                desc = "cpu.idle=0 against an expected idle slice"
            else:
                (root / "cpu.weight").write_text(f"{wrong}\n", encoding="utf-8")
                desc = f"cpu.weight={wrong} against an expected {want_cpu}"
            bad = cgroups.check_session_slice_weights()
            if bad.ok():
                failures.append(
                    f"the sessions slice at {desc} was reported as fine; "
                    "that is the 2026-09-08 incident with nothing watching "
                    "for it"
                )
            text = bad.warning_text()
            if config.SESSION_SLICE not in text:
                failures.append(
                    "the slice weight warning does not name the slice, so it "
                    f"reads as the supervisor's: {text!r}"
                )
            if "claude-bot.service" in text:
                failures.append(
                    "the slice weight warning sends the reader to the "
                    f"supervisor's drop-ins, which are not the fault: {text!r}"
                )

            # Unreadable is not wrong, same rule as the supervisor's check.
            (root / "cpu.weight").unlink()
            (root / "io.weight").unlink()
            if want_idle:
                (root / "cpu.idle").unlink()
            blank = cgroups.check_session_slice_weights()
            if not blank.ok() or blank.warning_text():
                failures.append(
                    "an unreadable sessions slice was reported as a mismatch: "
                    f"{blank.summary()}"
                )
        finally:
            cgroups.session_slice_path = saved         # type: ignore[assignment]

    # A machine with no sessions slice at all is a pass: it runs sessions the
    # way it did before scopes existed, and a warning about a slice nothing
    # uses is noise.
    saved = cgroups.session_slice_path
    try:
        cgroups.session_slice_path = lambda: None      # type: ignore[assignment]
        none = cgroups.check_session_slice_weights()
        if not none.ok() or none.warning_text():
            failures.append(
                "a machine with no sessions slice was warned about its "
                f"weights: {none.summary()}"
            )
    finally:
        cgroups.session_slice_path = saved             # type: ignore[assignment]


def _check_slice_headroom_line(failures: list[str]) -> None:
    """Admission must measure the throttle line, not the hard cap.

    memory.high is where the kernel starts reclaiming, and sustained reclaim
    IS the stall pressure oomd kills on. Measuring against memory.max meant
    the gate only engaged thousands of MB above the line, by which point the
    kill it exists to prevent was already being decided. t-8711 died that way
    on 2026-09-22.
    """
    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        saved = cgroups.session_slice_path
        try:
            cgroups.session_slice_path = lambda: root   # type: ignore[assignment]
            mb = 1024 * 1024
            (root / "memory.high").write_text(str(11 * 1024 * mb), encoding="utf-8")
            (root / "memory.max").write_text(str(14 * 1024 * mb), encoding="utf-8")
            (root / "memory.current").write_text(str(10 * 1024 * mb), encoding="utf-8")
            got = cgroups.slice_headroom_mb()
            if got is None or abs(got - 1024) > 1:
                failures.append(
                    f"slice headroom read {got!r} against memory.high=11G, "
                    "current=10G; anything near 4096 means it is still "
                    "measuring the hard cap and the gate engages too late"
                )

            # No memory.high: fall back to the hard cap rather than going
            # blind, which would switch the budget check off entirely.
            (root / "memory.high").write_text("max\n", encoding="utf-8")
            got = cgroups.slice_headroom_mb()
            if got is None or abs(got - 4096) > 1:
                failures.append(
                    f"with memory.high unset the headroom read {got!r}; an "
                    "unset soft limit must fall back to memory.max, not "
                    "disable the check"
                )

            # Neither limit is no finding, never a refusal to work.
            (root / "memory.max").write_text("max\n", encoding="utf-8")
            if cgroups.slice_headroom_mb() is not None:
                failures.append(
                    "a slice with no limit at all reported a headroom figure"
                )
        finally:
            cgroups.session_slice_path = saved         # type: ignore[assignment]


def _check_app_slice_ceiling(failures: list[str]) -> None:
    """Layer 2: the ceiling on the whole application tree, and its self-check.

    Added after 2026-09-21 and 2026-09-23, when a leak *outside the bot*
    (smartmoney-api, 13.2 GB then 10.6 GB) killed the machine twice with a
    global kernel OOM. Global because app.slice read MemoryMax=infinity: there
    was no cgroup limit to reach, so the victim was chosen from the whole task
    table with the desktop in scope.
    """
    dropin = REPO_ROOT / "scripts" / "app.slice.d" / "50-memory.conf"
    if not dropin.exists():
        failures.append(
            "scripts/app.slice.d/50-memory.conf is missing. Without a ceiling "
            "on app.slice, a leak anywhere under it takes the whole machine "
            "rather than one service"
        )
        return
    drop = dropin.read_text(encoding="utf-8")
    high = _as_mb(_ini_value(drop, "MemoryHigh") or "")
    hard = _as_mb(_ini_value(drop, "MemoryMax") or "")
    if high is None or hard is None:
        failures.append(
            "the app.slice drop-in does not set both MemoryHigh and "
            "MemoryMax. MemoryHigh only throttles; MemoryMax is the one that "
            "makes the kill scoped instead of global"
        )
        return
    if not high < hard:
        failures.append(
            f"the app.slice MemoryHigh ({high:.0f}MB) is not below its "
            f"MemoryMax ({hard:.0f}MB)"
        )

    # Until 2026-12-09 the ladder nested: the sessions slice lived inside
    # app.slice and its hard cap had to sit below app.slice's. Since then the
    # sessions slice is a top-level sibling, and the invariant the conf
    # states is a sum instead: the trees that cannot fully leave RAM (cron's
    # 9G with no swap, app.slice treated as unswappable, ~3.1G outside both)
    # fit in the machine's 31.2 GiB together at their hard caps. Machine
    # specific, like the conf it checks.
    if "-" in config.SESSION_SLICE.removesuffix(".slice"):
        failures.append(
            f"{config.SESSION_SLICE} has a dash, so systemd nests it inside "
            "another slice. CPUWeight=idle only ranks a cgroup against its "
            "siblings, so a nested sessions slice would be idle against "
            "Discord and the browsers but not against the rest of the machine"
        )
    cron_mb, outside_mb, ram_mb = 9 * 1024, 3.1 * 1024, 31.2 * 1024
    if hard + cron_mb + outside_mb > ram_mb:
        failures.append(
            f"app.slice MemoryMax ({hard / 1024:.1f}G) plus cron.slice's 9G "
            "and ~3.1G outside both exceeds 31.2G of RAM; the desktop and "
            "the position watchers are no longer protected by arithmetic"
        )

    # config and the shipped file must agree, for the same reason the weight
    # expectations must match the unit files: the startup check compares the
    # LIVE cgroup against config, so a config that has drifted from what we
    # ship reports a correctly installed machine as broken.
    for knob, want_gb, name in (
        (high, config.APP_SLICE_MEM_HIGH_GB_EXPECTED, "MemoryHigh"),
        (hard, config.APP_SLICE_MEM_MAX_GB_EXPECTED, "MemoryMax"),
    ):
        if want_gb and abs(knob / 1024.0 - want_gb) > 0.01:
            failures.append(
                f"scripts/app.slice.d/50-memory.conf sets {name}="
                f"{knob / 1024.0:g}G but config expects {want_gb:g}G; the "
                "startup check would report a correctly installed machine "
                "as unprotected"
            )

    # The check itself. A tighter-than-asked ceiling is fine (still bounded);
    # "max" is the finding, because that is the state both OOMs happened in.
    from bot.claude.cgroups import CeilingCheck
    gb = 1024 ** 3
    absent = CeilingCheck(
        high_live=-1, max_live=-1,
        high_expected_gb=config.APP_SLICE_MEM_HIGH_GB_EXPECTED or 25,
        max_expected_gb=config.APP_SLICE_MEM_MAX_GB_EXPECTED or 27,
    )
    if absent.ok():
        failures.append(
            "an app.slice with no ceiling at all passed the ceiling check"
        )
    elif "global OOM" not in absent.warning_text():
        failures.append(
            "the missing-ceiling warning does not explain that the kill "
            "becomes global; the operator has to know why it matters"
        )
    tighter = CeilingCheck(
        high_live=int(8 * gb), max_live=int(10 * gb),
        high_expected_gb=25, max_expected_gb=27,
    )
    if not tighter.ok():
        failures.append(
            "a ceiling TIGHTER than expected was reported as a problem. "
            "Tighter is still bounded, and a smaller machine may set one "
            "deliberately"
        )
    unreadable = CeilingCheck(
        error="ceilings unreadable",
        high_expected_gb=25, max_expected_gb=27,
    )
    if not unreadable.ok():
        failures.append(
            "an unreadable cgroup was reported as a finding. What cannot be "
            "measured is never a finding, here as everywhere else"
        )

    # Resolving the tree by NAME, not by depth. The first live run of this
    # check reported app-claudesessions.slice, because it had asked for "the
    # slice one level up" and was running inside a session scope.
    src = (REPO_ROOT / "bot" / "claude" / "cgroups.py").read_text(encoding="utf-8")
    if "def app_slice_path" not in src:
        failures.append(
            "cgroups has no app_slice_path(); resolving the tree as the "
            "parent of our own cgroup reads the sessions slice when called "
            "from inside a session scope"
        )

    # It has to actually run at startup, or it is a function nobody calls.
    alerts = (REPO_ROOT / "bot" / "discord" / "resource_alerts.py").read_text(
        encoding="utf-8"
    )
    if "check_app_slice_ceiling" not in alerts:
        failures.append(
            "the app.slice ceiling check is never run at startup"
        )


def _check_supervisor_footprint(failures: list[str]) -> None:
    """The supervisor records its own size, and does not act on it."""
    from bot.claude import memory as mem

    foot = mem.supervisor_footprint()
    if foot.error is None and foot.rss_mb <= 0:
        failures.append(
            f"the supervisor footprint read no memory at all: {foot.summary()}"
        )
    # A rate over the first seconds of life measures start-up, not a leak.
    if foot.growth_mb_per_hour is not None and foot.elapsed_hours < 0.5:
        failures.append(
            "a growth rate was reported before enough time had passed for it "
            "to mean anything; every restart would look like a huge leak"
        )

    # Recorded, never acted on. The guard this file is mostly about kills
    # things; arming one on the supervisor would trade a slow leak for an
    # outage, and the supervisor is what every other mechanism here protects.
    src = (REPO_ROOT / "bot" / "claude" / "memory.py").read_text(encoding="utf-8")
    body = src[src.index("def supervisor_footprint"):]
    for forbidden in ("kill_tree(", "terminate(", ".kill()"):
        if forbidden in body:
            failures.append(
                f"supervisor_footprint reaches for {forbidden} — it is a "
                "recorder, not a guard"
            )
    loop = (REPO_ROOT / "bot" / "autonomy.py").read_text(encoding="utf-8")
    if "supervisor_footprint" not in loop:
        failures.append(
            "nothing ever calls supervisor_footprint, so no growth curve is "
            "recorded and the question it exists to answer stays unanswerable"
        )


def _check_session_slice_units(failures: list[str]) -> None:
    """Layer 3's unit files, and the precedence trap that bit twice."""
    slice_file = REPO_ROOT / "scripts" / f"{config.SESSION_SLICE}"
    dropin = (
        REPO_ROOT / "scripts" / f"{config.SESSION_SLICE}.d" / "50-oomd.conf"
    )
    if not slice_file.exists():
        failures.append(f"{slice_file.name} is missing from scripts/")
        return
    if not dropin.exists():
        failures.append(
            "the sessions slice ships no 50-oomd.conf drop-in. Fedora arms "
            "every user slice from a type-wide drop-in "
            "(/usr/lib/systemd/user/slice.d/10-oomd-per-slice-defaults.conf), "
            "and a drop-in beats a unit fragment, so an oomd limit written "
            "into the fragment is silently ignored"
        )
        return

    frag = slice_file.read_text(encoding="utf-8")
    drop = dropin.read_text(encoding="utf-8")
    if "ManagedOOMMemoryPressureLimit" in frag:
        failures.append(
            "the sessions slice fragment sets ManagedOOMMemoryPressureLimit; "
            "Fedora's type-wide drop-in overrides it and the setting never "
            "takes. It belongs in the unit's own drop-in"
        )
    if "ManagedOOMMemoryPressure=kill" not in drop:
        failures.append("the sessions drop-in does not arm oomd on the slice")

    limit = re.search(r"ManagedOOMMemoryPressureLimit=(\d+)%", drop)
    if not limit:
        failures.append("the sessions drop-in sets no oomd limit percentage")
    else:
        inner = int(limit.group(1))
        if inner >= 80:
            failures.append(
                f"the sessions slice is armed at {inner}%, at or above the "
                "80% every other user slice carries. The sessions' limit has "
                "to be reached FIRST, so oomd kills one session before it "
                "starts on app.slice, where Discord and the supervisor live"
            )

    for knob in ("MemoryHigh", "MemoryMax"):
        if knob not in frag:
            failures.append(f"the sessions slice has no {knob}")
    high = _as_mb(_ini_value(frag, "MemoryHigh") or "")
    hard = _as_mb(_ini_value(frag, "MemoryMax") or "")
    if high is not None and hard is not None and not high < hard:
        failures.append(
            f"the sessions slice MemoryHigh ({high:.0f}MB) is not below its "
            f"MemoryMax ({hard:.0f}MB)"
        )
    want_idle, _ = cgroups.parse_cpu_expectation(
        config.SESSION_SLICE_CPU_WEIGHT_EXPECTED
    )
    cpu_frag = (_ini_value(frag, "CPUWeight") or "").strip().lower()
    if want_idle and cpu_frag != "idle":
        failures.append(
            f"config expects the sessions slice to be idle but the shipped "
            f"unit says CPUWeight={cpu_frag or '(unset)'}; the startup check "
            "would report a correctly installed machine as broken"
        )
    for knob in ("CPUWeight", "IOWeight"):
        if knob not in frag:
            failures.append(
                f"the sessions slice has no {knob}. A scope in this slice is "
                "no longer inside the service's cgroup and would inherit the "
                "default weight of 100, which is the regression that made the "
                "desktop unusable"
            )

    # The supervisor must be the last thing oomd considers, not the first
    # thing it finds. This is the half of Layer 3 that does not depend on
    # scopes working at all.
    unit = (REPO_ROOT / "scripts" / "claude-bot.service").read_text(encoding="utf-8")
    if "ManagedOOMPreference=avoid" not in unit:
        failures.append(
            "claude-bot.service does not carry ManagedOOMPreference=avoid, so "
            "oomd may pick the supervisor and every live session with it"
        )

    # The per-session ladder: throttle, warn, the bot reaps and explains, and
    # only then a silent kernel kill.
    if not config.SESSION_MEM_HIGH_MB < config.SESSION_MEM_HARD_MB:
        failures.append(
            f"the per-session soft ceiling ({config.SESSION_MEM_HIGH_MB}MB) is "
            f"not below the hard one ({config.SESSION_MEM_HARD_MB}MB), so the "
            "throttle never applies before the kernel kill"
        )
    if not config.SESSION_MEM_KILL_MB < config.SESSION_MEM_HARD_MB:
        failures.append(
            f"the bot's own reap ({config.SESSION_MEM_KILL_MB}MB) is not below "
            f"the cgroup hard ceiling ({config.SESSION_MEM_HARD_MB}MB); the "
            "kernel would kill first and the session would never be told why"
        )


def _ini_value(text: str, key: str) -> str | None:
    match = re.search(rf"^{re.escape(key)}=(.+)$", text, re.MULTILINE)
    return match.group(1).strip() if match else None


async def _amain() -> int:
    failures: list[str] = []

    _check_tree_measurement(failures)
    _check_tree_reap(failures)
    _check_descendants_signalled_first(failures)
    _check_journal_verdict(failures)
    _check_marker_roundtrip(failures)
    _check_unit_file(failures)
    _check_installed_unit(failures)
    _check_runtime_readings(failures)
    _check_guard_messages(failures)
    _check_kill_result_keeps_the_work_record(failures)
    _check_nudge_text(failures)
    _check_pressure_classifier(failures)
    _check_cgroup_psi_readers(failures)
    _check_oomd_policy_parse(failures)
    _check_own_slice_oomd(failures)
    _check_oomd_escalation(failures)
    _check_weight_selfcheck(failures)
    _check_slice_weight_selfcheck(failures)
    _check_slice_headroom_line(failures)
    _check_session_slice_units(failures)
    _check_app_slice_ceiling(failures)
    _check_supervisor_footprint(failures)
    _check_over_own_high(failures)
    _check_orphan_detection(failures)
    _check_fleet_kill_wording(failures)
    _check_budget_told_up_front(failures)
    _check_thresholds_fit_the_machine(failures)
    await _check_sensor_cleanup(failures)
    await _check_fleet_arbitration(failures)
    await _check_admission_gate(failures)
    await _check_root_reaping_left_to_asyncio(failures)
    await _check_auto_resume(failures)

    if failures:
        print("FAIL: session memory guard")
        for f in failures:
            print(f"  - {f}")
        return 1

    print("PASS: a runaway session is measured through its descendants, reaped")
    print(f"      whole at {config.SESSION_MEM_KILL_MB}MB (below the unit's own cap), and resumed")
    print(f"      once ({config.MEMORY_KILL_MAX_RETRIES}x) knowing the ceiling. The unit survives a")
    print("      descendant being OOM-killed, and an OOM restart says so.")
    print("      The machine itself is read too: a starving box holds new sessions,")
    print("      leaked build daemons nobody owns are found in the cgroup and")
    print("      reclaimed, exactly one of several well-behaved sessions is chosen")
    print("      when the fleet together is the problem, and every session is told")
    print(f"      its {config.SESSION_MEM_KILL_MB / 1024:.0f} GB budget before it is enforced.")
    return 0


if __name__ == "__main__":
    sys.exit(asyncio.run(_amain()))
