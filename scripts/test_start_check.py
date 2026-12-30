#!/usr/bin/env python3
"""Harness for the start check: `bot/start_check.py` and `bot/restart_check.py`.

The check runs as the real process against a copy of this tree, for every way
`DATA_DIR` can be set, and may not touch that copy's own data folder. Then what a
restart does with each answer, and a start that does not get ready. docs/design/way-back.md

    python scripts/test_start_check.py
"""

import _bootstrap  # noqa: F401  -- relaunches under .venv if deps are missing

import asyncio
import contextlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from bot import app, config, reboot_requests, restart_check, start_check, way_back  # noqa: E402
from bot.claude.runner import ClaudeRunner  # noqa: E402
from bot.claude.types import InstanceType  # noqa: E402
from bot.discord import startup  # noqa: E402
from bot.discord.forums import ForumProject, ThreadInfo  # noqa: E402
from bot.discord.startup import StartupMixin  # noqa: E402
from bot.store.state import StateStore  # noqa: E402

FAILS: list[str] = []
ARK, A, B = "90000000000000002", "90000000000000011", "90000000000000012"
HERE = "c" * 40
_ENV = (f"DISCORD_BOT_TOKEN=x\nDISCORD_GUILD_ID=90000000000000001\n"
        f"DISCORD_LOBBY_CHANNEL_ID={ARK}\nDISCORD_USER_ID=90000000000000003\n")


def check(label: str, ok: bool, detail: object = "") -> None:
    print(f"{'PASS' if ok else 'FAIL'}  {label}" + (f"  ({str(detail)[-900:]})" if not ok else ""))
    if not ok:
        FAILS.append(label)


def a_store(folder: Path) -> StateStore:
    """A state with one project, two sessions and two threads."""
    store = StateStore(state_file=folder / "state.json", results_dir=folder / "results")
    store.add_repo("harbor", str(folder))
    for _ in range(2):
        store.create_instance(InstanceType.QUERY, "hello", "harbor", str(folder))
    project = ForumProject(repo_name="harbor", forum_channel_id="90000000000000020")
    for thread in (A, B):
        project.threads[thread] = ThreadInfo(thread_id=thread, session_id="s", origin="bot", topic="t")
    store.set_platform_state("discord", {"forum_projects": {"harbor": project.to_dict()}})
    store.save(wait=True)
    return store


def tree(folder: Path) -> dict[str, tuple]:
    return {str(p.relative_to(folder)): (p.stat().st_mtime_ns, p.stat().st_size)
            for p in [folder, *folder.rglob("*")]}


class Copy:
    """A checkout with this code, and a kept version of it."""

    def __init__(self, tmp: Path) -> None:
        self.tmp, self.repo = tmp, tmp / "checkout"
        self.repo.mkdir()
        self.kept = self.repo / "data/way-back" / ("a" * 40)
        self.kept.mkdir(parents=True)
        # With their times, and compiled once: `run` writes no compiled files, so each
        # of the thirty starts would compile the whole bot again.
        for source, there in ((ROOT, self.repo), (self.repo, self.kept)):
            for part in ("bot", "scripts", "pyproject.toml"):
                subprocess.run(["cp", "-r", "--preserve=timestamps", str(source / part), str(there)], check=True)
            subprocess.run([sys.executable, "-m", "compileall", "-q", str(there / "bot")], check=True)
        (self.repo / ".env").write_text(_ENV + "DATA_DIR=data\n")
        self.store = a_store(self.repo / "data")
        self.state = self.repo / "data/state.json"

    def run(self, code: Path, *args: str, state: str | None = None, **env: str):
        scratch = Path(tempfile.mkdtemp(prefix="scratch-", dir=self.tmp))
        (scratch / "state.json").write_text(state if state is not None else self.state.read_text())
        clean = {k: v for k, v in os.environ.items() if not k.startswith(("DISCORD_", "DATA_DIR", "BOT_"))}
        done = subprocess.run(
            [sys.executable, "-B", "-P", "-m", "bot.start_check", *args], cwd=scratch,
            capture_output=True, text=True, timeout=120,
            env={**clean, "PYTHONPATH": str(code), "BOT_SCRATCH_DATA_DIR": str(scratch), **env})
        shutil.rmtree(scratch)
        return done

    @contextlib.contextmanager
    def edited(self, name: str, more: str):
        path = self.repo / name
        before = path.read_text()
        path.write_text(before + more)
        try:
            yield
        finally:
            path.write_text(before)


def the_process(c: Copy) -> None:
    elsewhere = c.tmp / "elsewhere"
    elsewhere.mkdir()
    overlay = c.repo / ".env.linux"
    for name, main, extra in (
            ("DATA_DIR=data", "DATA_DIR=data\n", None),
            ("an absolute path", f"DATA_DIR={elsewhere}\n", None),
            ("set in the platform overlay", "DATA_DIR=data\n", f"DATA_DIR={elsewhere}\n"),
            ("no DATA_DIR", "", None)):
        (c.repo / ".env").write_text(_ENV + main)
        overlay.write_text(extra) if extra else overlay.unlink(missing_ok=True)
        before = tree(c.repo / "data"), tree(elsewhere)
        new, kept = c.run(c.repo), c.run(c.kept)
        reads = c.run(c.kept, "--read-state")
        said = json.loads(new.stdout.splitlines()[-1]) if new.returncode == 0 else {}
        check(f"{name}: the new version passes and says what it holds",
              {k: said.get(k) for k in ("projects", "sessions", "threads")}
              == {"projects": 1, "sessions": 2, "threads": 2}, (new.returncode, new.stderr, new.stdout))
        check(f"{name}: so do the control run and the state reader",
              (kept.returncode, reads.returncode) == (0, 0), (kept.stderr, reads.stderr))
        check(f"{name}: the real data folder is untouched",
              before == (tree(c.repo / "data"), tree(elsewhere)))
    overlay.unlink(missing_ok=True)
    (c.repo / ".env").write_text(_ENV + "DATA_DIR=data\n")

    lazy = "bot/engine/stepback.py"
    for name, where, more, says in (
            ("a syntax error", lazy, "\ndef broken(:\n", "SyntaxError"),
            ("a missing import in a module that is loaded late", lazy, "\nimport not_there_at_all\n",
             "not_there_at_all"),
            ("a name that is gone, imported inside a function", lazy,
             "\ndef _x():\n    from bot.config import NOT_THERE\n", "NOT_THERE"),
            ("an own error while building the bot", "bot/discord/bot.py",
             "\ndef _no(*a, **k):\n    raise ValueError('own error')\nClaudeBot.__init__ = _no\n", "own error")):
        with c.edited(where, more):
            done = c.run(c.repo)
            check(f"{name} fails", done.returncode == start_check.FAILS and says in done.stderr,
                  (done.returncode, done.stderr))
    before = tree(c.repo)
    for name, more, says in (
            ("write next to the scratch folder", f"\nopen({str(c.tmp / 'x')!r}, 'w')\n", "open"),
            ("make a folder in the real data", f"\nimport os\nos.mkdir({str(c.repo / 'data/x')!r})\n", "os.mkdir"),
            ("delete the state", f"\nimport os\nos.remove({str(c.state)!r})\n", "os.remove"),
            ("rename it", f"\nimport os\nos.rename({str(c.state)!r}, 'here')\n", "os.rename"),
            ("connect", "\nimport socket\nsocket.create_connection(('127.0.0.1', 9))\n", "socket."),
            ("listen", "\nimport socket\nsocket.socket().bind(('127.0.0.1', 0))\n", "socket.bind"),
            ("start a process", "\nimport subprocess\nsubprocess.run(['true'])\n", "subprocess")):
        with c.edited(lazy, more):
            done = c.run(c.repo)
            check(f"it cannot {name}, and that says nothing about the version",
                  done.returncode == start_check.COULD_NOT_RUN and f"does not allow {says}" in done.stderr
                  and not (c.tmp / "x").exists(), (done.returncode, done.stderr))
    check("nothing in the checkout changed by it",
          {k: v[1] for k, v in tree(c.repo).items() if k != "."}
          == {k: v[1] for k, v in before.items() if k != "."})
    done = c.run(c.repo, BOT_SCRATCH_DATA_DIR="")
    check("no scratch folder: could not run", done.returncode == start_check.COULD_NOT_RUN, done.stderr)
    config_py = (c.repo / "bot/config.py").read_text()
    with c.edited("bot/config.py", f"\nDATA_DIR = Path({str(c.repo / 'data')!r})\n"):
        done = c.run(c.repo)
        check("the data folder is not the scratch one: it stops before the state",
              done.returncode == start_check.COULD_NOT_RUN and "not the scratch folder" in done.stderr, done.stderr)
    assert config_py == (c.repo / "bot/config.py").read_text()
    done = c.run(c.kept, "--read-state", state="{ damaged")
    check("a state it cannot read is its own answer", done.returncode == start_check.STATE_UNREADABLE, done.stderr)


# --- What a restart does with the answer ---

class Bot:
    def __init__(self, store) -> None:
        self._lobby_channel_id = ARK
        self._forums = SimpleNamespace(forum_projects={
            k: ForumProject.from_dict(v)
            for k, v in store.get_platform_state("discord")["forum_projects"].items()})
        self.messenger, self.sent, self.resumed = self, [], []

    async def send_text(self, place, text, *_a, **_k):
        self.sent.append((place, text))
        return "1"

    async def dispatch_resume(self, channel_id, prompt, announce=None):
        self.resumed.append((channel_id, prompt))


class Restart:
    """A real runner and check. `_try` answers from *answers* unless it is None."""

    def __init__(self, c: Copy, answers: list | None = None, identity: str | None = HERE) -> None:
        self.c, self.answers, self.identity = c, answers, identity
        self.tried: list[Path] = []
        self.runner = ClaudeRunner(store=c.store)
        self.bot = Bot(c.store)
        self.check = restart_check.RestartCheck(c.store, self.runner, lambda: self.bot)
        self.stop, self.notes = asyncio.Event(), []
        self.runner.set_restart_check(self.check)
        self.runner.set_on_idle_reboot(
            lambda: app._execute_pending_reboots(self.runner, self.stop, self.check))
        self.runner._idle_loop = asyncio.get_running_loop()
        self.during = lambda: None
        self._patches = [
            mock.patch.object(config, "CHECKOUT_ROOT", c.repo),
            mock.patch.object(config, "STATE_FILE", c.state),
            mock.patch.object(config, "REBOOT_MSG_FILE", c.tmp / "reboot_message.json"),
            mock.patch.object(config, "REBOOT_REQUEST_DEFERRED_FILE", c.tmp / "deferred.json"),
            mock.patch.object(way_back, "identity", lambda: self.identity),
            mock.patch.object(way_back, "active", lambda: True),
            mock.patch.object(app, "_write_reboot_msg_and_relaunch", self.notes.append)]
        if answers is not None:
            self._patches.append(mock.patch.object(self.check, "_try", self._try))

    async def _try(self, code: Path):
        self.tried.append(code)
        await asyncio.sleep(0.02)
        self.during()
        return self.answers.pop(0)

    def ask(self, channel=A, prompt="check it", **how) -> None:
        self.runner.request_reboot({"channel_id": channel, "platform": "discord",
                                    "message": "new", "resume_prompt": prompt}, **how)

    async def settle(self, until=lambda: False, secs=0.4) -> None:
        with contextlib.suppress(TimeoutError):
            async with asyncio.timeout(secs):
                while not until():
                    await asyncio.sleep(0.01)

    def __enter__(self):
        for p in self._patches:
            p.start()
        return self

    def __exit__(self, *_):
        for p in self._patches:
            p.stop()
        if self.runner._drain_timer_task:
            self.runner._drain_timer_task.cancel()
        for name in ("bad", "asked", "good"):
            (self.c.repo / f"data/way-back/{name}.json").unlink(missing_ok=True)


async def the_answers(c: Copy) -> None:
    keep = {"sha": "a" * 40, "identity": "a" * 40}
    good = c.repo / "data/way-back/good.json"

    with Restart(c) as r:                       # the real process
        good.write_text(json.dumps(keep))
        r.ask()
        await r.settle(r.stop.is_set, 60)
        check("it passes: the restart goes ahead", r.stop.is_set() and len(r.notes) == 1, r.bot.sent)
        check("who asked is kept for the next start", way_back.who_asked() == [A])
        check("no scratch folder is left", not list((c.repo / "data/way-back").glob("check-*")))

    with Restart(c) as r, c.edited("bot/engine/stepback.py", "\nimport not_there_at_all\n"):
        r.ask()
        await r.settle(lambda: r.bot.resumed, 60)
        check("it fails: no restart, and new work is no longer held",
              not r.stop.is_set() and not r.notes and not r.runner.is_draining
              and not r.runner.pending_reboots() and not r.runner._reboot_executing)
        check("The Ark and the thread hear why",
              [p for p, _ in r.bot.sent] == [ARK, A]
              and all("not_there_at_all" in t and "does not start" in t for _, t in r.bot.sent), r.bot.sent)
        check("the session gets one turn with why and its own text",
              len(r.bot.resumed) == 1 and "not_there_at_all" in r.bot.resumed[0][1]
              and "> check it" in r.bot.resumed[0][1], r.bot.resumed)
        r.ask()
        await r.settle(lambda: len(r.bot.sent) == 4, 60)
        await r.settle(secs=0.05)
        check("asked again for the same version: told again, no second turn",
              len(r.bot.sent) == 4 and len(r.bot.resumed) == 1, (len(r.bot.sent), len(r.bot.resumed)))

    with Restart(c) as r:
        # The live bot holds a thread more than the saved state gives back.
        r.bot._forums.forum_projects["harbor"].threads["90000000000000013"] = object()
        r.ask()
        await r.settle(lambda: r.bot.sent, 60)
        check("lost threads fail", not r.stop.is_set() and "2 of 3 threads" in r.bot.sent[0][1], r.bot.sent)

    for name, answers, goes in (
            ("could not run", [("could not run", "no space left")], True),
            ("too long, and the last good one passes", [("timeout", ""), ("passes", "")], False),
            ("both too long", [("timeout", ""), ("timeout", "")], True)):
        with Restart(c, answers) as r:
            good.write_text(json.dumps(keep))
            r.ask()
            await r.settle(lambda: r.stop.is_set() or r.bot.sent)
            check(f"{name}: {'the restart goes ahead and says so' if goes else 'the new one hangs, no restart'}",
                  r.stop.is_set() is goes and (not goes or "could not run" in r.notes[0]["message"])
                  and (goes or "hangs" in r.bot.sent[0][1]), (r.notes, r.bot.sent))
            if "long" in name:
                check(f"{name}: the control run took the kept copy", r.tried == [c.repo, c.kept], r.tried)
    with Restart(c, [("timeout", "")]) as r:
        r.ask()
        await r.settle(r.stop.is_set)
        check("too long and no good version: goes ahead", r.stop.is_set())
    with Restart(c, [], identity=None) as r:
        r.ask()
        await r.settle(r.stop.is_set)
        check("git cannot answer: goes ahead", r.stop.is_set() and "git" in r.notes[0]["message"])
    with Restart(c, []) as r:
        (c.repo / "data/way-back/bad.json").write_text(json.dumps({"identity": HERE}))
        r.ask()
        await r.settle(r.stop.is_set)
        check("the version that is known not to start is not asked about: the old one restarts",
              r.stop.is_set() and not r.tried)

    judge = restart_check.RestartCheck._judge
    holds = {"projects": 1, "sessions": 1, "threads": 1}
    check("killed from outside is no answer, a crash is one",
          [judge(-9, b"", b"", holds)[0], judge(-15, b"", b"", holds)[0], judge(-11, b"", b"", holds)[0]]
          == ["could not run", "could not run", "fails"])
    check("more than expected is fine, silence is not",
          [judge(0, json.dumps({k: 5 for k in holds}).encode(), b"", holds)[0],
           judge(0, b"", b"", holds)[0]] == ["passes", "fails"])


async def around_it(c: Copy) -> None:
    with Restart(c, [("passes", "")]) as r:
        r.during = lambda: r.ask(B, "mine too")
        r.ask()
        await r.settle(r.stop.is_set)
        check("a request that joins during the check is in the note",
              {a["channel_id"] for a in reboot_requests.asks(r.notes[0])} == {A, B}, r.notes)
        check("one check for both", len(r.tried) == 1)

    with Restart(c, [("passes", "")]) as r:
        r.during = lambda: r.runner.begin_task("t-1")
        r.ask()
        await r.settle(secs=0.2)
        check("something starts during the check: the restart waits for it",
              not r.stop.is_set() and r.runner.pending_reboots() and not r.runner._reboot_executing
              and r.runner._drain_timer_task is not None and not r.runner._drain_timer_task.done())
        r.runner.end_task("t-1")
        await r.settle(r.stop.is_set, 5)
        check("and goes ahead after it, without a second check", r.stop.is_set() and len(r.tried) == 1, r.tried)

    with Restart(c, [("fails", "broken")]) as r:
        r.runner.begin_task("t-2")
        r.ask(force=True)
        stopped = []
        with mock.patch.object(r.runner, "force_clear_tasks", lambda: stopped.append(1)):
            await r.runner._stop_for_reboot("test")
        await r.settle(lambda: r.bot.sent)
        check("before anything is stopped: nothing is, for a version that fails",
              not stopped and not r.runner.is_stopping and "t-2" in r.runner._active_tasks
              and not r.runner.is_draining and r.bot.sent and "broken" in r.bot.sent[0][1], r.bot.sent)

    with Restart(c, [("passes", "")]) as r:
        r.runner.begin_task("t-3")
        r.ask(force=True)
        with mock.patch.object(app, "_write_reboot_msg_and_relaunch", side_effect=OSError("disk full")):
            await r.runner._stop_for_reboot("test")
            await r.settle(r.stop.is_set, 5)
        check("runs were stopped and the note fails: the restart still comes",
              r.stop.is_set() and len(r.tried) == 1)

    with Restart(c, []) as r, mock.patch.object(way_back, "active", lambda: False):
        r.ask()
        await r.settle(r.stop.is_set)
        check("without the launcher there is no check", r.stop.is_set() and not r.tried)


# --- A start that does not get ready ---

class Starting:
    """`_start_discord` and the real `on_ready`, with a client that does *start*."""

    def __init__(self, start, ready=None, launcher=True) -> None:
        self.causes: list[str] = []
        self.stop = asyncio.Event()

        class Client(StartupMixin):
            def __init__(self, **_):
                self._ready_event, self._start_failed = asyncio.Event(), asyncio.Event()
                self._lobby_channel_id, self.tries = None, 0

            def is_closed(self):
                return False

            async def start(self, _token):
                await start(self)

            async def _get_ready(self):
                self.tries += 1
                await ready(self)
                self._ready_event.set()

        self._patches = [
            mock.patch("bot.discord.bot.ClaudeBot", Client),
            mock.patch("bot.services.auth_sync.startup_auth_check", mock.AsyncMock()),
            mock.patch.object(startup, "_READY_RETRY_SECS", 0.01),
            mock.patch.object(way_back, "active", lambda: launcher),
            mock.patch.object(way_back, "outside", self.causes.append)]

    async def run(self):
        """The client, or the error that means exit 5."""
        for p in self._patches:
            p.start()
        try:
            return await asyncio.wait_for(app._start_discord(None, None, SimpleNamespace(), self.stop), 5)
        except (RuntimeError, TimeoutError) as exc:
            return exc
        finally:
            for p in self._patches:
                p.stop()


async def a_failed_start() -> None:
    async def connect(client):
        await client.on_ready()
        await asyncio.sleep(60)

    async def own_error(_client):
        raise ValueError("a fault in the code")

    async def twice_no_network(client):
        if client.tries < 3:
            raise ConnectionError("no network")

    async def fine(_client):
        pass

    s = Starting(connect, own_error)
    got = await s.run()
    check("an own error while getting ready ends the start",
          isinstance(got, RuntimeError) and not s.causes, (got, s.causes))
    s = Starting(connect, twice_no_network)
    got = await s.run()
    check("no network is tried again, and written down as outside",
          getattr(got, "tries", 0) == 3 and s.causes == ["Discord does not answer properly"] * 2, (got, s.causes))
    s = Starting(own_error)
    check("a client that crashes before it is ready ends the start", isinstance(await s.run(), RuntimeError))
    s = Starting(connect, fine)
    client = await s.run()
    check("a good start does not stop the bot", client._ready_event.is_set() and not s.stop.is_set())
    client._start_failed.set()
    await asyncio.sleep(0.01)
    check("a failure that comes later, after the 30 seconds, still does", s.stop.is_set())
    check("no platform is an exit with its own status",
          "return START_FAILED_EXIT_CODE" in (ROOT / "bot/app.py").read_text()
          and app.START_FAILED_EXIT_CODE not in (0, app.ALREADY_RUNNING_EXIT_CODE, app.STATE_UNREADABLE_EXIT_CODE))


def main() -> int:
    with tempfile.TemporaryDirectory(prefix="start-check-") as tmp:
        c = Copy(Path(tmp))
        the_process(c)
        asyncio.run(the_answers(c))
        asyncio.run(around_it(c))
        asyncio.run(a_failed_start())
    print(f"\n{len(FAILS)} check(s) failed: {FAILS}" if FAILS else "\nAll start check checks passed.")
    return 1 if FAILS else 0


if __name__ == "__main__":
    sys.exit(main())
