#!/usr/bin/python3 -I
"""The way back: starts the bot, and the last good version when the new one fails.

Runs in front of `python -m bot` under the systemd unit, from a COPY outside the
checkout (`scripts/install_unit.py` puts it there), so no merge can break it. It
is what is left when everything else is broken: standard library only, nothing
from `bot`, and when it does not know what to do it starts the checkout.

    way_back.py start <repo>     ExecStart: choose a version, then become the bot
    way_back.py stopped <repo>   ExecStopPost: write down how that start ended
    way_back.py status <repo>    show what is on record
    way_back.py forget <repo>    try the checkout again at the next start
    way_back.py ok               can this copy run at all (the unit asks first)

What counts as a failed start and why: docs/design/way-back.md. The bot reads and
writes the same records through `bot/way_back.py`, which loads this file.
"""

import hashlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

FAILS = 3                   # failed starts in a row of one version: go back
CODE = ("bot", "scripts", "pyproject.toml")   # an edit anywhere else is no new version
ALREADY_RUNNING, STATE_UNREADABLE = 3, 4      # exit codes of bot/app.py
GIT_SECS, JOURNAL_SECS = 10, 5
# Two of these and the git calls have to fit well inside the unit's WatchdogSec.
READER_SECS = 60


def log(text):
    print(f"way back: {text}", file=sys.stderr, flush=True)


# --- Records ---

def folder(repo):
    return Path(repo) / "data" / "way-back"


def read(repo, name):
    """A record, or {} when it is missing or not what it should be."""
    try:
        found = json.loads((folder(repo) / f"{name}.json").read_text("utf-8"))
    except (OSError, ValueError):
        return {}
    return found if isinstance(found, dict) else {}


def write(repo, name, record):
    folder(repo).mkdir(parents=True, exist_ok=True)
    path = folder(repo) / f"{name}.json"
    tmp = path.with_suffix(".tmp")
    with open(tmp, "w", encoding="utf-8") as out:
        json.dump(record, out, indent=1)
        out.flush()
        os.fsync(out.fileno())
    os.replace(tmp, path)


def drop(repo, name):
    (folder(repo) / f"{name}.json").unlink(missing_ok=True)


def boot_id():
    try:
        return Path("/proc/sys/kernel/random/boot_id").read_text().strip()
    except OSError:
        return ""


# --- Which version is this ---

def git(repo, *args):
    """What git says, as bytes. Raises when it cannot answer in time."""
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    env["GIT_OPTIONAL_LOCKS"] = "0"
    return subprocess.run(
        ["git", "-c", "core.fsmonitor=false", "-C", str(repo), *args], env=env,
        stdin=subprocess.DEVNULL, capture_output=True, check=True, timeout=GIT_SECS,
    ).stdout


def identity(repo):
    """The commit, plus a hash of what was changed in the code since. None: unknown."""
    try:
        sha = git(repo, "rev-parse", "--verify", "HEAD").decode().strip()
        diff = git(repo, "diff", "--no-ext-diff", "--no-textconv", "--binary",
                   "HEAD", "--", *CODE)
    except (OSError, subprocess.SubprocessError) as exc:
        log(f"git could not say which version this is ({exc})")
        return None
    return f"{sha}+{hashlib.sha256(diff).hexdigest()[:12]}" if diff else sha


def python_of(repo):
    return str(Path(repo) / ".venv" / "bin" / "python3")


def good_copy(repo):
    """The folder with the last good version, or None."""
    sha = read(repo, "good").get("sha") or ""
    kept = folder(repo) / sha
    return kept if sha and (kept / "bot" / "__main__.py").is_file() else None


# --- The state, as the last good version sees it ---

def old_one_reads(repo, kept, state, backup):
    """True, False, or None when that could not be found out.

    The last good version reads scratch copies, in a folder of its own: it can
    write nothing to the real one (`BOT_SCRATCH_DATA_DIR`, bot/config.py).
    """
    scratch = tempfile.mkdtemp(prefix="read-", dir=folder(repo))
    try:
        for source, name in ((state, "state.json"), (backup, "state.bak")):
            if source and source.exists():
                shutil.copyfile(source, Path(scratch) / name)
        env = {k: v for k, v in os.environ.items()
               if k != "NOTIFY_SOCKET" and not k.startswith("WATCHDOG_")}
        env.update(PYTHONPATH=str(kept), BOT_SCRATCH_DATA_DIR=scratch)
        code = subprocess.run(
            [python_of(repo), "-B", "-P", "-m", "bot.start_check", "--read-state"],
            cwd=scratch, env=env, stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL, timeout=READER_SECS,
        ).returncode
    except (OSError, subprocess.SubprocessError) as exc:
        log(f"the last good version could not look at the state ({exc})")
        return None
    finally:
        shutil.rmtree(scratch, ignore_errors=True)
    return {0: True, STATE_UNREADABLE: False}.get(code)


def copy_safely(source, target):
    shutil.copyfile(source, target)
    with open(target, "rb+") as out:
        os.fsync(out.fileno())


def go_back(repo, here, kept, why):
    """Put the last good version in place of *here*. False: stay where we are."""
    data = Path(repo) / "data"
    state, backup, before = (data / "state.json", data / "state.bak",
                             folder(repo) / "state-before.json")
    reads = old_one_reads(repo, kept, state, backup)
    use_before = False
    if why == "state" and not reads:
        log("the last good version cannot read the state either: not going back")
        return False
    if reads is False:
        if not before.exists() or not old_one_reads(repo, kept, before, None):
            log("the last good version can read no copy of the state: not going back")
            return False
        use_before = True

    # Nothing is changed before this copy is safely on the disk.
    aside = folder(repo) / f"aside-{time.strftime('%Y%m%d-%H%M%S')}"
    aside.mkdir(parents=True, exist_ok=True)
    for source in (state, backup):
        if source.exists():
            copy_safely(source, aside / source.name)
    failed = read(repo, "failures")
    failed = failed if failed.get("identity") == here else {}
    bad = {"identity": here, "since": time.time(), "why": why,
           "times": failed.get("count", 0), "how": failed.get("how", ""),
           "lines": failed.get("lines", []), "aside": str(aside),
           "state": "before" if use_before else "kept", "good": kept.name}
    if use_before:
        fresh = state.with_suffix(".way-back")
        copy_safely(before, fresh)
        os.replace(fresh, state)
        backup.unlink(missing_ok=True)      # its copy is in `aside`
    write(repo, "notice", bad)
    write(repo, "bad", bad)
    log(f"version {here[:12]} does not start, going back to {kept.name[:12]}")
    return True


# --- The two ends of a start ---

def choose(repo, here):
    """The folder of the last good version to run, or None for the checkout."""
    kept, bad, last = good_copy(repo), read(repo, "bad"), read(repo, "attempt")
    if bad:
        if kept is None:
            log("the last good version is gone, starting the checkout")
            return None
        # Only a planned stop with another version in place is a repair. A crash
        # of the old copy, or git not answering, is no reason to leave it.
        if here is None or here == bad.get("identity") or not last.get("planned"):
            return kept
        log(f"trying the checkout again, it is another version now ({here[:12]})")
        drop(repo, "bad")
        drop(repo, "failures")
        return None
    if here is None or kept is None or read(repo, "good").get("identity") == here:
        return None
    if last.get("identity") == here and last.get("end") == "state":
        return kept if go_back(repo, here, kept, "state") else None
    failed = read(repo, "failures")
    if failed.get("identity") == here and failed.get("count", 0) >= FAILS:
        return kept if go_back(repo, here, kept, "failed") else None
    return None


def start(repo):
    kept, env = None, dict(os.environ)
    try:
        here = identity(repo)
        kept = choose(repo, here)
        write(repo, "attempt", {
            "identity": here, "copy": "old" if kept else "main",
            "sha": kept.name if kept else (here or "").split("+")[0],
            "boot": boot_id(), "pid": os.getpid(), "started": time.time(),
            "open": True, "phase": "started", "planned": False, "outside": "",
            "end": ""})
    except Exception as exc:
        log(f"went wrong itself ({type(exc).__name__}: {exc}), starting anyway")
    command = [python_of(repo), "-m", "bot"]
    if kept:
        env["PYTHONPATH"] = str(kept)
        command.insert(1, "-P")
    log(f"starting {'the last good version ' + kept.name[:12] if kept else 'the checkout'}")
    os.chdir(repo)
    os.execve(command[0], command, env)


def how_it_ended(attempt):
    """(what to write down, whether it counts) for the start that just ended."""
    code, status = os.environ.get("EXIT_CODE", ""), os.environ.get("EXIT_STATUS", "")
    if attempt.get("boot") != boot_id():
        return "cut off", False
    if attempt.get("planned"):
        return "planned", False
    if code == "exited" and status == str(ALREADY_RUNNING):
        return "already running", False
    if code == "exited" and status == str(STATE_UNREADABLE):
        return "state", False
    # A stop that came before the bot listened for one. Once it does, it writes
    # `planned` itself; a frozen one is killed later, and that does count.
    if code == "killed" and status == "TERM":
        return "planned", False
    if attempt.get("outside"):
        return "outside", False
    result = os.environ.get("SERVICE_RESULT", "")
    return f"{code} {status}{', ' + result if result else ''}".strip(), True


def last_lines(attempt):
    try:
        out = subprocess.run(
            ["journalctl", "--user", f"_PID={int(attempt['pid'])}",
             f"--since=@{int(attempt['started'])}", "-n", "15", "-o", "cat",
             "--no-pager", "-q"],
            stdin=subprocess.DEVNULL, capture_output=True, timeout=JOURNAL_SECS)
        return out.stdout.decode("utf-8", "replace").splitlines()
    except (OSError, ValueError, KeyError, subprocess.SubprocessError):
        return []


def stopped(repo):
    if not (Path(repo) / "data").is_dir():
        return                              # the disk is not there (yet)
    attempt = read(repo, "attempt")
    if not attempt.get("open"):
        return                              # nothing was started: ExecStartPre
    end, counts = how_it_ended(attempt)
    here = attempt.get("identity")
    if (counts and here and attempt.get("copy") == "main"
            and here != read(repo, "good").get("identity")):
        failed = read(repo, "failures")
        times = failed.get("count", 0) if failed.get("identity") == here else 0
        write(repo, "failures", {"identity": here, "count": times + 1, "how": end,
                                 "lines": last_lines(attempt), "at": time.time()})
        log(f"failed start {times + 1} of version {here[:12]} ({end})")
    attempt.update(open=False, end=end, ended=time.time())
    if end == "planned":
        attempt["planned"] = True
    write(repo, "attempt", attempt)


# --- By hand ---

def status(repo):
    print(f"checkout: {identity(repo)}")
    for name in ("attempt", "failures", "good", "bad", "notice"):
        record = read(repo, name)
        record.pop("packages", None)
        print(f"{name}: {json.dumps(record, indent=1) if record else 'none'}")
    kept = good_copy(repo)
    print(f"last good version: {kept or 'none kept'}")


def forget(repo):
    drop(repo, "bad")
    drop(repo, "failures")
    # Or the next start would go back again for the same unreadable state.
    attempt = read(repo, "attempt")
    if attempt.get("end") == "state":
        attempt["end"] = "forgotten"
        write(repo, "attempt", attempt)
    print("forgotten: the next start takes the checkout")


def main(argv):
    commands = {"start": start, "stopped": stopped, "status": status, "forget": forget}
    if argv == ["ok"]:
        print("ok")                         # an empty file would exit with 0 as well
        return 0
    if len(argv) != 2 or argv[0] not in commands:
        print(__doc__, file=sys.stderr)
        return 2
    commands[argv[0]](os.path.abspath(argv[1]))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
