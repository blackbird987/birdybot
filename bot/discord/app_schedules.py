"""The owner's schedules in the own app: what there is, and adding, pausing, running
or deleting one.

What is known about one and what is done with it is in ``bot/engine/schedules.py``,
which ``/schedule`` uses too. Starting one is ``Scheduler.run_now``.

Docs: docs/design/app-server.md, "Settings of the bot: rules that must hold".
"""

from __future__ import annotations

import logging
from collections.abc import Collection
from datetime import datetime, timezone

from bot import config, secret_detect
from bot.app_server.bot_settings import (
    AtTime, Every, ScheduleRun, NewSchedule, Nudge, Once, OwnSchedule, ScheduleAction, When,
)
from bot.app_server.inbox import NotSent
from bot.app_server.text import exact_lines, plain_line
from bot.claude.types import Schedule
from bot.discord.app_accounts import AppAccounts
from bot.discord.app_actions import NO_SCHEDULE
from bot.engine import quiet, schedules, usage_brake, waiting
from bot.textutil import parse_iso_utc

log = logging.getLogger(__name__)

NAME_CHARS = 80
_LINE_CHARS = 2_000

_KEY_IN_IT = "That looks like it has a key or a password in it, so nothing was kept of it."
_NO_PROJECT = "That project is not there any more. Pick another one."
_OVER = "That moment is over. Pick one that is still to come."
#: How the app writes a moment, on the owner's clock.
_MOMENT = "%Y-%m-%dT%H:%M"
_NEEDS_TIME = "It was meant for one moment, and that is over. Pick a new one."
_FINISHING = "It runs right now. Look again when that is done."


def _epoch(iso: str | None) -> float | None:
    at = parse_iso_utc(iso)
    return at.timestamp() if at else None


def _moment(once: str) -> datetime:
    """Of what stands on the owner's clock. Raises ``NotSent`` when it is over."""
    at = datetime.strptime(once, _MOMENT).replace(tzinfo=quiet.owner_tz()).astimezone(timezone.utc)
    if at <= datetime.now(timezone.utc):
        raise NotSent("bad_request", _OVER)
    return at


def _when(row: Schedule, record: schedules.Record) -> When:
    if record.at:
        return AtTime(record.at, record.days)
    if row.is_recurring and row.interval_secs:
        return Every(row.interval_secs)
    at = parse_iso_utc(row.run_at or row.next_run_at)
    return Once(at.astimezone(quiet.owner_tz()).strftime(_MOMENT) if at else "")


def _text(row: Schedule) -> str:
    return "\n".join(exact_lines(row.prompt, _LINE_CHARS))


class AppSchedules(AppAccounts):
    """Schedules, on top of the other taps."""

    def _schedules(self) -> tuple[OwnSchedule, ...]:
        store, runs, now = self._bot._store, self._schedules_to_run(), datetime.now(timezone.utc)
        holding = config.USAGE_BRAKE_ENABLED and usage_brake.holding_now(store).holding

        def shown(row: Schedule) -> OwnSchedule:
            record, running = schedules.of(store, row.id), runs.get(row.id, False)
            due = parse_iso_utc(row.next_run_at)
            is_over = due is None or due <= now
            last = schedules.last(row, record, running=running)
            return OwnSchedule(
                id=row.id, name=plain_line(schedules.name(row), NAME_CHARS), text=_text(row),
                repo=row.repo_name, change_files=row.mode == "build", when=_when(row, record),
                paused=not row.enabled, running=running,
                held=row.enabled and is_over and not running and holding,
                over=not row.enabled and not row.is_recurring and is_over,
                next=due.timestamp() if due and row.enabled else None,
                last=last and ScheduleRun(last.at, last.how, last.said, last.by_hand))

        return tuple(shown(row) for row in schedules.own(store))

    def _nudges(self) -> tuple[Nudge, ...]:
        rows = sorted((r for r in self._bot._store.list_schedules() if r.label), key=lambda r: r.next_run_at or "")
        return tuple(Nudge(r.id, _text(r), r.repo_name, r.interval_secs or 0, _epoch(r.next_run_at)) for r in rows)

    def schedules_of(self, devices: Collection[str]) -> tuple[str, ...]:
        return tuple(schedules.made_by(self._bot._store, devices))

    async def add_schedule(self, client_id: str, wanted: NewSchedule, device: str) -> None:
        self._check_ready()
        store = self._bot._store
        if store.get_app_send(client_id) is not None:
            return
        # Before anything is kept, and the refusal does not repeat it.
        if secret_detect.scan(wanted.text):
            raise NotSent("bad_request", _KEY_IN_IT)
        path = store.list_repos().get(wanted.repo)
        if path is None:
            raise NotSent("stale", _NO_PROJECT)
        match wanted.when:
            case AtTime(at, days):
                when = schedules.When(at=at, days=days)
            case Every(secs):
                when = schedules.When(hours=secs // 3600)
            case Once(once):
                when = schedules.When(once=_moment(once))
        quiet.note_owner_seen(store)
        with self._stored(client_id, "schedule:new"):
            schedules.add(store, wanted.text, when, repo=(wanted.repo, path),
                          mode="build" if wanted.change_files else "explore", by=device or None)
        log.info("App: a schedule was added")
        waiting.notify_changed()

    async def on_schedule(self, client_id: str, sid: str, action: ScheduleAction, once: str | None = None) -> None:
        """No await until it is done, so of two taps one is first."""
        self._check_ready()
        store = self._bot._store
        if store.get_app_send(client_id) is not None:
            return
        row = next((r for r in schedules.own(store) if r.id == sid), None)
        if row is None:
            if action == "delete":
                return
            raise NotSent("stale", NO_SCHEDULE)
        quiet.note_owner_seen(store)
        with self._stored(client_id, f"schedule:{sid}"):
            if action == "run_now":
                self._run_schedule(sid)
            elif action == "delete":
                schedules.delete(store, sid)
            elif action == "pause":
                if row.enabled:
                    schedules.pause(store, row)
            elif not row.enabled:
                self._resume(row, once)
        log.info("App: %s on a schedule", action)
        waiting.notify_changed()

    def _resume(self, row: Schedule, once: str | None) -> None:
        store = self._bot._store
        if not row.is_recurring and self._schedules_to_run().get(row.id):
            # Its only run is going on, and that is the end of it.
            raise NotSent("unavailable", _FINISHING)
        at = _moment(once) if once and not row.is_recurring else None
        if not schedules.resume(store, row, datetime.now(timezone.utc), at):
            raise NotSent("bad_request", _NEEDS_TIME)
