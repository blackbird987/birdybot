"""One tap wins: what the buttons in Discord and in the own app share.

  - a held start is run, queued or cancelled once, and the second tap is told so;
  - "now" on a parked run only moves its time;
  - a repo cannot be deployed twice at the same time, and is free again after it;
  - an approval is for the command that was shown, not for what the file says now;
  - a deploy needs no interaction: the bot posts and removes its own status.

The deploy itself is a fake here. Nothing is pushed, run or restarted.

Run: python scripts/test_taps.py
Exit 0 = all pass, exit 1 = failures.
"""

from __future__ import annotations

import _bootstrap  # noqa: F401  -- relaunches under .venv if deps are missing

import asyncio
import os
import sys
import tempfile
from functools import partial
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from bot import config, replay_queue  # noqa: E402
from bot.discord import deploy_flow, taps  # noqa: E402
from bot.engine.deploy import what_runs  # noqa: E402
from bot.store.state import StateStore  # noqa: E402

_failures: list[str] = []


def _check(actual, expected, label: str) -> None:
    if actual != expected:
        _failures.append(label)
        print(f"  FAIL: {label} - got {actual!r}, expected {expected!r}")
    else:
        print(f"  ok:   {label}")


class Channel:
    def __init__(self) -> None:
        self.said: list[str] = []
        self.deleted = 0

    async def send(self, text: str):
        self.said.append(text)

        async def edit(content: str) -> None:
            self.said.append(content)

        async def delete() -> None:
            self.deleted += 1

        return SimpleNamespace(id=9, edit=edit, delete=delete)


class Runner:
    is_draining = is_stopping = is_soft_draining = is_busy = False

    def holds(self, by_person=False):
        return self.is_draining

    def __init__(self) -> None:
        self.reboots: list[dict] = []

    def request_reboot(self, request: dict, *, force: bool) -> None:
        self.reboots.append(request)


def new_bot(deploy: dict | None = None, instance=None):
    configs = {"sample": deploy} if deploy is not None else {}

    async def nothing(*_args, **_kwargs) -> None:
        return None

    store = SimpleNamespace(
        get_deploy_config=configs.get, set_deploy_config=configs.__setitem__,
        list_repos=lambda: {"sample": "/nonexistent/sample"},
        get_deploy_state=lambda _repo: None,
        get_instance=lambda _id: instance, update_instance=lambda _inst: None,
        get_platform_state=lambda _name: {}, set_platform_state=lambda _name, _value: None,
        mark_dirty=lambda: None,
        chain_waiting_for=lambda _id: None,  # with a chain: scripts/test_limit_chains.py
    )
    store.drop_planned_retry = partial(StateStore.drop_planned_retry, store)
    return SimpleNamespace(
        _store=store, _runner=Runner(), _usage_gate_bypass={},
        _forums=SimpleNamespace(refresh_control_room=nothing), _refresh_dashboard=nothing,
        _stamp_brake_time=lambda *_a: None,
    )


async def test_held_start() -> None:
    print("held start")
    with tempfile.TemporaryDirectory() as folder, \
            mock.patch.object(config, "USAGE_QUEUE_FILE", Path(folder) / "queue.json"):
        def put(qid: str) -> None:
            entry = {
                "qid": qid, "channel_id": "90000000", "prompt": "carry on",
                "type": "text", "status": "pending", "source": "text",
            }
            replay_queue.write_queue([*replay_queue.read_queue(), entry])
        bot = new_bot()
        put("a")
        first, second = (taps.held_start(bot, "usage_run", "a") for _ in range(2))
        _check((first.state, second.state), ("done", "stale"), "Run now twice starts once")
        _check("90000000" in bot._usage_gate_bypass, True, "and counts as a yes for this thread")
        put("b")
        _check(taps.held_start(bot, "usage_queue", "b").state, "done", "After the limit keeps it")
        _check(replay_queue.read_queue()[0]["status"], "queued", "as queued")
        _check(taps.held_start(bot, "usage_cancel", "b").state, "done", "Cancel takes it out")
        _check(taps.held_start(bot, "usage_run", "b").state, "stale", "and then it cannot be run")


def test_parked_run() -> None:
    print("parked run")
    inst = SimpleNamespace(id="q-1", cooldown_retry_at="2099-01-01T00:00:00+00:00",
                           cooldown_channel_id="90000000", unattended=True)
    bot = new_bot(instance=inst)
    _check(taps.parked_run(bot, "q-1", start=True).state, "done", "now is taken")
    _check(inst.cooldown_retry_at < "2099", True, "its time is now")
    _check(inst.unattended, False, "the brake is not about it any more")
    _check(taps.parked_run(bot, "q-1", start=False).state, "done", "it can still be cancelled")
    _check(taps.parked_run(bot, "q-1", start=True).state, "stale", "and then not be started")


async def test_approve() -> None:
    print("approve")
    with mock.patch.object(deploy_flow.sandbox, "is_sandboxed", lambda *_a: False):
        settings = {"command": "true", "approved": False}
        bot = new_bot(settings)
        shown = what_runs(settings, "/nonexistent/sample")
        _check((await deploy_flow.approve_deploy(bot, "sample", shown=("false", shown[1]))).state, "stale",
               "another command than the one shown is not approved")
        _check((await deploy_flow.approve_deploy(bot, "sample", shown=("true", "/nonexistent"))).state, "stale",
               "nor the same one in another folder")
        _check(settings["approved"], False, "and nothing changed")
        _check((await deploy_flow.approve_deploy(bot, "sample", shown=shown)).state, "done",
               "the shown one is")
        _check(settings["approved"], True, "and it is stored")
        _check((await deploy_flow.approve_deploy(bot, "other")).state, "stale", "no config, no approval")


async def test_deploy_once() -> None:
    print("deploy")
    going, ran = asyncio.Event(), []

    async def fake(_bot, repo, _config, status_callback=None):
        ran.append(repo)
        await status_callback("Deploying…")
        await going.wait()
        return True, "fine", ""

    with mock.patch.object(deploy_flow, "execute_deploy", fake):
        bot, room = new_bot({"command": "true"}), Channel()
        _check(deploy_flow.start_deploy(bot, "sample", room, "9").state, "refused", "not before approval")
        bot = new_bot({"command": "true", "approved": True})
        for other in (("false", "/nonexistent/sample"), ("true", "/nonexistent")):
            _check(deploy_flow.start_deploy(bot, "sample", room, "9", shown=other).state, "stale", "not another command or folder than the one shown")
        _check((deploy_flow.deploying(), ran), (frozenset(), []), "and nothing is claimed or run")
        first = deploy_flow.start_deploy(bot, "sample", room, "9", shown=("true", "/nonexistent/sample"))
        _check(deploy_flow.deploying(), {"sample"}, "claimed before anything runs")
        _check(deploy_flow.start_deploy(bot, "sample", room, "9").state, "stale", "a second tap is too late")
        running = asyncio.create_task(first.after())
        await asyncio.sleep(0)
        going.set()
        await running
        _check(ran, ["sample"], "deployed once")
        _check(room.said[0], "Pushing to origin…", "the bot posts the status itself")
        _check(room.deleted, 1, "and removes it")
        _check(deploy_flow.deploying(), frozenset(), "the repo is free again")

    async def breaks(*_args, **_kwargs):
        raise RuntimeError("broken")

    with mock.patch.object(deploy_flow, "execute_deploy", breaks):
        tap = deploy_flow.start_deploy(bot, "sample", Channel(), "9")
        try:
            await tap.after()
        except RuntimeError:
            pass
        _check(deploy_flow.deploying(), frozenset(), "also when the deploy breaks")


async def test_deploy_self() -> None:
    print("the bot itself")
    bot = new_bot({"method": "self", "approved": True})
    tap = deploy_flow.start_deploy(bot, "sample", Channel(), "9")
    _check((tap.state, tap.text), ("done", "Reboot initiated."), "a restart is asked for")
    await tap.after()
    _check([r["channel_id"] for r in bot._runner.reboots], ["9"], "once, with the room to report in")
    bot._runner.is_draining = True
    _check(deploy_flow.start_deploy(bot, "sample", Channel(), "9").state, "stale", "not while one is on its way")
    bot._runner.is_soft_draining = True
    again = deploy_flow.start_deploy(bot, "sample", Channel(), "9")
    _check(again.state, "done", "a restart that waits can be forced")
    await again.after()


async def main() -> int:
    await test_held_start()
    test_parked_run()
    await test_approve()
    await test_deploy_once()
    await test_deploy_self()
    await asyncio.sleep(0)
    print(f"\n{len(_failures)} failure(s)" if _failures else "\nAll pass.")
    return 1 if _failures else 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
