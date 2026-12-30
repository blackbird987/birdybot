"""A restart a session asks for belongs to that session, whichever ends first.

Until December 2026 every session wrote the same file, and the first turn to end
took it: a session that asked for a restart while another one finished lost its
prompt to that other thread. With two askers the prompts of both went, glued
together, to the last. Now each run has a path of its own in its environment,
and one restart can carry a prompt per thread.

Run: python scripts/test_reboot_requests.py
"""

from __future__ import annotations

import _bootstrap  # noqa: F401  -- relaunches under .venv if deps are missing

import asyncio
import json
import os
import sys
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from _cut_off_world import World, check, run_cases  # noqa: E402

from bot import app, boot_recovery, config, reboot_requests, vault  # noqa: E402
from bot.claude.runner import ClaudeRunner  # noqa: E402
from bot.engine import lifecycle, still_to_come  # noqa: E402

A, B, C = "900000000000000001", "900000000000000002", "900000000000000003"
CASES: list = []


def case(fn):
    CASES.append(fn)
    return fn


class Desk:
    """The runner's real queue, two sessions, and what each thread was told."""

    def __init__(self) -> None:
        self.runner = ClaudeRunner()
        self.fired: list[dict] = []
        self.told: list[tuple[str, str]] = []
        self.known: dict[str, SimpleNamespace] = {}

        async def on_idle() -> None:
            self.fired.append(reboot_requests.note_of(self.runner.pending_reboots()))
        self.runner.set_on_idle_reboot(on_idle)

    async def send_text(self, channel, text, **_kw):
        self.told.append((channel, text))

    def run(self, iid: str, thread: str) -> SimpleNamespace:
        inst = SimpleNamespace(id=iid, channel_id=thread, origin_platform="discord")
        self.known[iid] = inst
        self.runner.begin_task(iid, channel_id=thread)
        return inst

    def write(self, iid: str, prompt: str, **more) -> Path:
        env: dict[str, str] = {}
        reboot_requests.apply_env(env, iid)
        path = Path(env[reboot_requests.REQUEST_VAR])
        path.write_text(json.dumps({"message": f"m {iid}", "resume_prompt": prompt, **more}))
        return path

    async def ends(self, inst) -> None:
        ctx = SimpleNamespace(
            runner=self.runner, messenger=self, platform="discord", session_id=None,
            channel_id=inst.channel_id, store=SimpleNamespace(get_instance=self.known.get))
        await lifecycle.check_reboot_request(ctx, inst)
        self.runner.end_task(inst.id)
        await asyncio.sleep(0.02)


def desk(fn):
    """A case at the desk. The world is there for its scratch folder."""
    async def run(_w: World) -> None:
        d = Desk()
        try:
            await fn(d)
        finally:
            d.runner.clear_reboots()
    run.__name__ = fn.__name__
    return case(run)


def prompts(note: dict) -> dict[str, str]:
    return {a["channel_id"]: a["resume_prompt"] for a in note["requests"]}


@desk
async def another_ends_first(d: Desk) -> None:
    a, b = d.run("q-a", A), d.run("q-b", B)
    mine = d.write("q-a", "check a")
    await d.ends(b)
    check("another session that ends first leaves the request alone",
          mine.exists() and not d.told and not d.runner.pending_reboots())
    await d.ends(a)
    check("its writer ends: the bot restarts, with the prompt for that thread",
          [prompts(n) for n in d.fired] == [{A: "check a"}], d.fired)
    check("and the file is gone", not mine.exists())


@desk
async def two_askers(d: Desk) -> None:
    a, b, c = d.run("q-a", A), d.run("q-b", B), d.run("q-c", C)
    d.write("q-a", "check a")
    d.write("q-b", "check b")
    await d.ends(a)
    check("others still run: the first waits, and is told so once", [t for t, _ in d.told] == [A], d.told)
    check("what is still to come knows its thread",
          bool(still_to_come._restart(d.runner, A)) and not still_to_come._restart(d.runner, B))
    await d.ends(b)
    check("the second joins it, and is told in its own thread", [t for t, _ in d.told] == [A, B], d.told)
    check("both threads are waited for",
          bool(still_to_come._restart(d.runner, A)) and bool(still_to_come._restart(d.runner, B)))
    await d.ends(c)
    check("one restart, and each thread keeps its own prompt",
          [prompts(n) for n in d.fired] == [{A: "check a", B: "check b"}], d.fired)
    note = d.fired[0]
    check("an older version still finds one thread and every prompt",
          note["channel_id"] == B and note["platform"] == "discord"
          and "check a" in note["resume_prompt"] and "check b" in note["resume_prompt"], note)


@desk
async def writer_is_gone(d: Desk) -> None:
    a, b = d.run("q-a", A), d.run("q-b", B)
    await d.ends(a)
    d.write("q-a", "late", channel_id=B)
    d.write("q-unknown", "whose")
    await d.ends(b)
    check("written after its end: taken at the next one, for the writer's thread",
          [prompts(n) for n in d.fired] == [{A: "late"}], d.fired)
    check("one of a run nobody knows is dropped", not list(config.REBOOT_REQUESTS_DIR.glob("*")))


@desk
async def fixed_file(d: Desk) -> None:
    config.REBOOT_REQUEST_FILE.write_text(json.dumps({"message": "x", "resume_prompt": "p"}))
    await d.ends(d.run("q-a", A))
    check("the one fixed file still works, for the thread that ends", prompts(d.fired[0]) == {A: "p"}, d.fired)
    d.runner.clear_reboots()
    d.runner._reboot_executing = False
    config.REBOOT_REQUEST_FILE.write_text(json.dumps(
        {"message": "x", "resume_prompt": "p", "channel_id": B, "platform": "discord"}))
    await d.ends(d.run("q-a2", A))
    check("and its own thread wins", prompts(d.fired[1]) == {B: "p"}, d.fired)
    d.runner.clear_reboots()
    d.runner._reboot_executing = False
    config.REBOOT_REQUEST_FILE.write_text("{ not json")
    (config.REBOOT_REQUESTS_DIR).mkdir(exist_ok=True)
    (config.REBOOT_REQUESTS_DIR / "q-a3.json").write_text('["a list"]')
    await d.ends(d.run("q-a3", A))
    check("a file that is no request restarts nothing and is removed",
          len(d.fired) == 2 and not config.REBOOT_REQUEST_FILE.exists()
          and not list(config.REBOOT_REQUESTS_DIR.glob("*")))


@desk
async def forced_takes_waiting_along(d: Desk) -> None:
    a, _b = d.run("q-a", A), d.run("q-b", B)
    d.write("q-a", "check a")
    await d.ends(a)
    d.runner.request_reboot({"message": "by hand", "channel_id": B, "platform": "discord"}, force=True)
    note = reboot_requests.note_of(d.runner.pending_reboots())
    check("a restart by hand takes the waiting one along, with its prompt",
          prompts(note) == {A: "check a", B: ""}, note)


@desk
async def joined_prompts(d: Desk) -> None:
    ask = {"channel_id": A, "platform": "discord", "message": "m", "resume_prompt": "one"}
    twice = reboot_requests.asks(ask, {**ask, "resume_prompt": "two"})
    check("one thread that asks twice gets both prompts", twice[0]["resume_prompt"] == "one\n---\ntwo", twice)
    check("and putting them together again adds nothing",
          reboot_requests.asks({"requests": twice}, ask, {"requests": twice}) == twice)
    check("nothing asked is nothing", reboot_requests.asks({}, {"blocked_at": "x"}) == []
          and reboot_requests.note_of([])["requests"] == [])


@desk
async def after_the_start(d: Desk) -> None:
    sent: list[tuple[str, str]] = []
    said: list[str] = []
    left: list[dict] = []

    class Bot:
        ready = asyncio.Event()

        async def dispatch_resume(self, channel, prompt, announce=None):
            await self.ready.wait()
            reboot_requests.drop_from_note(channel, prompt)
            sent.append((channel, prompt))
            left.append(json.loads(config.REBOOT_MSG_FILE.read_text())
                        if config.REBOOT_MSG_FILE.exists() else {})

    class Notifier:
        _messengers = [1]

        async def broadcast(self, text, **_kw):
            said.append(text)

    note = reboot_requests.note_of([
        {"channel_id": A, "platform": "discord", "message": "fix a", "resume_prompt": "check a"},
        {"message": "Auto-update"},
        {"channel_id": B, "platform": "discord", "message": "fix b", "resume_prompt": "check b"}])
    config.REBOOT_MSG_FILE.write_text(json.dumps(note))
    await boot_recovery.announce_reboot(Notifier(), Bot())
    await asyncio.sleep(0.01)
    check("every reason is said once", len(said) == 1 and "fix a; Auto-update; fix b" in said[0], said)
    check("the note stays until Discord is there", config.REBOOT_MSG_FILE.exists() and not sent)
    Bot.ready.set()
    await asyncio.sleep(0.02)
    check("each thread gets its own prompt", sorted(sent) == [(A, "check a"), (B, "check b")], sent)
    check("the note keeps who is still to come, also for an older version",
          prompts(left[0]).get(B) == "check b" and A not in prompts(left[0])
          and left[0]["channel_id"] == B and left[0]["resume_prompt"] == "check b", left)
    check("and goes with the last", not config.REBOOT_MSG_FILE.exists())

    config.REBOOT_MSG_FILE.write_text(json.dumps(reboot_requests.note_of(
        [{"channel_id": A, "platform": "discord", "resume_prompt": "not sent yet"}])))
    asked = SimpleNamespace(
        pending_reboots=lambda: [{"channel_id": B, "platform": "discord", "resume_prompt": "new"}],
        clear_reboots=lambda: None, hold_new_work=lambda planned: None)
    real, app._write_reboot_msg_and_relaunch = app._write_reboot_msg_and_relaunch, left.append
    try:
        await app._execute_pending_reboots(asked, asyncio.Event())
    finally:
        app._write_reboot_msg_and_relaunch = real
    check("a restart before a prompt went out takes it along",
          prompts(left[-1]) == {A: "not sent yet", B: "new"}, left[-1])

    older = {"channel_id": A, "platform": "discord", "message": "m", "resume_prompt": "p"}
    config.REBOOT_MSG_FILE.write_text(json.dumps(older))
    sent.clear()
    await boot_recovery.announce_reboot(Notifier(), Bot())
    await asyncio.sleep(0.02)
    check("a note of an older version works as before",
          sent == [(A, "p")] and not config.REBOOT_MSG_FILE.exists(), sent)


@case
async def a_real_run(w: World) -> None:
    """The path a session's own shell sees, and which thread the request comes from."""
    w.cli([["restart", "check it"], ["gate"], ["say", "asked"]])
    w.say(A, "restart the bot")
    await w.hanging()
    w.cli([["say", "done"]])
    other = w.say(B, "something else")
    await other
    check("another turn that ends takes nothing",
          not w.runner.pending_reboots() and not reboot_requests.put_off())
    w.open_gate()
    await w.idle()
    first, second = w.journal()
    check("each run has a file of its own",
          first["may_restart"] and second["may_restart"]
          and first["may_restart"] != second["may_restart"], (first["may_restart"], second["may_restart"]))
    note = reboot_requests.note_of(w.runner.pending_reboots())
    check("the restart goes back to the thread that asked", prompts(note) == {A: "check it"}, note)


a_real_run.threads = {A: None, B: None}


@case
async def who_gets_a_path(w: World) -> None:
    from bot.claude.types import InstanceType

    async def path_of(**fields):
        inst = w.store.create_instance(InstanceType.QUERY, "look", mode="explore")
        inst.repo_name, inst.repo_path = "proj", str(w.repo)
        for name, value in fields.items():
            setattr(inst, name, value)
        w.cli([["say", "ok"]])
        before = len(w.journal())
        result = await w.runner.run(inst)
        assert len(w.journal()) > before, result.error_message
        return w.journal()[-1]["may_restart"]

    os.environ[reboot_requests.REQUEST_VAR] = "/from/the/bot"
    try:
        check("an owner's session gets one", (await path_of(is_owner_session=True) or "").startswith(str(w.dir)))
        async def let_through(*_a, **_kw):
            return None  # guests always run confined, and this folder cannot be
        w.runner._sandbox_prepare = let_through
        check("a guest's does not, and not the one the bot itself was started with",
              await path_of(is_owner_session=False) is None)
        del w.runner._sandbox_prepare
        check("nor does a reviewer without a shell",
              await path_of(is_owner_session=True, bash_policy="none") is None)
    finally:
        del os.environ[reboot_requests.REQUEST_VAR]
    check("no stored key can take the name", vault.is_denied(reboot_requests.REQUEST_VAR))
    check("a session is told where to write", "$BOT_REBOOT_REQUEST" in config.BOT_CONTEXT_TAIL)


if __name__ == "__main__":
    sys.exit(run_cases(CASES, sys.argv[1:]))
