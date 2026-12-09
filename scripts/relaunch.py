"""Delayed bot relaunch — brings the bot back after it exits.

Spawned by both restart paths in ``bot/app.py``: the coalesced `/reboot`
executor, and the signal handler that catches a bot being killed.

Usage: python scripts/relaunch.py <project_root>

Waits for the old process to exit (via PID file), then brings the bot back:
through ``systemctl --user restart claude-bot.service`` whenever that unit is
installed, so the service stays the one launcher, and by starting
``python -m bot`` itself only on a machine without it. Does nothing at all
when it is already running under the service, whose Restart= does the job.
"""

import os
import subprocess
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from bot.procutil import (  # noqa: E402  (needs the path above)
    detached_kwargs,
    is_process_alive,
)


# The unit shipped in scripts/. Renaming it on install costs only the check
# below, which then falls back to relaunching ourselves.
SERVICE_UNIT = "claude-bot.service"


def _under_service_unit() -> bool:
    """Is a systemd service already responsible for restarting the bot?

    If one is, starting a replacement here puts two candidates in a race for
    the PID lock. The loser exits immediately — and when the loser is the
    supervised one, `Restart=always` turns that into a restart loop until
    systemd gives up on the unit, leaving a bot that runs but is no longer
    watched by anything.

    Read from the cgroup, not from INVOCATION_ID: a desktop terminal is itself
    a systemd *scope* and exports that variable, so a bot started by hand from
    Konsole would inherit it and look supervised when nothing is watching.
    The cgroup path names the unit that actually owns this process.
    """
    try:
        cgroup = Path("/proc/self/cgroup").read_text(encoding="utf-8")
    except OSError:
        return False  # not Linux, or no /proc — nobody else is restarting us
    return SERVICE_UNIT in cgroup


def _service_installed() -> bool:
    """Is claude-bot.service known to the user manager?

    When it is, the service is the one launcher. Starting a bot here instead
    would put the bot outside the unit (no MemoryLow, no watchdog, none of the
    unit's settings) and leave the service to exit against our PID lock. From
    2026-12-07 to 2026-12-09 that is exactly where the bot ran: a desktop
    launcher had started it, and every reboot after that relaunched it in the
    same transient unit.
    """
    try:
        res = subprocess.run(
            ["systemctl", "--user", "show", "-p", "LoadState", "--value", SERVICE_UNIT],
            capture_output=True, text=True, timeout=10,
        )
    except Exception:
        return False
    return res.returncode == 0 and res.stdout.strip() == "loaded"


def _note(cwd: str, msg: str) -> None:
    """Append one line to data/logs/relaunch.log. Never raises.

    stdout goes nowhere for a detached relauncher, and this is the only
    trace of which way a reboot was brought back.
    """
    print(msg)
    try:
        log_dir = Path(cwd) / "data" / "logs"
        log_dir.mkdir(parents=True, exist_ok=True)
        stamp = time.strftime("%Y-%m-%d %H:%M:%S")
        with open(log_dir / "relaunch.log", "a", encoding="utf-8") as fh:
            fh.write(f"{stamp} pid={os.getpid()} {msg}\n")
    except OSError:
        pass


def _old_pid(pid_file: Path) -> int | None:
    try:
        return int(pid_file.read_text().strip())
    except (ValueError, OSError):
        return None


def main():
    if len(sys.argv) < 2:
        print("Usage: relaunch.py <project_root>")
        sys.exit(1)

    cwd = sys.argv[1]

    if _under_service_unit():
        _note(cwd, "Running under systemd, leaving the restart to the unit.")
        return

    pid_file = Path(cwd) / "data" / "bot.pid"
    # Read before the old bot gets the chance to remove it: the pid to wait
    # on is the one that spawned us, and the file is the record of it.
    old_pid = _old_pid(pid_file) or os.getppid()

    if _service_installed():
        # The service must not start while the old bot still holds the PID
        # lock, or it exits with ALREADY_RUNNING_EXIT_CODE and, by design,
        # stays down. The old bot has already drained its queries by the
        # time it spawns us, but shutdown can still take a while, so wait
        # well past the unit's own TimeoutStopSec.
        deadline = time.monotonic() + 600
        while time.monotonic() < deadline and is_process_alive(old_pid):
            time.sleep(0.5)
        if is_process_alive(old_pid):
            _note(cwd, f"Old bot pid {old_pid} still alive after 600s; not "
                       f"starting {SERVICE_UNIT} on top of it.")
            return
        try:
            res = subprocess.run(
                ["systemctl", "--user", "restart", SERVICE_UNIT],
                capture_output=True, text=True, timeout=60,
            )
            if res.returncode == 0:
                _note(cwd, f"Old bot pid {old_pid} gone; restarted {SERVICE_UNIT}.")
                return
            _note(cwd, f"systemctl restart {SERVICE_UNIT} failed "
                       f"(rc={res.returncode}: {res.stderr.strip()[:200]}); "
                       "starting the bot directly instead.")
        except Exception as exc:
            _note(cwd, f"systemctl restart {SERVICE_UNIT} raised {exc!r}; "
                       "starting the bot directly instead.")
    else:
        # Wait up to 15 seconds for the old process to exit
        for _ in range(30):
            time.sleep(0.5)
            if not pid_file.exists() or not is_process_alive(old_pid):
                break

    _note(cwd, "Starting the bot directly.")
    subprocess.Popen([sys.executable, "-m", "bot"], cwd=cwd, **detached_kwargs())


if __name__ == "__main__":
    main()
