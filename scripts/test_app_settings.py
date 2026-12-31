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
from bot.app_server.bot_settings import Times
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


async def test_quiet_hours() -> None:
    print("\nQuiet hours")
    async with running():
        bot, inbox, _ = world()
        store = bot._store
        at = lambda hour: datetime(2026, 7, 1, hour, tzinfo=timezone.utc)  # noqa: E731

        async def now():  # noqa: ANN202
            return (await inbox.bot_settings()).quiet

        with patched(config, QUIET_HOURS="03:00-09:00", OWNER_TZ="Europe/Amsterdam"), patched(quiet, _now=lambda: at(12)):
            q = await now()
            check(q.on and q.times == Times("03:00", "09:00") and q.usual is None and q.zone == "Europe/Amsterdam", "as configured", q)
            check(q.until is None and not q.awake, "and not now")
            await inbox.set_quiet(Times("23:00", "07:30"))
            q = await now()
            check(q.times == Times("23:00", "07:30") and q.usual == Times("03:00", "09:00"), "other times, with the way back", q)
            check(time.time() - quiet.owner_seen(store) < 5, "and the owner counts as being there")
            await inbox.set_quiet("off")
            await inbox.set_quiet("off")
            q = await now()
            check(not q.on and q.times == Times("23:00", "07:30") and quiet.quiet_until(store, at(2)) is None, "off, and it remembers the times", q)
            check(quiet.status_text(store).startswith("Quiet hours are off"), "/quiet says the same")
            store.set_platform_state("quiet", {**store.get_platform_state("quiet"), "owner_seen": 0.0})
            store.save(wait=True)
            again = StateStore(store._file, store._results_dir)
            check(quiet.format_window(quiet.last_window(again)) == "23:00-07:30", "also after a restart")
            await inbox.set_quiet("on")
            check((await now()).on and quiet.window_text(store) == "23:00-07:30", "on again with those")
            await inbox.set_quiet("usual")
            check(quiet.window_text(store) == "03:00-09:00" and "window" not in store.get_platform_state("quiet"),
                  "back to what is configured, also when that changes later")

            with patched(quiet, _now=lambda: at(3)):          # 05:00 for the owner
                store.set_platform_state("quiet", {"owner_seen": at(3).timestamp() - 60})
                q = await now()
                check(q.until is None and q.awake and q.away_min == 20, "seen a minute ago: they hold nothing yet", q)
                store.set_platform_state("quiet", {"owner_seen": at(1).timestamp()})
                check((await now()).until == at(7).timestamp(), "gone for two hours: they hold until 09:00")

        with patched(config, QUIET_HOURS="off"):
            store.set_platform_state("quiet", {})
            q = await now()
            check(not q.on and q.times == Times("03:00", "09:00") and q.usual is None, "a bot set up without: still times to turn on with", q)
        inbox._stopping = True
        check(await refused(inbox.set_quiet("on")) == "unavailable", "not while the bot stops")


async def test_brake() -> None:
    print("\nThe weekly brake")

    async def never(*_a: object, **_kw: object) -> None:
        raise AssertionError("a tap waited for Anthropic")

    async with running():
        bot, inbox, _ = world()
        store = bot._store

        async def now():  # noqa: ANN202
            return (await inbox.bot_settings()).brake

        async def read(*usage: AccountUsage) -> None:
            with patched(plan_usage, get_plan_usage=lambda: asyncio.sleep(0, list(usage))):
                await usage_brake.evaluate(store)

        with patched(config, USAGE_BRAKE_ENABLED=True, USAGE_BRAKE_RESERVE_PCT=10), patched(plan_usage, known=lambda: [used(93)], _http_get=never):
            usage_brake._reset_for_tests()
            check((await now()).standing == "no_reading", "right after a start nothing is known, so nothing is held")
            await read(used(93))
            soon = (datetime.now(timezone.utc) - timedelta(minutes=5)).isoformat()
            later = (datetime.now(timezone.utc) + timedelta(hours=5)).isoformat()
            store.add_schedule("look", interval_secs=3600).next_run_at = soon
            store.add_schedule("look again", interval_secs=3600).next_run_at = later
            brake = await now()
            check(brake.standing == "holding" and brake.lifts_at and brake.waits == ("1 schedule or wake",), "it holds one, and says until when", brake)
            check(brake.kept == 10 and brake.choices == (0, 5, 10, 15, 20), "how much is kept, and what can be picked")
            await inbox.set_brake(5)
            brake = await now()
            check(brake.kept == 5 and brake.standing == "open" and brake.waits == (), "less is kept, so it holds nothing", brake)
            usage_brake.set_reserve(store, 12)
            check((await now()).choices == (0, 5, 10, 12, 15, 20), "what /brake set is one of the choices")

            with patched(plan_usage, get_plan_usage=never):
                await inbox.set_brake("off")
            brake = await now()
            resets = plan_usage.known()[0].week_resets_at.timestamp()
            check(brake.standing == "off" and abs(brake.off_until - resets) < 5 and not brake.off_guess, "off until the week starts again, with no question to anybody", brake)
            await inbox.set_brake("on")
            brake = await now()
            check(brake.off_until is None and brake.kept == 12, "on again as it was", brake)
            with patched(plan_usage, known=lambda: [replace(used(93), week_resets_at=datetime.now(timezone.utc) - timedelta(hours=1))]):
                await inbox.set_brake("off")
                brake = await now()
                check(brake.off_guess and abs(brake.off_until - time.time() - 7 * 86400) < 60, "no reset to go by: seven days, and it says that it is a guess", brake)
            await inbox.set_brake(0)
            brake = await now()
            check(brake.kept == 0 and brake.off_until is None and not brake.off_guess, "a new amount ends the off", brake)
            check(time.time() - quiet.owner_seen(store) < 5, "and the owner counts as being there")
        with patched(config, USAGE_BRAKE_ENABLED=False):
            check(await now() is None and await refused(inbox.set_brake("off")) == "stale", "a bot without a brake has none here")
        usage_brake._reset_for_tests()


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
