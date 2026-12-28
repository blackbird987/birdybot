"""Keeps a session's own shell from stopping what the session runs on.

On 2026-12-28 a session's test clean-up looked up the parent of its own test
processes and killed that. The starter of one of them was gone, so the parent
was `systemd --user`, and the whole desktop closed with every session in it.

The pids were computed, so the text of a command says nothing. These files look
at the pids a `kill`, `pkill` or `killall` is about to hit:

- `env.bash` is read by every bash of the session (BASH_ENV) and puts a function
  over the `kill` that is built into bash;
- `bin/` goes in front of PATH, for `pkill`, `killall` and the `kill` that
  `xargs` and other programs start. The CLI's own shell has a `pkill` function
  that ends in the one on PATH, so a function alone would not be reached there;
- `guard.bash` decides. When it breaks, the kill goes through.

A speed bump for accidents, not a boundary: `os.kill` in Python and
`/usr/bin/kill` go around it. Why, and what was looked at instead:
docs/design/kill-guard.md.
"""

from __future__ import annotations

import functools
import logging
import os
import sys
from pathlib import Path

import psutil

log = logging.getLogger(__name__)

GUARD_DIR = Path(__file__).resolve().parent
ENV_FILE = GUARD_DIR / "env.bash"
BIN_DIR = GUARD_DIR / "bin"

# The three names a session's env gets. vault.py reserves them.
DIR_VAR = "BOT_KILL_GUARD"
PIDS_VAR = "BOT_KILL_GUARD_PIDS"
NEXT_VAR = "BOT_KILL_GUARD_NEXT"


def _is_a_guard(path: str) -> bool:
    """One of these files, also in another checkout. Each does the whole job, and
    two that read or call each other would never end."""
    own = Path(path)
    return own.parent.name == GUARD_DIR.name and own.name in (ENV_FILE.name, BIN_DIR.name)


def _is_user_manager(proc: psutil.Process) -> bool:
    try:
        cmdline = proc.cmdline()
        return (
            len(cmdline) > 1
            and os.path.basename(cmdline[0]) == "systemd"
            and "--user" in cmdline[1:]
            and proc.uids().real == os.getuid()
        )
    except (psutil.Error, OSError):
        return False


@functools.lru_cache(maxsize=1)
def protected() -> str:
    """`bot=1 manager=2 parent=3`: what no shell of a session may signal.

    Once per process: the bot's parents and the user's manager outlive it. The
    session's own CLI is not in here, the shell finds that one itself.
    """
    found: dict[int, str] = {os.getpid(): "bot"}
    try:
        for proc in psutil.Process().parents():
            found[proc.pid] = "manager" if _is_user_manager(proc) else "parent"
    except (psutil.Error, OSError):
        log.warning("Kill guard: could not read all parents of the bot", exc_info=True)
    if "manager" not in found.values():
        found.update(
            (proc.pid, "manager") for proc in psutil.process_iter()
            if _is_user_manager(proc)
        )
    return " ".join(f"{what}={pid}" for pid, what in found.items())


def apply_env(env: dict[str, str]) -> None:
    """Put the guard in front of the shells of a session that gets this env.

    Not for a sandboxed session: its shells have a process numbering of their
    own, in which none of these processes exists and any number can be another.
    """
    if not sys.platform.startswith("linux"):
        return
    before = env.get("BASH_ENV", "")
    if before and not _is_a_guard(before):
        env[NEXT_VAR] = before
    env["BASH_ENV"] = str(ENV_FILE)
    env[DIR_VAR] = str(GUARD_DIR)
    env[PIDS_VAR] = protected()
    path = env.get("PATH") or os.defpath
    rest = [d for d in path.split(os.pathsep) if not _is_a_guard(d)]
    env["PATH"] = os.pathsep.join([str(BIN_DIR), *rest])
