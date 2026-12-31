"""Harness: the page Settings of the own app, on the bot's side
(``bot/discord/app_settings.py``).

    python scripts/test_app_settings.py

The stand-ins are those of ``test_app_inbox``. No live bot, no Discord, no network.
"""

from __future__ import annotations

import _bootstrap  # noqa: F401

import asyncio
import contextlib
import shutil
import sys
import time
import traceback
from dataclasses import replace
from datetime import datetime, timedelta, timezone

import test_app_inbox as base
from test_app_closing import world
from test_app_inbox import KEY, TMP, check, new_id, patched, refused, running
from test_reboot_defer_grace import _Env, _runner

from bot import config, reboot_requests, way_back
from bot.claude.types import Instance, InstanceStatus, InstanceType
from bot.discord import app_settings, dashboard
from bot.engine import plan_usage, quiet, usage_brake, waiting
from bot.engine.plan_usage import AccountUsage
from bot.store.records import DeployState
from bot.store.state import StateStore

FAILS = base.FAILS


def used(pct: float, *, label: str = "main") -> AccountUsage:
    """Four days into the week."""
    return AccountUsage(label=label, config_dir=f"/somewhere/{label}", state="ok", week_pct=pct, fetched_at=time.time() - 60,
                        week_resets_at=datetime.now(timezone.utc) + timedelta(days=3))


async def test_usage() -> None:
    print("\nUsage")

    async def never(*_a: object, **_kw: object) -> None:
        raise AssertionError("opening the page asked Anthropic")

    async with running():
        bot, inbox, _ = world()
        with patched(plan_usage, known=lambda: [used(85), used(88, label="spare")], _http_get=never), \
                patched(config, USAGE_BRAKE_ENABLED=True):
            now = await inbox.bot_settings()
            check([u["label"] for u in now.usage] == ["main", "spare"], "every account")
            check("the week is full on" in now.usage[0]["forecast"], "with where it is going", now.usage[0])
            check("config_dir" not in now.usage[0], "and not where its folder is")
            check(now.usage_note == "From 90% nothing starts by itself any more.", "that the brake is near", now.usage_note)
            usage_brake.set_reserve(bot._store, 20)
            check((await inbox.bot_settings()).usage_note == "From 80% nothing starts by itself any more.",
                  "from what is set, not from a number of its own")
            usage_brake.set_reserve(bot._store, 0)
            check((await inbox.bot_settings()).usage_note is None, "and nothing without a brake")
        with patched(plan_usage, known=lambda: []):
            now = await inbox.bot_settings()
            check(now.usage == [] and now.usage_note is None, "no figures yet is no figures")


@contextlib.contextmanager
def restartable():  # noqa: ANN201
    """A bot with the real runner. Going down is written down and nothing more."""
    env, (runner, gone) = _Env(), _runner()
    bot, inbox, _ = world()
    bot._runner = runner
    asked, real = [], runner.request_reboot
    runner.request_reboot = lambda data, *a, **kw: (asked.append((data, a, kw)), real(data, *a, **kw))[1]
    try:
        yield bot, inbox, asked, gone
    finally:
        runner.clear_reboots()
        env.close()


async def test_restart() -> None:
    print("\nRestart when idle")
    async with running():
        with restartable() as (bot, inbox, asked, gone):
            tap, told = new_id(), []
            check((await inbox.bot_settings()).bot.restart is None, "nobody asked for one")
            with patched(waiting, notify_changed=lambda: told.append(1)):
                bot._runner.begin_task("s-1")
                await inbox.restart(tap)
            check(asked == [({"message": app_settings.RESTART_ASKED}, (), {})], "asked for with no force, and with no thread to go on in", asked)
            now = (await inbox.bot_settings()).bot
            check(not gone and now.restart.state == "put_off" and told, "with a session at work it waits", now.restart)
            check(StateStore(bot._store._file, bot._store._results_dir).get_app_send(tap), "the tap is on disk")
            check(time.time() - quiet.owner_seen(bot._store) < 5, "and the owner counts as being there")
            await inbox.restart(tap)
            check(len(asked) == 1, "the same tap once more asks for nothing")
            await inbox.restart(new_id())
            after = (await inbox.bot_settings()).bot.restart
            check(len(asked) == 2 and after == now.restart and len(reboot_requests.asks(reboot_requests.put_off(), {})) <= 2,
                  "another one joins it: one wait, with the clock it had", after)
            bot._runner.end_task("s-1")
            await asyncio.sleep(0.05)
            check(gone == ["reboot"], "and it goes once, right when nothing works any more", gone)

        with restartable() as (bot, inbox, asked, gone):
            await inbox.restart(new_id())
            await asyncio.sleep(0.05)
            check(gone == ["reboot"] and (await inbox.bot_settings()).bot.restart.state == "going", "with nothing at work it goes at once")

        with restartable() as (bot, inbox, asked, gone):
            bot._runner.begin_task("q-1")
            one = new_id()
            with patched(config, REBOOT_REQUEST_DEFERRED_FILE=TMP / "no" / "such" / "folder.json"):
                check(await refused(inbox.restart(one)) == "unavailable", "it could not be written down: that is said")
            check(bot._store.get_app_send(one) is None, "and the same tap can try again")
            await inbox.restart(one)
            check((await inbox.bot_settings()).bot.restart.state == "put_off", "which works")


async def test_the_bot_itself() -> None:
    print("\nThe version, and what a restart waits for")
    async with running():
        with restartable() as (bot, inbox, _, _):
            store = bot._store
            now = (await inbox.bot_settings()).bot
            check(now.version == dashboard.RUNNING_VERSION and now.newer is None and now.works == (), "the version that runs", now)
            check((now.longest_min, now.background_min) == (reboot_requests.longest_wait_min(), config.BACKGROUND_TIMEOUT_MAX_SECS // 60), "the limits are the bot's own")
            state = DeployState(boot_ref="a", current_ref="b", boot_version="1.4.0", current_version="1.5.0",
                                pending_changes=["Twice as fast", f"Uses {KEY}"], self_managed=True)
            store.add_repo("itself", str(TMP))
            store.set_deploy_state("itself", state)
            new = (await inbox.bot_settings()).bot.newer
            check(new.version == "1.5.0" and new.changes[0] == "Twice as fast" and KEY not in str(new), "what is merged, without a key", new)
            store.set_deploy_state("itself", replace(state, current_version="1.4.0"))
            check((await inbox.bot_settings()).bot.newer.version is None, "work without a number of its own")
            with patched(way_back, running_old=lambda: True):
                check((await inbox.bot_settings()).bot.newer is None, "nothing newer while the last good version runs: that one does not start")

            for iid, kind in (("s-7", InstanceType.SCHEDULED), ("q-8", InstanceType.QUERY)):
                inst = Instance(id=iid, name=None, instance_type=kind, prompt="A private text", status=InstanceStatus.RUNNING, repo_name="harbor", repo_path=str(TMP))
                store.update_instance(inst)
                bot._runner.begin_task(iid)
            bot._runner.begin_task("chain:gone")
            works = (await inbox.bot_settings()).bot.works
            check(sorted(works) == ["A schedule in harbor", "A session", "A session in harbor"], "everything that works has a line, and none of what it was told", works)


async def main() -> int:
    for test in [value for name, value in globals().items() if name.startswith("test_") and callable(value)]:
        try:
            await test()
        except Exception:
            traceback.print_exc()
            FAILS.append(f"{test.__name__} crashed")
    print(f"\n{'All checks passed.' if not FAILS else f'{len(FAILS)} FAILED: ' + '; '.join(FAILS)}")
    return 1 if FAILS else 0


if __name__ == "__main__":
    try:
        code = asyncio.run(main())
    finally:
        shutil.rmtree(TMP, ignore_errors=True)
    sys.exit(code)
