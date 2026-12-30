"""A scratch checkout, a stand-in for systemd that follows the unit file, and a
stand-in bot whose behaviour is part of its code. For `test_way_back.py`.

Nothing here talks to a real systemd. The command lines are the ones of
`scripts/claude-bot.service`, with the paths of the scratch folder.
"""

from __future__ import annotations

import json
import os
import shlex
import signal
import socket
import subprocess
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
STATE = {"note": "what the bot remembers", "form": 1}

# The bot of these tests. DOES is what this version does, READS the forms of the
# state it understands. It pings like bot/sd_watchdog.py: while all is well.
_BOT = '''
import json, os, signal, socket, sys, time
from pathlib import Path
HERE = Path(__file__).resolve().parent.parent
DOES, READS = (HERE / "bot/does.txt").read_text().split(), json.loads((HERE / "bot/reads.txt").read_text())
data = Path("data")

def mark(**fields):
    path = data / "way-back/attempt.json"
    record = json.loads(path.read_text()); record.update(fields); path.write_text(json.dumps(record))

def ping(what):
    with socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM) as s:
        s.connect(os.environ["NOTIFY_SOCKET"]); s.send(what)

def stop(*_):
    mark(planned=True); sys.exit(0)

with open(data / "starts.txt", "a") as out:
    out.write(json.dumps(dict(code=str(HERE), cwd=os.getcwd(), pid=os.getpid(), does=DOES,
              pythonpath=os.environ.get("PYTHONPATH"))) + "\\n")
if json.loads((data / "state.json").read_text())["form"] not in READS:
    print("the state is not one I know", file=sys.stderr); sys.exit(4)
if "crash" in DOES: raise RuntimeError("this version is broken")
if "exit" in DOES: sys.exit(int(DOES[1]))
if "kill" in DOES: os.kill(os.getpid(), signal.SIGKILL)
if "offline" in DOES: mark(outside="no network"); sys.exit(5)
if "newform" in DOES: (data / "state.json").write_text(json.dumps(dict(note="newer", form=2)))
if "loop-dead" in DOES: signal.pthread_sigmask(signal.SIG_BLOCK, [signal.SIGTERM]); time.sleep(60)
signal.signal(signal.SIGTERM, stop)
ping(b"READY=1")
until = time.monotonic() + (0.3 if "never-ready" in DOES else 60)
while time.monotonic() < until:
    ping(b"WATCHDOG=1"); time.sleep(0.05)
time.sleep(60)
'''
_CHECK = '''
import json, os, sys
from pathlib import Path
reads = json.loads((Path(__file__).parent / "reads.txt").read_text())
state = Path(os.environ["BOT_SCRATCH_DATA_DIR"]) / "state.json"
try: ok = json.loads(state.read_text())["form"] in reads
except ValueError: ok = False
sys.exit(0 if ok else 4)
'''


def git(repo: Path, *args: str) -> str:
    return subprocess.run(
        ["git", "-c", "user.name=t", "-c", "user.email=t@example.invalid", "-C", str(repo), *args],
        capture_output=True, text=True, check=True).stdout.strip()


def python_in(repo: Path) -> None:
    """`.venv/bin/python3` of a scratch checkout: the interpreter of this test."""
    there = repo / ".venv/bin/python3"
    there.parent.mkdir(parents=True)
    there.write_text(f'#!/bin/sh\nexec "{sys.executable}" "$@"\n')
    there.chmod(0o755)


class Checkout:
    def __init__(self, tmp: Path) -> None:
        self.repo = tmp / "checkout"
        self.data = self.repo / "data"
        self.records = self.data / "way-back"
        (self.repo / "bot").mkdir(parents=True)
        self.data.mkdir()
        python_in(self.repo)
        (self.repo / ".gitignore").write_text("data\n.venv\n__pycache__\n")
        (self.repo / "TODO.md").write_text("nothing\n")
        (self.repo / "pyproject.toml").write_text("[project]\n")
        (self.repo / "scripts").mkdir()
        (self.repo / "scripts/x.py").write_text("")
        (self.repo / "bot/__init__.py").write_text("")
        (self.repo / "bot/__main__.py").write_text(_BOT)
        (self.repo / "bot/start_check.py").write_text(_CHECK)
        self.state(STATE)
        git(self.repo, "init", "-q")
        self.launcher = tmp / "installed" / "way_back.py"
        self.launcher.parent.mkdir()
        self.launcher.write_bytes((ROOT / "scripts/way_back.py").read_bytes())

    def version(self, does: str = "well", reads: tuple[int, ...] = (1,)) -> str:
        (self.repo / "bot/does.txt").write_text(does)
        (self.repo / "bot/reads.txt").write_text(json.dumps(reads))
        git(self.repo, "add", "-A")
        git(self.repo, "commit", "-q", "--allow-empty", "-m", does)
        return git(self.repo, "rev-parse", "HEAD")

    def keep_as_good(self) -> str:
        """What the bot does after ten good minutes (tested on its own as well)."""
        sha = git(self.repo, "rev-parse", "HEAD")
        kept = self.records / sha
        kept.mkdir(parents=True)
        subprocess.run(f'git -C "{self.repo}" archive {sha} | tar -x -C "{kept}"',
                       shell=True, check=True)
        self.write("good", {"identity": sha, "sha": sha, "packages": {}})
        return sha

    def state(self, value) -> None:
        text = value if isinstance(value, str) else json.dumps(value)
        (self.data / "state.json").write_text(text)

    def read(self, name: str) -> dict:
        try:
            return json.loads((self.records / f"{name}.json").read_text())
        except FileNotFoundError:
            return {}

    def write(self, name: str, record: dict) -> None:
        self.records.mkdir(exist_ok=True)
        (self.records / f"{name}.json").write_text(json.dumps(record))

    def starts(self) -> list[dict]:
        try:
            lines = (self.data / "starts.txt").read_text().splitlines()
        except FileNotFoundError:
            return []
        return [json.loads(line) for line in lines]

    def by_hand(self, command: str) -> str:
        done = subprocess.run(["/usr/bin/python3", "-I", str(self.launcher), command, str(self.repo)],
                              capture_output=True, text=True)
        return done.stdout + done.stderr


class Systemd:
    """Runs the unit's own lines: start, watchdog, stop, and start again."""

    WATCHDOG_SECS = 1.2

    def __init__(self, checkout: Checkout) -> None:
        self.c = checkout
        self.log = ""
        self.process: subprocess.Popen | None = None
        self.lines = dict(
            line.split("=", 1) for line in self.unit().splitlines()
            if line.startswith(("ExecStart=", "ExecStopPost=", "RestartPrevent")))
        self.socket_path = tempfile.mktemp(prefix="notify-")
        self.socket = socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM)
        self.socket.bind(self.socket_path)
        self.socket.settimeout(0.05)

    def unit(self) -> str:
        text = (ROOT / "scripts/claude-bot.service").read_text(encoding="utf-8")
        return text.replace(
            "/home/quincy/.local/share/claude-bot/way_back.py", str(self.c.launcher)
        ).replace("/home/quincy/Programming/claude-telegram-bot", str(self.c.repo))

    def _env(self, **more: str) -> dict[str, str]:
        env = {k: v for k, v in os.environ.items()
               if k not in ("PYTHONPATH", "WATCHDOG_USEC", "WATCHDOG_PID")}
        return {**env, "NOTIFY_SOCKET": self.socket_path, **more}

    def start(self) -> None:
        """Until it is up (answers with READY=1) or has ended."""
        with open(self.c.repo.parent / "journal", "ab") as journal:
            self.process = subprocess.Popen(
                shlex.split(self.lines["ExecStart"]), cwd=self.c.repo, env=self._env(),
                stdin=subprocess.DEVNULL, stdout=journal, stderr=journal)

    def run(self, until_up: float = 0.0) -> str:
        """One start to its end. "up" when it still pings after *until_up* seconds."""
        self.start()
        began = last = time.monotonic()
        by_watchdog = False
        while self.process.poll() is None:
            try:
                self.socket.recv(64)
                last = time.monotonic()
                if until_up and last - began > until_up:
                    return "up"
            except TimeoutError:
                if time.monotonic() - last > self.WATCHDOG_SECS and not by_watchdog:
                    by_watchdog = True
                    self.process.send_signal(signal.SIGABRT)
        return self.ended("watchdog" if by_watchdog else "")

    def stop(self) -> str:
        """`systemctl stop`, or the bot's own planned end."""
        self.process.send_signal(signal.SIGTERM)
        self.process.wait(10)
        return self.ended("")

    def ended(self, result: str) -> str:
        code = self.process.returncode
        if code >= 0:
            how, status = "exited", str(code)
        else:
            sig = signal.Signals(-code)
            how = "dumped" if sig is signal.SIGABRT else "killed"
            status = sig.name.removeprefix("SIG")
        self.stop_post(result or ("success" if code == 0 else "exit-code"), how, status)
        self._drain()
        return f"{how} {status}"

    def stop_post(self, result: str, code: str = "", status: str = "") -> None:
        done = subprocess.run(
            shlex.split(self.lines["ExecStopPost"].lstrip("-")), cwd=self.c.repo,
            env=self._env(SERVICE_RESULT=result, EXIT_CODE=code, EXIT_STATUS=status),
            capture_output=True, text=True)
        self.log += done.stderr

    def late_disk(self) -> None:
        """ExecStartPre fails: ExecStart never runs, ExecStopPost does."""
        self.stop_post("exit-code", "exited", "1")

    def _drain(self) -> None:
        while True:
            try:
                self.socket.recv(64)
            except TimeoutError:
                return

    def close(self) -> None:
        if self.process and self.process.poll() is None:
            self.process.kill()
            self.process.wait()
        self.socket.close()
        Path(self.socket_path).unlink(missing_ok=True)
