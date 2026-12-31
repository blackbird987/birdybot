#!/usr/bin/env python3
"""Harness for the pieces that moved out of bot/app.py's run().

- ``deploy.auto_register_deploy_configs``: a self-managed repo gets an
  approved ``self`` config, a repo with .claude/deploy.json gets an unapproved
  command config that keeps the file's ``timeout`` (the boot copy of this loop
  used to drop it, while the post-merge rescan kept it), and a repo that
  already has a config is left alone.
- ``auto_update.auto_update_loop``: a failure that repeats on every poll is
  announced once, not once per poll.
- ``boot_recovery.announce_reboot``: a boot with no reboot note says nothing.
- ``boot_recovery.resume_interrupted_chains``: chains in different threads
  resume side by side, so one long chain does not hold up the rest.
- A slow Discord start (``_wait_for_ready``): what a restart interrupted still
  resumes when Discord takes longer than a minute, a paused chain stays paused,
  and the reboot note stays on disk until its resume is dispatched.

Run: python scripts/test_boot_modules.py
Exit 0 = all pass.
"""
from __future__ import annotations

import _bootstrap  # noqa: F401  -- relaunches under .venv if deps are missing

import asyncio
import json
import sys
import tempfile
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from bot import auto_update, boot_recovery, config  # noqa: E402
from bot.engine import deploy  # noqa: E402

FAILS: list[str] = []


def check(label: str, ok: bool, detail: str = "") -> None:
    print(f"{'PASS' if ok else 'FAIL'}  {label}" + (f"  ({detail})" if detail and not ok else ""))
    if not ok:
        FAILS.append(label)


class FakeStore:
    def __init__(self, repos, states=None, configs=None):
        self._repos = repos
        self._states = states or {}
        self.configs = dict(configs or {})

    def list_repos(self):
        return dict(self._repos)

    def get_deploy_state(self, name):
        return self._states.get(name)

    def get_deploy_config(self, name):
        return self.configs.get(name)

    def set_deploy_config(self, name, cfg):
        self.configs[name] = cfg


def test_deploy_registration() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        for name in ("filed", "kept", "selfm", "bare"):
            (root / name / ".claude").mkdir(parents=True)
        cfg = {"command": "make deploy", "label": "Ship", "timeout": 900, "auto_fix": True}
        for name in ("filed", "kept"):
            (root / name / ".claude" / "deploy.json").write_text(json.dumps(cfg), encoding="utf-8")
        manual = {"method": "command", "command": "x", "source": "manual"}
        store = FakeStore(
            {n: str(root / n) for n in ("filed", "kept", "selfm", "bare")},
            states={"selfm": SimpleNamespace(self_managed=True)},
            configs={"kept": manual},
        )
        deploy.auto_register_deploy_configs(store)
        filed = store.configs.get("filed") or {}
        check("a deploy.json repo is registered unapproved from the file",
              filed.get("command") == "make deploy" and filed.get("approved") is False
              and filed.get("source") == "file" and filed.get("auto_fix") is True, str(filed))
        check("the file's timeout survives boot registration", filed.get("timeout") == 900, str(filed))
        check("an existing config is left alone", store.configs["kept"] is manual)
        selfm = store.configs.get("selfm") or {}
        check("a self-managed repo gets an approved self config",
              selfm.get("method") == "self" and selfm.get("approved") is True, str(selfm))
        check("a repo with nothing to register gets nothing", "bare" not in store.configs)


def test_auto_update_dedup() -> None:
    sent: list[str] = []

    class Notifier:
        async def broadcast(self, text, **_):
            sent.append(text)

    class Runner:
        _store = None

        def _get_repo_lock(self, _path):
            return asyncio.Lock()

    calls = {"n": 0}

    async def failing_git(*args, timeout):
        calls["n"] += 1
        return SimpleNamespace(returncode=1, stderr="no network", stdout="")

    async def go() -> None:
        stop = asyncio.Event()
        task = asyncio.create_task(auto_update.auto_update_loop(stop, Runner(), Notifier()))
        while calls["n"] < 4:
            await asyncio.sleep(0.01)
        stop.set()
        await asyncio.wait_for(task, 2)

    saved = (auto_update._git, auto_update._detect_update_branch, config.AUTO_UPDATE_INTERVAL_SECS)
    auto_update._git = failing_git
    auto_update._detect_update_branch = lambda: "master"
    config.AUTO_UPDATE_INTERVAL_SECS = 0.01
    try:
        asyncio.run(go())
    finally:
        auto_update._git, auto_update._detect_update_branch, config.AUTO_UPDATE_INTERVAL_SECS = saved
    check("a fetch failing on every poll is announced once",
          calls["n"] >= 4 and len(sent) == 1 and "fetch failed" in sent[0], f"{calls['n']} polls, {sent}")


def test_announce_without_note() -> None:
    sent: list[str] = []

    class Notifier:
        _messengers = [object()]

        async def broadcast(self, text, **_):
            sent.append(text)

    saved = config.REBOOT_MSG_FILE
    with tempfile.TemporaryDirectory() as tmp:
        config.REBOOT_MSG_FILE = Path(tmp) / "reboot_message.json"
        try:
            asyncio.run(boot_recovery.announce_reboot(Notifier(), None))
            check("no reboot note, no announcement", sent == [], str(sent))
            config.REBOOT_MSG_FILE.write_text(json.dumps({"message": "applied a fix"}), encoding="utf-8")
            asyncio.run(boot_recovery.announce_reboot(Notifier(), None))
            check("a reboot note is announced with its reason and then removed",
                  len(sent) == 1 and "applied a fix" in sent[0] and not config.REBOOT_MSG_FILE.exists(),
                  str(sent))
        finally:
            config.REBOOT_MSG_FILE = saved


def test_chains_resume_in_parallel() -> None:
    from unittest import mock

    from bot.claude.types import Instance, InstanceStatus, InstanceType
    from bot.engine import chain_runner
    from bot.store.state import StateStore

    started: list[str] = []
    finished: list[str] = []
    after_turn: list[str] = []

    class FakeMessenger:
        async def send_text(self, *a, **k):
            return "m"

    class FakeBot:
        def __init__(self, store) -> None:
            self.store = store
            self._forums = SimpleNamespace(
                session_to_thread=lambda sid: (f"thread-{sid}", object()),
                attach_session_callbacks=lambda *a, **k: None,
            )

        async def _wait_for_ready(self, _why):
            return None

        def _ctx(self, thread_id, session_id=None, thread_info=None):
            return SimpleNamespace(
                messenger=FakeMessenger(), channel_id=thread_id, store=self.store)

        async def _after_turn(self, ctx, thread_id, dashboard=True):
            after_turn.append(thread_id)

    async def scenario() -> None:
        b_started = asyncio.Event()

        async def fake_chain(ctx, source_id, msg, steps, session_id, **kw):
            started.append(session_id)
            if session_id == "sess-a":
                # A only finishes once B has started: run one after another,
                # this would wait forever.
                await b_started.wait()
            else:
                b_started.set()
            finished.append(session_id)

        real_sleep = asyncio.sleep

        async def no_sleep(delay, *a, **k):
            await real_sleep(0)

        with tempfile.TemporaryDirectory() as tmp, \
                mock.patch.object(chain_runner, "_run_autopilot_chain", fake_chain), \
                mock.patch.object(boot_recovery.asyncio, "sleep", no_sleep):
            store = StateStore(Path(tmp) / "state.json", Path(tmp) / "results")
            for sid in ("sess-a", "sess-b"):
                store.set_autopilot_chain(sid, ["build", "verify"])
                store.update_instance(Instance(
                    id=f"q-{sid}", name=None, instance_type=InstanceType.QUERY,
                    prompt="x", repo_name="r", repo_path=tmp,
                    status=InstanceStatus.COMPLETED, session_id=sid,
                ))
            await asyncio.wait_for(
                boot_recovery.resume_interrupted_chains(
                    store, FakeBot(store), set(), started=lambda: under_way.append(list(finished))), 5,
            )

    under_way: list = []
    try:
        asyncio.run(scenario())
        timed_out = False
    except asyncio.TimeoutError:
        timed_out = True
    check("a chain blocked on another thread's chain does not hold it up",
          not timed_out and sorted(finished) == ["sess-a", "sess-b"],
          f"timed out={timed_out}, started={started}, finished={finished}")
    check("and it says once that all are on their way, before any of them ended", under_way == [[]], str(under_way))
    check("each resumed chain gets its after-turn",
          sorted(after_turn) == ["thread-sess-a", "thread-sess-b"], str(after_turn))


class _Clock:
    """Seconds that pass only when told to, for everything that sleeps."""

    def __init__(self) -> None:
        self.now = 0.0
        self._real_sleep = asyncio.sleep

    async def sleep(self, delay, *_a, **_k):
        target = self.now + delay
        await self._real_sleep(0)
        while self.now < target:
            await self._real_sleep(0)

    async def run_to(self, second: float) -> None:
        while self.now < second:
            self.now += 1
            for _ in range(5):
                await self._real_sleep(0)


class _Notifier:
    def __init__(self) -> None:
        self._messengers = [object()]
        self.sent: list[str] = []

    async def broadcast(self, text, **_):
        self.sent.append(text)


def _slow_bot(store=None):
    """The real wait and the real resume, on a bot whose Discord is not up yet."""
    from bot.discord.thread_ctx import ThreadContextMixin

    class SlowBot(ThreadContextMixin):
        def __init__(self) -> None:
            self._ready_event = asyncio.Event()
            self._forums = SimpleNamespace(
                forum_projects={},
                session_to_thread=lambda sid: (f"thread-{sid}", object()),
                attach_session_callbacks=lambda *a, **k: None,
            )
            self.replayed: list[tuple[str, str]] = []

        def become_ready(self) -> None:
            self._forums.forum_projects = {"r": object()}
            self._ready_event.set()

        def _ctx(self, thread_id, session_id=None, thread_info=None):
            async def send_text(*_a, **_k):
                return "m"
            return SimpleNamespace(
                messenger=SimpleNamespace(send_text=send_text), channel_id=thread_id,
                store=store)

        async def _after_turn(self, ctx, thread_id, dashboard=True):
            return None

        async def _replay_to_thread(self, channel_id, prompt, **_k):
            self.replayed.append((channel_id, prompt))
            return True

        async def _refresh_dashboard(self):
            return None

    return SlowBot()


NOTE = {"channel_id": "77", "platform": "discord", "message": "applied a fix",
        "resume_prompt": "check the three chains"}


async def _cancel_rest() -> None:
    rest = [t for t in asyncio.all_tasks() if t is not asyncio.current_task()]
    for t in rest:
        t.cancel()
    await asyncio.gather(*rest, return_exceptions=True)


def test_slow_start_still_resumes() -> None:
    import logging
    from unittest import mock

    from bot import autonomy
    from bot.claude.types import Instance, InstanceStatus, InstanceType
    from bot.engine import chain_runner
    from bot.store.state import StateStore

    resumed: list[str] = []
    ticks: list[float] = []
    logged: list[tuple[int, str]] = []
    state: dict = {}

    class Capture(logging.Handler):
        def emit(self, record):
            logged.append((record.levelno, record.getMessage()))

    async def fake_chain(ctx, source_id, msg, steps, session_id, **kw):
        resumed.append(session_id)

    async def scenario(tmp: Path) -> None:
        clock = _Clock()

        class LoopStore:
            def reload_if_changed(self):
                ticks.append(clock.now)
                raise asyncio.CancelledError

        store = StateStore(tmp / "state.json", tmp / "results")
        for sid in ("sess-run", "sess-paused"):
            store.set_autopilot_chain(sid, ["review", "verify"])
            store.update_instance(Instance(
                id=f"q-{sid}", name=None, instance_type=InstanceType.QUERY,
                prompt="x", repo_name="r", repo_path=str(tmp),
                status=InstanceStatus.COMPLETED, session_id=sid,
            ))
        store.set_autopilot_chain_status("sess-paused", "paused")
        config.REBOOT_MSG_FILE.write_text(json.dumps(NOTE), encoding="utf-8")
        bot = _slow_bot(store)
        with mock.patch.object(asyncio, "sleep", clock.sleep):
            await boot_recovery.announce_reboot(_Notifier(), bot)
            asyncio.create_task(boot_recovery.resume_interrupted_chains(store, bot, set()))
            asyncio.create_task(autonomy.autonomy_loop(LoopStore(), None, bot))
            await clock.run_to(95)
            state["early"] = (list(resumed), list(bot.replayed), list(ticks))
            bot.become_ready()
            await clock.run_to(200)
            state["replayed"] = list(bot.replayed)
            state["paused"] = (store.get_autopilot_chain_meta("sess-paused") or {}).get("status")
            await _cancel_rest()

    saved = config.REBOOT_MSG_FILE
    capture = Capture()
    logger = logging.getLogger("bot.discord.thread_ctx")
    old_level = logger.level
    logger.addHandler(capture)
    logger.setLevel(logging.INFO)
    with tempfile.TemporaryDirectory() as tmp, \
            mock.patch.object(chain_runner, "_run_autopilot_chain", fake_chain):
        config.REBOOT_MSG_FILE = Path(tmp) / "reboot_message.json"
        try:
            asyncio.run(asyncio.wait_for(scenario(Path(tmp)), 20))
        finally:
            config.REBOOT_MSG_FILE = saved
            logger.removeHandler(capture)
            logger.setLevel(old_level)
    check("nothing starts while Discord is not ready", state["early"] == ([], [], []), str(state["early"]))
    check("ready after 95 seconds: the running chain resumes, the paused one does not",
          resumed == ["sess-run"], str(resumed))
    check("the paused chain is still there, still paused", state["paused"] == "paused", str(state["paused"]))
    check("the post-reboot prompt still arrives, once",
          state["replayed"] == [("77", "check the three chains")], str(state["replayed"]))
    check("the merge and sweep loop still starts", len(ticks) == 1, str(ticks))
    for label in ("dispatch_resume", "resume_interrupted_chains", "autonomy_loop"):
        mine = [level for level, text in logged if text.startswith(f"{label}: ")]
        check(f"{label}: one warning at a minute, one line when it goes on",
              mine == [logging.WARNING, logging.INFO], str(logged))


def test_chain_paused_while_waiting_for_lock() -> None:
    """A limit retry does not wait for Discord, so on a slow start it can already
    hold the thread and pause the chain on the step the resume read."""
    from unittest import mock

    from bot.claude.types import Instance, InstanceStatus, InstanceType
    from bot.engine import chain_runner
    from bot.engine.cmd_state import _get_channel_lock
    from bot.store.state import StateStore

    resumed: list[str] = []

    async def fake_chain(ctx, source_id, msg, steps, session_id, **kw):
        resumed.append(session_id)

    async def scenario(tmp: Path) -> str | None:
        clock = _Clock()
        store = StateStore(tmp / "state.json", tmp / "results")
        store.set_autopilot_chain("sess-lock", ["review", "verify"])
        store.update_instance(Instance(
            id="q-lock", name=None, instance_type=InstanceType.QUERY,
            prompt="x", repo_name="r", repo_path=str(tmp),
            status=InstanceStatus.COMPLETED, session_id="sess-lock",
        ))
        bot = _slow_bot()
        bot.become_ready()
        with mock.patch.object(asyncio, "sleep", clock.sleep):
            async with _get_channel_lock("thread-sess-lock"):
                asyncio.create_task(boot_recovery.resume_interrupted_chains(store, bot, set()))
                await clock.run_to(10)
                store.set_autopilot_chain_status("sess-lock", "paused", reason="needs_input")
            await clock.run_to(20)
            await _cancel_rest()
        return (store.get_autopilot_chain_meta("sess-lock") or {}).get("status")

    with tempfile.TemporaryDirectory() as tmp, \
            mock.patch.object(chain_runner, "_run_autopilot_chain", fake_chain):
        status = asyncio.run(asyncio.wait_for(scenario(Path(tmp)), 20))
    check("a chain that paused while its resume waited for the thread stays paused",
          resumed == [] and status == "paused", f"resumed={resumed}, status={status}")


def test_reboot_note_kept_until_used() -> None:
    from unittest import mock

    seen: dict = {}

    async def first_start(note: Path) -> None:
        """Discord never comes up in this process."""
        clock = _Clock()
        bot, notifier = _slow_bot(), _Notifier()
        with mock.patch.object(asyncio, "sleep", clock.sleep):
            await boot_recovery.announce_reboot(notifier, bot)
            await clock.run_to(300)
        seen["kept"] = note.exists()
        seen["first"] = list(bot.replayed)
        # What asyncio.run does to a waiter at shutdown.
        await asyncio.wait_for(_cancel_rest(), 2)
        seen["kept_after_exit"] = note.exists()

    async def good_start(key: str) -> None:
        clock = _Clock()
        bot, notifier = _slow_bot(), _Notifier()
        bot.become_ready()
        with mock.patch.object(asyncio, "sleep", clock.sleep):
            await boot_recovery.announce_reboot(notifier, bot)
            await clock.run_to(5)
            await _cancel_rest()
        seen[key] = (list(bot.replayed), len(notifier.sent))

    async def newer_note(note: Path) -> None:
        """A reboot is ordered while the resume of the last one still waits."""
        clock = _Clock()
        bot = _slow_bot()
        with mock.patch.object(asyncio, "sleep", clock.sleep):
            await boot_recovery.announce_reboot(_Notifier(), bot)
            await clock.run_to(3)
            note.write_text(json.dumps({**NOTE, "resume_prompt": "newer"}), encoding="utf-8")
            bot.become_ready()
            await clock.run_to(10)
            await _cancel_rest()
        seen["newer"] = (list(bot.replayed), note.exists())

    saved = config.REBOOT_MSG_FILE
    with tempfile.TemporaryDirectory() as tmp:
        note = config.REBOOT_MSG_FILE = Path(tmp) / "reboot_message.json"
        try:
            note.write_text(json.dumps(NOTE), encoding="utf-8")
            asyncio.run(first_start(note))
            check("Discord never up: the reboot note stays on disk",
                  seen["kept"] and seen["kept_after_exit"] and seen["first"] == [], str(seen))
            asyncio.run(good_start("second"))
            check("the next start delivers the prompt once and removes the note",
                  seen["second"] == ([("77", "check the three chains")], 1) and not note.exists(), str(seen))
            asyncio.run(good_start("third"))
            check("a start after that says and sends nothing", seen["third"] == ([], 0), str(seen))

            note.write_text(json.dumps({**NOTE, "resume_prompt": ""}), encoding="utf-8")
            asyncio.run(good_start("empty"))
            check("a note without a prompt is announced and removed, nothing is sent",
                  seen["empty"] == ([], 1) and not note.exists(), str(seen))

            note.write_text(json.dumps(NOTE), encoding="utf-8")
            asyncio.run(newer_note(note))
            check("a newer note written meanwhile is left for the next start",
                  seen["newer"] == ([("77", "check the three chains")], True), str(seen))

            for data, with_bot in (({**NOTE, "channel_id": ""}, True),
                                   ({**NOTE, "platform": "other"}, True), (NOTE, False)):
                note.write_text(json.dumps(data), encoding="utf-8")

                async def go(with_bot=with_bot):
                    await boot_recovery.announce_reboot(_Notifier(), _slow_bot() if with_bot else None)
                asyncio.run(go())
                check("no thread to resume: the note is removed right away", not note.exists(),
                      f"{data}, bot={with_bot}")
        finally:
            config.REBOOT_MSG_FILE = saved


def main() -> int:
    test_deploy_registration()
    test_auto_update_dedup()
    test_announce_without_note()
    test_chains_resume_in_parallel()
    test_slow_start_still_resumes()
    test_chain_paused_while_waiting_for_lock()
    test_reboot_note_kept_until_used()
    print()
    print(f"{len(FAILS)} failure(s)" if FAILS else "All checks passed")
    return 1 if FAILS else 0


if __name__ == "__main__":
    sys.exit(main())
