#!/usr/bin/env python3
"""Harness for the way back: `scripts/way_back.py` and `bot/way_back.py`.

A version that crashes, hangs or cannot read the state ends with the last good one
up; a late disk, a second copy, no network, a planned stop and a power cut do not.
Runs the command lines of the unit file against a scratch checkout with a stand-in
for systemd (`_unit_world.py`). docs/design/way-back.md

    python scripts/test_way_back.py
"""

import _bootstrap  # noqa: F401  -- relaunches under .venv if deps are missing

import asyncio
import contextlib
import json
import os
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from _unit_world import STATE, Checkout, Systemd, git, python_in  # noqa: E402
from bot import boot_recovery, config, reboot_requests, way_back  # noqa: E402

FAILS: list[str] = []
THREAD = "90000000000000011"
ARK = "90000000000000001"


def check(label: str, ok: bool, detail: object = "") -> None:
    print(f"{'PASS' if ok else 'FAIL'}  {label}" + (f"  ({detail})" if not ok else ""))
    if not ok:
        FAILS.append(label)


@contextlib.contextmanager
def world():
    with tempfile.TemporaryDirectory(prefix="way-back-") as tmp:
        c = Checkout(Path(tmp))
        s = Systemd(c)
        try:
            yield c, s
        finally:
            s.close()


def after_a_good_one(c: Checkout, does: str, reads=(1,), good_reads=(1,)) -> tuple[str, str]:
    c.version("well", good_reads)
    good = c.keep_as_good()
    return good, c.version(does, reads)


def ran(c: Checkout) -> list[str]:
    """Per start: "main" or "old", whichever code really ran."""
    return ["main" if s["code"] == str(c.repo) else "old" for s in c.starts()]


def goes_back() -> None:
    for name, does, how in (
            ("crashes", "crash", "exited 1"), ("is killed", "kill", "killed KILL"),
            ("exits with 0 on its own", "exit 0", "exited 0"),
            ("hangs, loop dead", "loop-dead", "dumped ABRT"),
            ("hangs, never ready", "never-ready", "dumped ABRT")):
        with world() as (c, s):
            good, bad = after_a_good_one(c, does)
            (c.repo / "TODO.md").write_text("an edit nobody committed\n")
            before = git(c.repo, "status", "--porcelain"), git(c.repo, "rev-parse", "HEAD")
            ends = [s.run() for _ in range(3)]
            up = s.run(until_up=0.5)
            check(f"{name}: three failed starts, then the old one is up",
                  ends == [how] * 3 and up == "up" and ran(c) == ["main"] * 3 + ["old"],
                  (ends, up, ran(c)))
            last = c.starts()[-1]
            check(f"{name}: the old code, in the checkout's folder",
                  last["code"] == str(c.records / good) and last["cwd"] == str(c.repo)
                  and last["does"] == ["well"], last)
            check(f"{name}: the state is whole and the checkout untouched",
                  json.loads((c.data / "state.json").read_text()) == STATE
                  and before == (git(c.repo, "status", "--porcelain"),
                                 git(c.repo, "rev-parse", "HEAD")))
            notice = c.read("notice")
            aside = Path(notice.get("aside", "/nowhere")) / "state.json"
            check(f"{name}: it is written down, with a copy of the state",
                  notice.get("identity") == bad and notice.get("times") == 3
                  and notice.get("state") == "kept" and json.loads(aside.read_text()) == STATE, notice)
            check(f"{name}: the pid systemd started is the bot", last["pid"] == s.process.pid)


def state_not_readable() -> None:
    with world() as (c, s):
        after_a_good_one(c, "well", reads=(7,))
        first, up = s.run(), s.run(until_up=0.4)
        check("cannot read the state: back at once, with the same state",
              (first, up) == ("exited 4", "up") and ran(c) == ["main", "old"]
              and json.loads((c.data / "state.json").read_text()) == STATE, (first, up))
    with world() as (c, s):
        after_a_good_one(c, "well", reads=(1,))
        c.state("{ damaged")
        (c.repo / "bot/__main__.py").write_text(
            (c.repo / "bot/__main__.py").read_text().replace(
                'if json.loads((data / "state.json").read_text())["form"] not in READS:', "if True:"))
        git(c.repo, "commit", "-qam", "x")
        for _ in range(5):
            s.run()
        check("a state nobody can read: never back, keeps trying",
              ran(c) == ["main"] * 5 and not c.read("bad")
              and (c.data / "state.json").read_text() == "{ damaged", ran(c))
    with world() as (c, s):
        after_a_good_one(c, "newform crash", reads=(1, 2))
        # What the good version put aside before the restart.
        c.write("state-before", {**STATE, "note": "before the restart"})
        c.state({"note": "newer", "form": 2})
        for _ in range(3):
            s.run()
        up = s.run(until_up=0.4)
        notice = c.read("notice")
        check("the new version changed the form of the state: the copy from before it",
              up == "up" and json.loads((c.data / "state.json").read_text())["note"] == "before the restart"
              and notice["state"] == "before", (up, notice))
        check("and the newer state is kept",
              json.loads((Path(notice["aside"]) / "state.json").read_text())["form"] == 2)


def does_not_go_back() -> None:
    with world() as (c, s):
        after_a_good_one(c, "well")
        for _ in range(5):
            s.late_disk()
        check("a late disk is no failed start", not c.read("failures") and not c.read("bad"))
        s.run(until_up=0.3)
        s.stop()
        for _ in range(5):
            s.late_disk()
        check("also after a run of the bot", not c.read("failures"), c.read("failures"))
    with tempfile.TemporaryDirectory() as tmp:
        gone = Path(tmp) / "not mounted"
        subprocess.run(["/usr/bin/python3", "-I", str(ROOT / "scripts/way_back.py"), "stopped", str(gone)],
                       check=True)
        check("nothing is made where the disk will be mounted", not gone.exists())
    for name, does in (("exit 3, another copy runs", "exit 3"), ("no network", "offline")):
        with world() as (c, s):
            after_a_good_one(c, does)
            for _ in range(5):
                s.run()
            check(f"{name}: never back", ran(c) == ["main"] * 5 and not c.read("failures"), ran(c))
    with world() as (c, s):
        after_a_good_one(c, "well")
        for _ in range(5):
            s.run(until_up=0.2)
            s.stop()
        check("planned restarts before it was good: never back",
              ran(c) == ["main"] * 5 and not c.read("failures"), c.read("failures"))
        c.version("crash")
        s.run(), s.run()
        s.start()
        s.process.wait()        # the power goes: no ExecStopPost
        c.write("attempt", {**c.read("attempt"), "boot": "another"})
        s.stop_post("success")
        check("a power cut does not count", c.read("failures")["count"] == 2)
        s.run()
        check("and does not forget what was counted", c.read("failures")["count"] == 3)
    with world() as (c, s):
        c.version("crash")
        for _ in range(5):
            s.run()
        check("no good version yet: the checkout, for ever", ran(c) == ["main"] * 5)
        c.keep_as_good()
        for _ in range(5):
            s.run()
        check("a version that was good is never replaced by itself", ran(c) == ["main"] * 10)
    with world() as (c, s):
        after_a_good_one(c, "crash")
        s.run(), s.run()
        (c.repo / "TODO.md").write_text("an edit\n")
        s.run()
        check("an edit outside the code is not another version", c.read("failures")["count"] == 3)
        (c.repo / "bot/__init__.py").write_text("# edited\n")
        s.run()
        check("an edit in the code is one", ran(c)[-1] == "main" and c.read("failures")["count"] == 1)


def after_going_back() -> None:
    with world() as (c, s):
        after_a_good_one(c, "crash")
        for _ in range(3):
            s.run()
        for _ in range(4):
            s.run(until_up=0.2)
            s.process.kill()
            s.process.wait()
            s.ended("signal")
        check("a crash of the old copy starts the old copy", ran(c)[3:] == ["old"] * 4, ran(c))
        s.run(until_up=0.2)
        c.version("well too")
        s.process.kill()
        s.process.wait()
        s.ended("signal")
        s.run(until_up=0.2)
        check("also when another version is there by then", ran(c)[-1] == "old")
        s.stop()
        s.run(until_up=0.2)
        check("a planned restart starts the repaired version",
              ran(c)[-1] == "main" and not c.read("bad") and not c.read("failures"), ran(c))
    with world() as (c, s):
        after_a_good_one(c, "crash")
        for _ in range(3):
            s.run()
        s.run(until_up=0.2)
        s.stop()
        s.run(until_up=0.2)
        check("a planned restart without a repair stays on the old one", ran(c)[-1] == "old")
        s.stop()
        check("status shows it", "last good version" in c.by_hand("status"))
        c.by_hand("forget")
        s.run()
        check("forget tries the checkout again", ran(c)[-1] == "main")


def launcher_in_trouble() -> None:
    with world() as (c, s):
        after_a_good_one(c, "well")
        c.records.joinpath("good.json").unlink()
        real = c.launcher.read_text()
        for name, text in (
                ("an error in it", real.replace("def choose(repo, here):", "def choose(repo, here):\n    raise OSError('x')")),
                ("it does not compile", "def broken(:\n"), ("it is empty", ""), ("it is gone", None)):
            if text is None:
                c.launcher.unlink()
            else:
                c.launcher.write_text(text)
            count = len(c.starts())
            up = s.run(until_up=0.3) if name == "an error in it" else None
            if up is None:
                # Without records the stand-in bot cannot write its own mark: kill it.
                up = s.run(until_up=0.3)
                s.process.kill()
                s.process.wait()
            else:
                s.stop()
            check(f"{name}: the checkout starts as before",
                  up == "up" and len(c.starts()) == count + 1 and ran(c)[-1] == "main", (up, ran(c)))
        c.launcher.write_text(real)
        c.write("good", {})
        (c.records / "bad.json").write_text("{ damaged")
        check("a damaged record is none", s.run(until_up=0.2) == "up" and ran(c)[-1] == "main")


# --- The bot's half ---

@contextlib.contextmanager
def as_the_bot(c: Checkout, **fields):
    """This process, as if the launcher had started it in *c*."""
    sha = git(c.repo, "rev-parse", "HEAD")
    c.write("attempt", {"identity": sha, "sha": sha, "copy": "main", "open": True,
                        "pid": os.getpid(), "boot": way_back.launcher.boot_id(),
                        "phase": "started", "planned": False, "outside": "", **fields})
    with mock.patch.object(config, "CHECKOUT_ROOT", c.repo), \
            mock.patch.object(config, "REBOOT_MSG_FILE", c.data / "reboot_message.json"), \
            mock.patch.object(way_back, "_attempt", None):
        yield


def becomes_good() -> None:
    async def follow(ready, connected, secs=0.3):
        with mock.patch.object(way_back, "GOOD_AFTER_SECS", 0.1), \
                mock.patch.object(way_back, "_POLL_SECS", 0.01):
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(way_back.watch(ready, connected), secs)

    with world() as (c, _s):
        c.version("well")
        older = c.keep_as_good()
        sha = c.version("well two")
        with as_the_bot(c):
            asyncio.run(follow(lambda: False, lambda: True))
            check("not ready: not good", c.read("good")["sha"] == older)
            asyncio.run(follow(lambda: True, lambda: False))
            check("not connected: not good",
                  c.read("good")["sha"] == older and c.read("attempt")["phase"] == "ready")
            way_back.copy_state(c.data / "state.json")
            check("a version that is not good leaves the copy of the state alone",
                  not (c.records / "state-before.json").exists())
            asyncio.run(follow(lambda: True, lambda: True, 10))
            check("ten good minutes: a copy is kept, the older one goes",
                  c.read("good")["sha"] == sha and (c.records / sha / "bot/__main__.py").exists()
                  and not (c.records / older).exists() and way_back.is_good())
            check("with the packages it ran with", c.read("good")["packages"].get("discord.py"))
            way_back.copy_state(c.data / "state.json")
            check("a good version puts the state aside",
                  json.loads((c.records / "state-before.json").read_text()) == STATE)
            way_back.planned_stop()
            check("a planned stop is written down", c.read("attempt")["planned"] is True)
        c.records.joinpath("good.json").unlink()
        (c.repo / "bot/__init__.py").write_text("# edited\n")
        c.write("failures", {"identity": sha + "+abc", "count": 2})
        with as_the_bot(c, identity=sha + "+abc"):
            asyncio.run(follow(lambda: False, lambda: True))
            check("a start that is not ready keeps the count", c.read("failures")["count"] == 2)
            asyncio.run(follow(lambda: True, lambda: True, 5))
            check("a version with uncommitted code is never kept", not c.read("good"))
            check("but ten good minutes end its row of failed starts", not c.read("failures"))
        with as_the_bot(c, pid=1):
            check("without the launcher nothing is written",
                  not way_back.active() and way_back.planned_stop() is None
                  and c.read("attempt")["planned"] is False)


class Bot:
    """Discord, as far as the messages of a start need it."""

    def __init__(self, gone=()) -> None:
        self._lobby_channel_id = ARK
        self.messenger = self
        self.sent, self.resumed, self.gone = [], [], set(gone)
        self.state = {}
        self._store = self      # the notices of the app keep themselves in it

    def get_platform_state(self, _platform):
        return dict(self.state)

    def set_platform_state(self, _platform, state, **_k):
        self.state = state

    async def send_text(self, place, text, *_a, **_k):
        if place in self.gone:
            raise OSError("not there")
        self.sent.append((place, text))
        return "1"

    async def dispatch_resume(self, channel_id, prompt, announce=None):
        reboot_requests.drop_from_note(channel_id, prompt)
        self.resumed.append((channel_id, prompt))


class Notifier:
    _messengers = [object()]

    def __init__(self) -> None:
        self.said = []

    async def broadcast(self, text, **_k):
        self.said.append(text)
        return 1


def telling() -> None:
    bad = {"identity": "b" * 40, "good": "a" * 40, "why": "failed", "times": 3, "state": "kept",
           "aside": "/x/aside-1", "lines": ["Traceback", "DISCORD_BOT_TOKEN=" + "Zq9" * 20]}

    async def go(c: Checkout) -> None:
        c.write("notice", bad)
        c.write("bad", bad)
        c.write("asked", {"channels": [THREAD, "90000000000000012"]})
        c.write("good", {"identity": "a" * 40, "sha": "a" * 40, "packages": {**way_back.package_versions(), "left-pad": "1.0"}})
        bot = Bot(gone={ARK})
        await boot_recovery.post_way_back_notice(bot)
        check("no connection yet: the notice stays", not bot.sent and c.read("notice"))
        bot.gone = {"90000000000000012"}
        await asyncio.gather(*(boot_recovery.post_way_back_notice(bot) for _ in range(3)))
        await boot_recovery.post_way_back_notice(bot)
        check("The Ark and who asked hear it once",
              [p for p, _ in bot.sent] == [ARK, THREAD] and not c.read("notice"), bot.sent)
        text = bot.sent[0][1]
        check("which version, what runs, why, the state and the packages",
              all(part in text for part in ("bbbbbbbbbbbb", "aaaaaaaaaaaa", "Traceback", "aside-1", "left-pad"))
              and "Zq9" not in text and "Repair it there" in text and len(text) < 2000, text)

        note = reboot_requests.note_of([
            {"channel_id": THREAD, "platform": "discord", "message": "new", "resume_prompt": "check it\nlive"}])
        config.REBOOT_MSG_FILE.write_text(json.dumps(note))
        notifier = Notifier()
        await boot_recovery.announce_reboot(notifier, bot)
        await asyncio.sleep(0.05)
        check("no \"back online\" as if the new version ran",
              "last good version" in notifier.said[0] and "does not start" in notifier.said[0], notifier.said)
        prompt = bot.resumed[0][1]
        check("the session gets the news, its own prompt only as a quote",
              prompt.startswith(boot_recovery._NEWS) and "> check it\n> live" in prompt
              and "Zq9" not in prompt, prompt)
        check("and the note is gone with it", not config.REBOOT_MSG_FILE.exists())
        again = boot_recovery._news_instead(reboot_requests.note_of(
            [{"channel_id": THREAD, "platform": "discord", "resume_prompt": prompt}]))
        check("news is not wrapped in news", again["resume_prompt"] == prompt)

    with world() as (c, _s):
        c.version("well")
        with as_the_bot(c, copy="old"):
            asyncio.run(go(c))
    check("the state from before: said so", "from before the restart" in
          boot_recovery.way_back_text({**bad, "state": "before"}, []))
    late = boot_recovery.way_back_text({**bad, "lines": ["a ``` b ```` c"]}, [], over=True)
    check("told after the repair: it says that it is over",
          "That is over" in late and "Repair it there" not in late, late)
    check("nothing in the output closes the code block", late.count("```") == 2, late)


# --- The real code from a copy ---

_ASK = """
import json, os
from bot import auto_update, config, way_back
from bot.app_server import builds
from bot.claude import sandbox
from bot.claude.runner import worktrees
print(json.dumps({"code": config.__file__, "root": str(config.CHECKOUT_ROOT),
    "data": str(config.DATA_DIR.resolve()), "guild": config.DISCORD_GUILD_ID,
    "builds": str(builds.ROOT), "hooks": [str(m._HOOKS_DIR) for m in (worktrees, sandbox)]}))
"""


def the_real_code() -> None:
    with tempfile.TemporaryDirectory(prefix="way-back-") as tmp:
        repo = Path(tmp) / "checkout"
        repo.mkdir()
        python_in(repo)
        subprocess.run(["cp", "-r", str(ROOT / "bot"), str(ROOT / "scripts"),
                        str(ROOT / "pyproject.toml"), str(repo)], check=True)
        kept = repo / "data/way-back" / ("a" * 40)
        kept.mkdir(parents=True)
        subprocess.run(["cp", "-r", str(ROOT / "bot"), str(ROOT / "scripts"), str(kept)], check=True)
        for data_dir in ("DATA_DIR=data", ""):
            (repo / ".env").write_text(
                f"DISCORD_BOT_TOKEN=x\nDISCORD_GUILD_ID=90000000000000005\n"
                f"DISCORD_LOBBY_CHANNEL_ID={ARK}\nDISCORD_USER_ID=90000000000000003\n{data_dir}\n")
            env = {k: v for k, v in os.environ.items()
                   if not k.startswith(("DISCORD_", "DATA_DIR", "BOT_"))}
            done = subprocess.run([sys.executable, "-P", "-c", _ASK], cwd=repo, capture_output=True,
                                  text=True, env={**env, "PYTHONPATH": str(kept)})
            said = json.loads(done.stdout or "{}")
            check(f"the copy runs its own code on the real folder ({data_dir or 'no DATA_DIR'})",
                  said.get("code") == str(kept / "bot/config.py") and said["root"] == str(repo)
                  and said["data"] == str(repo / "data") and said["guild"] == 90000000000000005
                  and said["builds"] == str(repo), said or done.stderr[-600:])
            check("hooks it writes into worktrees are the checkout's",
                  said.get("hooks") == [str(repo / "bot/claude/hooks")] * 2, said.get("hooks"))
        # `python -m bot` as the launcher starts it, with run() held back.
        done = subprocess.run(
            [sys.executable, "-P", "-c",
             "import os, runpy, bot.app\n"
             "async def run():\n print(repr(os.environ.get('PYTHONPATH')), bot.app.__file__)\n"
             "bot.app.run = run\nrunpy.run_module('bot', run_name='__main__')"],
            cwd=repo, capture_output=True, text=True, env={**env, "PYTHONPATH": str(kept)})
        check("sessions do not inherit PYTHONPATH",
              done.stdout.startswith("None ") and str(kept) in done.stdout, (done.stdout, done.stderr[-400:]))
        scratch = Path(tmp) / "scratch"
        scratch.mkdir()
        done = subprocess.run([sys.executable, "-m", "bot"], cwd=repo, capture_output=True, text=True,
                              timeout=60, env={**env, "BOT_SCRATCH_DATA_DIR": str(scratch)})
        check("a bot with the scratch folder set refuses to start",
              done.returncode == 1 and "BOT_SCRATCH_DATA_DIR is set" in done.stderr, done.stderr[-400:])


def main() -> int:
    for case in (goes_back, state_not_readable, does_not_go_back, after_going_back,
                 launcher_in_trouble, becomes_good, telling, the_real_code):
        print(f"-- {case.__name__}")
        case()
    print(f"\n{len(FAILS)} check(s) failed: {FAILS}" if FAILS else "\nAll way back checks passed.")
    return 1 if FAILS else 0


if __name__ == "__main__":
    sys.exit(main())
