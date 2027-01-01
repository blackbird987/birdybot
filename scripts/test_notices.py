#!/usr/bin/env python3
"""Harness for what the bot has to tell (bot/engine/notices.py).

  * every sender in the table reaches the app, driven for real, with a Discord
    that refuses every message and with one that has no lobby;
  * the table here is the table there: group, sort and what may break quiet hours;
  * nobody posts an alert past ``notices``: a new ``broadcast(``, ``_alert_owner``,
    ``get_or_create_ark_thread`` or read of the lobby fails until it is in
    ``ALLOWED`` with its reason;
  * a hundred failures are one notice, "Got it" takes only what was shown, what
    ended while the bot was down is gone after the start, and the limits hold.

What pings, and when, is in scripts/test_app_pings.py. Nothing here talks to
Discord, a push service or the running bot.

Run:  python scripts/test_notices.py
"""

from __future__ import annotations

import _bootstrap  # noqa: F401  -- relaunches under .venv if deps are missing

import ast
import asyncio
import logging
import sys
import tempfile
import time
from pathlib import Path
from types import SimpleNamespace as NS
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from bot import app, auto_update, autonomy, boot_recovery, config, restart_check, way_back  # noqa: E402
from bot.app_server import access, service  # noqa: E402
from bot.claude import cgroups  # noqa: E402
from bot.claude.types import InstanceStatus  # noqa: E402
from bot.discord import bot as discord_bot  # noqa: E402
from bot.discord import app_accounts, deploy_flow, log_triage, orchestrator, prompt_review, resource_alerts, secret_door  # noqa: E402
from bot.engine import auto_fix, notices, secret_scan, usage_brake, waiting  # noqa: E402
from bot.engine.prompt_review import Proposal, ReviewReport  # noqa: E402
from bot.monitor import service as monitor  # noqa: E402
from bot.services import auth_sync  # noqa: E402
from bot.store.state import StateStore  # noqa: E402

FAILS: list[str] = []
SCRATCH = ""
THREAD = "900000000000000001"


def check(cond: object, label: str, detail: object = "") -> None:
    print(f"  {'PASS' if cond else 'FAIL'}  {label}" + (f"\n        {detail}" if detail and not cond else ""))
    if not cond:
        FAILS.append(label)


class Discord:
    """Every way there is to say something, and each of them refuses."""

    async def _refuse(self, *_a, **_k):
        raise OSError("Discord says no")

    broadcast = send_text = send = get_or_create_session_thread = _refuse


class Bot:
    def __init__(self, store: StateStore, lobby: str | None) -> None:
        self._store, self._lobby_channel_id = store, lobby
        self.discord = self.messenger = self._notifier = self._forums = Discord()
        self._guild_id = 1

    def get_channel(self, _id):
        return self.discord

    _alert_owner = discord_bot.ClaudeBot._alert_owner
    _apply_guest_role = discord_bot.ClaudeBot._apply_guest_role
    _report_unarmed_test_webhook = discord_bot.ClaudeBot._report_unarmed_test_webhook


# --- One driver per sender ---------------------------------------------------


def run_of(status, **more):
    return NS(id="q-90", schedule_id="s-1", repo_name="project", prompt="look at the feed", status=status,
              error="it broke", result_file=None, summary="two new things", display_id=lambda: "q-90", **more)


async def login_not_held(b):
    app_accounts.AppAccounts._not_held(NS(_bot=b), "/invented/.claude-spare")


async def schedule_failed(b):
    await app._tell_schedule_result(b._store, b.discord, run_of(InstanceStatus.FAILED), False)


async def schedule_news(b):
    await app._tell_schedule_result(b._store, b.discord, run_of(InstanceStatus.COMPLETED), True)


async def updated(b):
    runner = NS(_store=b._store, request_reboot=lambda *_a, **_k: None)
    with mock.patch.object(auto_update, "run_capture", lambda *_a, **_k: None):
        await auto_update.finish_update(runner, b.discord, 2, "a change")


async def update_failed(b):
    """The loop itself, with a fetch that does not work."""
    stop, lock = asyncio.Event(), asyncio.Lock()

    async def no_fetch(*_a, **_k):
        stop.set()
        return NS(returncode=1, stdout="", stderr="no network")

    with mock.patch.multiple(auto_update, _git=no_fetch, _detect_update_branch=lambda: "master"):
        await auto_update.auto_update_loop(stop, NS(_store=b._store, _get_repo_lock=lambda _r: lock), b.discord)


async def was_away(b):
    config.ALIVE_FILE.touch()
    boot_recovery.tell_was_away(b._store, ran=2, lost=1, known=False)


async def out_of_memory(b):
    await boot_recovery.post_oom_notice(b, [], "it used 13.9G of 14G")


async def older_version(b):
    found = {"identity": "b" * 40, "good": "a" * 40}
    with mock.patch.multiple(way_back, active=lambda: True, notice=lambda: dict(found), bad=lambda: found,
                             running_old=lambda: found, changed_packages=list, who_asked=list,
                             told=lambda *_a: None, all_told=lambda: None):
        await boot_recovery.post_way_back_notice(b)


async def state_copy(b):
    b._store._state_notice = {"at": 1000.0, "copy_at": 400.0, "what": "missing", "kept": [], "left_out": ["x"]}
    await boot_recovery.post_state_notice(b._store, b)


async def restart_refused(b):
    asker = restart_check.RestartCheck(b._store, NS(), lambda: b)
    await asker._tell(restart_check.Verdict(restart_check.FAILS, "Traceback\nImportError: no such name", "c" * 40), [])


async def monitor_down(b):
    await a_monitor(b)._tell("monitor_down", CFG, "3 times in a row without an answer.", "alert")


async def monitor_level(b):
    await a_monitor(b)._tell("monitor_level", CFG, "It went from ok to critical.", "alert", level=2)


CFG = monitor.MonitorConfig("feed", "http://127.0.0.1:9", "", 60, "project")


def a_monitor(b):
    return monitor.MonitorService(b, b._store, 1, None, b.discord)


def a_guest(roles=(), add=None):
    role = NS(name=config.GUEST_AUTO_ROLE)
    return NS(id=900, name="somebody", global_name=None, roles=[], add_roles=add or mock.AsyncMock(),
              guild=NS(id=1, roles=[role] if roles else []))


async def guest(b):
    await b._apply_guest_role(a_guest(roles=("yes",)), source="join")


async def guest_open(b):
    await b._apply_guest_role(a_guest(), source="join")


async def guest_open_refused(b):
    await b._apply_guest_role(a_guest(roles=("yes",), add=b.discord._refuse), source="join")


async def test_message(b):
    with mock.patch.object(discord_bot.webhook_gate, "should_alert", lambda _id: True):
        await b._report_unarmed_test_webhook(NS(webhook_id=901, channel=NS(id=1)))


async def login_back(b):
    await auth_sync.tell_restored(b, "the laptop", True, "restored")


async def key_seen(b):
    with mock.patch.object(secret_scan, "scan_session", lambda _s: ["SOME_KEY"]):
        await secret_scan._scan_and_post("session-1", None, b.discord, b._store)


def an_app(b, devices=(), **more):
    server = object.__new__(service.AppServer)
    server._store, server._stopping, server._tell_owner, server._telling = b._store, False, b._alert_owner, set()
    server._access = NS(devices=lambda: list(devices), **more)
    return server


async def code(b):
    an_app(b, [NS(hash="h1", name="Phone")])._code_made("c1", "h1", access.APP)


async def device(b):
    an_app(b)._paired(access.Paired("t", "Tablet", "Phone", access.APP, "d2", "d1", "c1", False))
    await asyncio.sleep(0)


async def brake_on(b):
    with mock.patch.object(usage_brake, "evaluate", mock.AsyncMock(return_value=decision(True))):
        await autonomy.brake_tick(b._store, b)


async def brake_off(b):
    usage_brake._save(b._store, notified={"at": time.time() - 60, "resets_at": time.time() - 1})
    with mock.patch.object(usage_brake, "evaluate", mock.AsyncMock(return_value=decision(False))):
        await autonomy.brake_tick(b._store, b)


def decision(holding):
    from datetime import datetime, timedelta, timezone
    later = datetime.now(timezone.utc) + timedelta(hours=9)
    return usage_brake.Decision(
        holding, usage_brake.HOLDING if holding else usage_brake.UNDER_LINE, week_pct=93.0 if holding else 10.0,
        resets_at=later, lifts_at=later)


def a_fix(b):
    return auto_fix.spawn_fix_session(b, "project", "deploy", "it broke", max_retries=3)


async def fix_held(b):
    with mock.patch.object(usage_brake, "skip_round", mock.AsyncMock(return_value=True)):
        await a_fix(b)


async def fix_gave_up(b):
    state = b._store.get_auto_fix_state("project", "deploy")
    state.attempt = 9
    b._store.set_auto_fix_state("project", "deploy", state)
    await a_fix(b)


async def protection(b):
    off = NS(ok=lambda: False, summary=lambda: "app.slice: no limit", warning_text=lambda: "no limit", error=None)
    with mock.patch.multiple(cgroups, check_weights=lambda: off, check_session_slice_weights=lambda: off,
                             check_app_slice_ceiling=lambda: off):
        await resource_alerts.check_and_report(b)


async def not_delivered(b):
    await orchestrator._notify_ark_undelivered(b, THREAD, "the report of two sessions")


async def hold_dropped(b):
    left = [{"channel_id": THREAD, "hold_msg_id": "", "from_app": True, "hold": "h1"},
            {"channel_id": THREAD, "hold_msg_id": "900000000000000099", "from_app": True}]
    secret_door.keep_unasked_holds(b._store, left)


async def log_finding(b):
    with mock.patch.object(log_triage, "_get_or_create_triage_thread", mock.AsyncMock(return_value=None)):
        await log_triage._post_finding(b, "SEVERITY: high. Something keeps failing", "high")


async def prompt_review_news(b):
    import discord

    async def refuse(*_a, **_k):
        raise discord.HTTPException(NS(status=500, reason="no"), "no")

    report = ReviewReport("", [Proposal("bot/config.py", "slow", "wording")])
    await prompt_review._post_outcome(b, NS(send=refuse), run_of(InstanceStatus.COMPLETED), report)


async def deploy_failed(b):
    with mock.patch.object(deploy_flow, "_run_deploy", mock.AsyncMock(return_value=(False, "", "exit 1"))):
        await deploy_flow.execute_deploy(b, "project", {"command": "true"})


# What each sender's notice is. The same table is in docs/design/needs-you.md.
ASKS, WRONG, NEWS, STATE, EVENT = "asks", "wrong", "news", notices.STATE, notices.EVENT
ROWS = [
    # driver, kind, group, sort, also during quiet hours
    (protection, "protection", ASKS, STATE, False),
    (guest, "guest", ASKS, EVENT, True),
    (guest_open, "guest_open", ASKS, EVENT, True),
    (guest_open_refused, "guest_open", ASKS, EVENT, True),
    (code, "code", ASKS, EVENT, False),
    (device, "device", ASKS, EVENT, True),
    (login_not_held, "login_not_held", WRONG, EVENT, False),
    (hold_dropped, "hold_dropped", WRONG, EVENT, False),
    (schedule_failed, "schedule_failed", WRONG, EVENT, False),
    (update_failed, "update_failed", WRONG, STATE, False),
    (restart_refused, "restart_refused", WRONG, STATE, False),
    (older_version, "older_version", WRONG, STATE, False),
    (state_copy, "state_copy", WRONG, EVENT, False),
    (monitor_down, "monitor_down", WRONG, STATE, False),
    (monitor_level, "monitor_level", WRONG, STATE, False),
    (not_delivered, "not_delivered", WRONG, EVENT, False),
    (out_of_memory, "out_of_memory", WRONG, EVENT, False),
    (log_finding, "log_finding", WRONG, EVENT, False),
    (key_seen, "key_seen", WRONG, EVENT, False),
    (test_message, "test_message", WRONG, EVENT, False),
    (deploy_failed, "deploy_failed", WRONG, EVENT, False),
    (fix_gave_up, "fix_gave_up", WRONG, EVENT, False),
    (schedule_news, "schedule_news", NEWS, EVENT, False),
    (was_away, "was_away", NEWS, EVENT, False),
    (updated, "updated", NEWS, EVENT, False),
    (brake_on, "brake_on", NEWS, STATE, False),
    (brake_off, "brake_off", NEWS, EVENT, False),
    (fix_held, "fix_held", NEWS, EVENT, False),
    (login_back, "login_back", NEWS, EVENT, False),
    (prompt_review_news, "prompt_review", NEWS, EVENT, False),
]



def a_store() -> StateStore:
    folder = Path(tempfile.mkdtemp(dir=SCRATCH))
    config.DATA_DIR, config.ALIVE_FILE = folder, folder / "alive"
    config.REBOOT_MSG_FILE = folder / "reboot.json"
    return StateStore(folder / "state.json", folder / "results")


def standing(store) -> list[notices.Notice]:
    return list(notices.read(store).values())


async def test_every_sender() -> None:
    print("\n== every sender, with a Discord that refuses and without a lobby ==")
    config.GUEST_AUTO_ROLE_USERS = ["somebody"]
    for driver, kind, group, sort, urgent in ROWS:
        for lobby in ("1", None):
            bot = Bot(a_store(), lobby)
            try:
                await driver(bot)
                await asyncio.sleep(0)
            except OSError:
                pass        # what the send raises is the caller's, as it always was
            kept = [n for n in standing(bot._store) if n.kind.name == kind]
            what = notices.BY_NAME[kind]
            check(len(kept) == 1 and kept[0].text and (what.group, what.sort, what.urgent) == (group, sort, urgent),
                  f"{driver.__name__}{'' if lobby else ', no lobby'}: {group}, {sort}", standing(bot._store))
    known = {kind for _, kind, *_ in ROWS}
    check(known == set(notices.BY_NAME), "no kind without a sender here", known ^ set(notices.BY_NAME))
    check({k.group for k in notices.KINDS} == set(waiting.NOTICE_OF), "the list has a kind for every group")
    page = (ROOT / "docs/design/needs-you.md").read_text(encoding="utf-8")
    check(not (missing := [k for k in notices.BY_NAME if f"`{k}`" not in page]), "the docs have the table", missing)


async def test_what_ends_them() -> None:
    print("\n== what makes them go ==")
    bot = Bot(a_store(), None)
    bot.discord.broadcast = mock.AsyncMock()
    store = bot._store

    def there(kind: str) -> bool:
        return any(n.kind.name == kind for n in standing(store))

    await schedule_failed(bot)
    await app._tell_schedule_result(store, bot.discord, run_of(InstanceStatus.KILLED), False)
    check(there("schedule_failed"), "a run that was stopped says nothing about the schedule")
    await schedule_news(bot)
    check(not there("schedule_failed"), "a schedule's next good run")
    await deploy_failed(bot)
    with mock.patch.object(deploy_flow, "_run_deploy", mock.AsyncMock(return_value=(True, "", ""))):
        await deploy_flow.execute_deploy(bot, "project", {"command": "true"})
    check(not there("deploy_failed"), "the next good deploy")
    await brake_on(bot)
    usage_brake._save(store, notified={"at": 1.0, "resets_at": 2.0})
    with mock.patch.object(usage_brake, "evaluate", mock.AsyncMock(return_value=decision(False))):
        await usage_brake.tick(store, mock.AsyncMock(return_value=False))
    check(not there("brake_on"), "the end of the brake, also when Discord did not take the message")
    await protection(bot)
    fine = NS(ok=lambda: True, summary=lambda: "fine", error=None)
    blind = NS(ok=lambda: True, summary=lambda: "?", error="no cgroups")
    for answer, stays in ((blind, True), (fine, False)):
        with mock.patch.multiple(cgroups, check_weights=lambda: answer,  # noqa: B023
                                 check_session_slice_weights=lambda: fine, check_app_slice_ceiling=lambda: fine):
            await resource_alerts.check_and_report(bot)
        check(there("protection") is stays,
              "a protection that can't be measured is not back" if stays else "one that is back")
    await update_failed(bot)
    with mock.patch.object(auto_update, "run_capture", lambda *_a, **_k: None):
        await auto_update.finish_update(NS(_store=store, request_reboot=lambda _r: None), bot.discord, 1, "x")
    check(not there("update_failed"), "an update that worked, whatever this process knew of the failure")


async def test_ended_while_down() -> None:
    print("\n== what ended while the bot was down ==")
    bot = Bot(a_store(), None)
    bot.discord.broadcast = mock.AsyncMock()
    store = bot._store
    await monitor_down(bot)
    await monitor_level(bot)
    await restart_refused(bot)
    await older_version(bot)
    await brake_on(bot)
    await protection(bot)
    await schedule_failed(bot)      # its schedule is not in the store
    store.save()
    again = StateStore(store._file, store._results_dir)
    check(len(standing(again)) == 7, "a restart keeps them", standing(again))
    usage_brake._reset_for_tests()
    usage_brake._save(again, notified=None)     # an older version said that it ended
    state = again.get_platform_state("discord")
    state["monitors"] = {"feed": {"enabled": True, "consecutive_failures": 4, "last_attention_level": "ok"}}
    again.set_platform_state("discord", state)
    notices.look_again(again, started=True)
    left = {n.kind.name for n in standing(again)}
    check(left == {"monitor_down", "protection"},
          "the start leaves what is still true and what its own check looks at", left)
    state = again.get_platform_state("discord")
    state["monitors"]["feed"]["enabled"] = False
    again.set_platform_state("discord", state)
    notices.look_again(again)
    check({n.kind.name for n in standing(again)} == {"protection"}, "a monitor that is gone takes its notice along")


async def test_a_hundred_times() -> None:
    print("\n== a hundred times is one ==")
    bot = Bot(a_store(), None)
    bot.discord.broadcast = mock.AsyncMock()
    for _ in range(100):
        await monitor_down(bot)
    one = standing(bot._store)
    check(len(one) == 1 and one[0].count == 100 and one[0].since < one[0].last, "one notice with its count", one)
    shown = one[0]
    notices.got_it(bot._store, shown.key)
    check(not standing(bot._store), "Got it takes it")
    await monitor_down(bot)
    new = standing(bot._store)[0]
    check(new.since > shown.since and new.count == 1 and new.stamp != shown.stamp, "and a failure after it is a new one")
    await older_version(bot)
    notices.got_it(bot._store, "notice:older_version:bot")
    await older_version(bot)
    check(len(standing(bot._store)) == 1, "the same happening told again stays gone after Got it")


def test_limits() -> None:
    print("\n== the limits ==")
    store = a_store()
    clock = [1_800_000_000.0]
    with mock.patch.object(notices, "time", NS(time=lambda: clock[0])):
        notices.keep(store, "protection", "machine", "it is off")
        notices.keep(store, "device", "d", "a device came in", not_by=["me"])
        for n in range(80):
            clock[0] += 1
            notices.keep(store, "schedule_failed", f"s{n}", "failed")
        stand = notices.read(store)
        check(len(stand) == notices.MAX_KEPT, "fifty stand", len(stand))
        check({"notice:protection:machine", "notice:device:d"} <= set(stand) and "notice:schedule_failed:s79" in stand
              and "notice:schedule_failed:s0" not in stand, "the oldest that asks nothing goes first, a state never")
        check(stand["notice:device:d"].not_by == ("me",), "it knows who can't clear it")
        clock[0] += notices.KEEP_SECS
        check(set(notices.read(store)) == {"notice:protection:machine"}, "after fourteen days only a state stands")
        key = "sk-ant-api03-" + "a" * 90
        notices.keep(store, "log_finding", "log", f"**one**\ntwo `three` {'x' * 340} {key}")
        text = notices.read(store)["notice:log_finding:log"].text
        check("\n" not in text and "**" not in text and "sk-ant" not in text and len(text) <= notices.TEXT_CHARS,
              "plain, one line, redacted before it is cut", text)
    logging.disable(logging.CRITICAL)
    notices.keep(NS(get_platform_state=lambda _p: 1 / 0), "guest", "x", "y")
    notices.keep(store, "no such kind", "x", "y")
    logging.disable(logging.NOTSET)
    check(True, "one that can't be kept stops nothing")


# Who may reach The Ark without a notice, and why. By file and outermost function.
# One that keeps a notice of its own first needs no line here.
LOBBY = "asks which channel The Ark is, and sends nothing"
ALLOWED = {
    ("bot/app.py", "_start_discord"): LOBBY,
    ("bot/auto_update.py", "_offer_update"): "an item of its own in the app: an update to approve",
    ("bot/autonomy.py", "brake_tick"): "the send that usage_brake.tick hands to notices.tell",
    ("bot/autonomy.py", "ship_sweep"): "where the sweep reports, and the card of each step is in the app",
    ("bot/boot_recovery.py", "announce_reboot"): "back from a restart that was asked for, which is no news",
    ("bot/discord/account_alerts.py", "_ark_channel"): "an item of its own in the app: an account to sign in",
    ("bot/discord/app_actions.py", "_check"): LOBBY,
    ("bot/discord/app_actions.py", "_on_deploy"): "the card of a deploy somebody started in the app",
    ("bot/discord/bot.py", "__init__"): LOBBY,
    ("bot/discord/bot.py", "_alert_owner"): "the send that others hand to notices.tell",
    ("bot/discord/bot.py", "_can_start_session"): LOBBY,
    ("bot/discord/bot.py", "_cleanup_lobby"): "takes messages away",
    ("bot/discord/bot.py", "_route_screened"): LOBBY,
    ("bot/discord/bot.py", "_run_slash"): LOBBY,
    ("bot/discord/bot.py", "_send_temp_lobby_msg"): "an answer to somebody who writes in The Ark",
    ("bot/discord/channels.py", "get_or_create_ark_thread"): "makes the thread, and says nothing in it",
    ("bot/discord/dashboard.py", "_redraw_ark"): "the dashboard",
    ("bot/discord/log_triage.py", "_get_or_create_triage_thread"): "only _post_finding uses it, which keeps a notice",
    ("bot/discord/prompt_review.py", "_get_or_create_thread"): "only _post_outcome speaks in it, with a notice",
    ("bot/discord/startup.py", "_get_ready"): LOBBY,
    ("bot/discord/wizard.py", "_handle_cross_pc_sync"): "answers a tap, and tell_restored keeps the notice",
    ("bot/restart_check.py", "_tell_discord"): "the send that _tell hands to notices.tell",
    ("bot/services/auth_sync.py", "startup_auth_check"): "tell_restored keeps the notice",
}
NAMES = {"broadcast", "_alert_owner", "get_or_create_ark_thread"}


def posts() -> dict[tuple[str, str], int]:
    """Every place that can put something in The Ark and does not hand it to
    ``notices.tell``, nor keeps a notice itself, by file and outermost function."""
    found: dict[tuple[str, str], int] = {}
    keeps: set[tuple[str, str]] = set()

    def walk(node, where, inside_tell, file):
        for child in ast.iter_child_nodes(node):
            name, told = where, inside_tell
            if isinstance(child, ast.FunctionDef | ast.AsyncFunctionDef) and where == "":
                name = child.name
            if isinstance(child, ast.Call):
                called = child.func.attr if isinstance(child.func, ast.Attribute) else getattr(child.func, "id", "")
                if called in NAMES and not told:
                    found[(file, name)] = child.lineno
                if called == "tell" and isinstance(child.func, ast.Attribute) \
                        and getattr(child.func.value, "id", "") == "notices":
                    told = True
                if ast.unparse(child.func) == "notices.keep":
                    keeps.add((file, name))
            lobby = isinstance(child, ast.Attribute) and child.attr == "_lobby_channel_id" \
                and isinstance(child.ctx, ast.Load)
            asked = isinstance(child, ast.Constant) and child.value == "_lobby_channel_id"
            if lobby or asked:
                found[(file, name)] = child.lineno
            walk(child, name, told, file)

    for path in sorted((ROOT / "bot").rglob("*.py")):
        walk(ast.parse(path.read_text(encoding="utf-8")), "", False, str(path.relative_to(ROOT)))
    return {where: line for where, line in found.items() if where not in keeps}


def test_nobody_past_it() -> None:
    print("\n== nobody says something past the notices ==")
    found = posts()
    for where, line in sorted(found.items()):
        check(where in ALLOWED, f"{where[0]}:{line} {where[1]}",
              "It can post to The Ark. Say it with notices.tell, so that the app and the pings have it, "
              "or add it to ALLOWED with the reason it needs no notice.")
    check(not (gone := set(ALLOWED) - set(found)), "the list names nothing that is gone", gone)


def main() -> int:
    global SCRATCH
    logging.disable(logging.CRITICAL)
    with tempfile.TemporaryDirectory(prefix="notices-") as scratch:
        SCRATCH = scratch
        for test in (test_every_sender, test_what_ends_them, test_ended_while_down, test_a_hundred_times):
            asyncio.run(test())
        logging.disable(logging.NOTSET)
        test_limits()
    test_nobody_past_it()
    print(f"\n{len(FAILS)} failure(s)" if FAILS else "\nAll checks passed")
    return 1 if FAILS else 0


if __name__ == "__main__":
    raise SystemExit(main())
