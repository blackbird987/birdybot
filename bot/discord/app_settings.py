"""The page Settings of the own app: what is set for the whole bot, and changing it.

Every reading is of what the bot knows already. Opening the page fetches nothing.

Docs: docs/design/app-server.md, "Settings of the bot".
"""

from __future__ import annotations

import logging
from datetime import datetime, timezone
from typing import Literal

from bot import config, reboot_requests, way_back
from bot.app_server.bot_settings import BotSelf, BotSettings, Brake, Newer, QuietHours, Restart, Times
from bot.app_server.inbox import NotSent
from bot.app_server.model import TITLE_CHARS, public_usage
from bot.app_server.text import plain_line
from bot.claude.types import InstanceType
from bot.discord.app_schedules import AppSchedules
from bot.discord.dashboard import RUNNING_VERSION
from bot.engine import cmd_state, live_state, owner_marks, plan_usage, quiet, usage_brake, usage_forecast, waiting

log = logging.getLogger(__name__)

RESTART_ASKED = "asked for from the app"     # after "back online" in Discord
_NO_RESTART = "The bot could not write down that it has to restart, so it does not."

_KEPT = (0, 5, 10, 15, 20)
# One and more of what the brake can hold.
_HELD = {"starts": ("session", "sessions"), "schedules": ("schedule or wake", "schedules or wakes"),
         "retries": ("automatic retry", "automatic retries"), "checks": ("check after a deploy", "checks after a deploy")}

_CHANGES = 5
_CHANGE_CHARS = 200


def _times(window: quiet.Window) -> Times:
    return Times(*quiet.format_window(window).split("-"))


class AppSettings(AppSchedules):
    """The settings of the bot, on top of the other taps."""

    async def bot_settings(self) -> BotSettings:
        self._check_ready()
        # Nothing is awaited here, so all of it is of one moment.
        store, now = self._bot._store, datetime.now(timezone.utc)
        usage = plan_usage.known()
        return BotSettings(
            public_usage(usage, now),
            usage_forecast.brake_note(
                usage, now, usage_brake.reserve_pct(store),
                on=config.USAGE_BRAKE_ENABLED and usage_brake.off_until(store) is None,
                holding=usage_brake.holding_now(store).holding),
            self._quiet_hours(), self._brake(), self._schedules(), self._nudges(), self._itself())

    # --- quiet hours ---

    def _quiet_hours(self) -> QuietHours:
        store = self._bot._store
        window, until, awake = quiet.standing(store)
        times, usual = _times(quiet.last_window(store)), quiet.usual_window()
        return QuietHours(
            on=window is not None, times=times, zone=str(quiet.owner_tz()),
            usual=_times(usual) if usual and _times(usual) != times else None,
            until=until and until.timestamp(), awake=awake, away_min=quiet.PRESENCE_GRACE_S // 60)

    async def set_quiet(self, to: Literal["on", "off", "usual"] | Times) -> None:
        self._check_ready()
        store = self._bot._store
        quiet.note_owner_seen(store)
        match to:
            case Times(start, end):
                quiet.set_window(store, f"{start}-{end}")
            case "on":
                quiet.set_window(store, quiet.format_window(quiet.last_window(store)))
            case "off":
                quiet.set_window(store, "off")
            case "usual":
                quiet.set_window(store, None)
        log.info("App: quiet hours are set")

    # --- the weekly brake ---

    def _brake(self) -> Brake | None:
        if not config.USAGE_BRAKE_ENABLED:
            return None
        store = self._bot._store
        now, kept, off = usage_brake.holding_now(store), usage_brake.reserve_pct(store), usage_brake.off_until(store)
        waits = [f"{held.count} {_HELD[held.kind][held.count != 1]}" + (f" of {held.repo}" if held.repo else "")
                 for held in usage_brake.waiting_now(store)] if now.holding else []
        return Brake(
            kept=kept, amounts=tuple(sorted({*_KEPT, kept})),
            standing={usage_brake.HOLDING: "holding", usage_brake.OFF: "off", usage_brake.NO_READING: "no_reading",
                      usage_brake.LAST_HOURS: "last_hours"}.get(now.reason, "open"),
            lifts_at=now.lifts_at.timestamp() if now.holding and now.lifts_at else None, waits=tuple(waits),
            off_until=off and off.timestamp(), off_guess=off is not None and usage_brake.off_is_a_guess(store))

    async def set_brake(self, to: Literal["on", "off"] | int) -> None:
        self._check_ready()
        store = self._bot._store
        if not config.USAGE_BRAKE_ENABLED:
            raise NotSent("stale", "The bot is set up without a weekly brake.")
        quiet.note_owner_seen(store)
        if to == "off":
            # By the reading there is. A fresh one can take 8 seconds per account.
            usage_brake.switch_off_by(store, plan_usage.known())
        elif to == "on":
            usage_brake.switch_on(store)
        else:
            usage_brake.set_reserve(store, to)
        log.info("App: the weekly brake is set")

    # --- the bot itself ---

    def _itself(self) -> BotSelf:
        wait = self._bot._runner.restart_wait()
        return BotSelf(
            version=RUNNING_VERSION, since=cmd_state.get_start_time() or None, newer=self._newer(),
            restart=wait and Restart(wait.state, wait.since, wait.until), works=self._works(),
            longest_min=reboot_requests.longest_wait_min(),
            background_min=config.BACKGROUND_TIMEOUT_MAX_SECS // 60)

    def _newer(self) -> Newer | None:
        """What a restart would bring. Nothing while the bot runs its last good
        version: the one in the checkout does not start, and a notice says so."""
        store = self._bot._store
        own = next((state for name in store.list_repos()
                    if (state := store.get_deploy_state(name)) is not None and state.self_managed), None)
        if own is None or not own.needs_reboot or way_back.running_old():
            return None
        return Newer(own.current_version if own.current_version != own.boot_version else None,
                     tuple(plain_line(change, _CHANGE_CHARS) for change in own.pending_changes[:_CHANGES]))

    def _works(self) -> tuple[str, ...]:
        """Everything a restart waits for, a line per session. A chain is there
        between two of its steps too."""
        store, runner = self._bot._store, self._bot._runner
        running = live_state.snapshot(runner)
        lines: dict[str, str] = {}
        for run in running:
            found = self._bot._forums.thread_to_project(run.thread_id) if run.thread_id else None
            name = owner_marks.of(store, run.thread_id).name or (found and found[1].topic) or run.headline
            lines[run.thread_id or run.instance_id] = plain_line(name, TITLE_CHARS) or "Untitled session"
        shown = {run.instance_id for run in running}
        named = {inst.session_id for iid in shown if (inst := store.get_instance(iid)) is not None}
        for iid in sorted(runner.tracked_ids - shown):
            inst = store.get_instance(iid.removeprefix("chain:"))
            if inst is not None and inst.session_id is not None and inst.session_id in named:
                continue
            repo = plain_line(inst.repo_name or "", TITLE_CHARS) if inst is not None else ""
            what = "A schedule" if inst is not None and inst.instance_type is InstanceType.SCHEDULED else "A session"
            lines[iid] = f"{what} in {repo}" if repo else what
        return tuple(lines.values())

    async def restart(self, client_id: str) -> None:
        """Start the bot again at a quiet moment. Never ``force``: what works goes on
        first, and a second tap joins the restart that waits."""
        self._check_ready()
        store, runner = self._bot._store, self._bot._runner
        if store.get_app_send(client_id) is not None or runner.is_stopping:
            return
        quiet.note_owner_seen(store)
        # On disk before it starts: the same tap can come in again after the restart.
        with self._stored(client_id, "bot:restart"):
            came = runner.request_reboot({"message": RESTART_ASKED})
            if runner.restart_wait() is None:
                raise NotSent("unavailable", _NO_RESTART)
        log.info("App: a restart was asked for (%s)", came.name.lower())
        waiting.notify_changed()
