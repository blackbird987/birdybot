"""The owner's own schedules: pausing one, its clock time, and how it went.

The rows themselves are ``Schedule`` in the store and ``bot/scheduler.py`` starts them.
What an earlier version does not know stands here, by schedule, in one key of
``platform_state["discord"]``:

    schedules  {schedule_id: {paused, at, days, next, by, since, ran, how, said,
                              by_hand, running, held}}

A key of its own next to ``forum_projects``, because an earlier version drops a field
it does not know from a row and keeps this whole (docs/design/way-back.md). This is the
only reader and writer of it.

A paused row is also switched off in the store, so an earlier version leaves it alone
too. A row on the clock is an interval of a day or a week to that version, and gets
its time back here at the next start.

Docs: docs/design/watches.md, "The owner's schedules".
"""

from __future__ import annotations

import logging
import time
from collections.abc import Collection, Sequence
from dataclasses import dataclass, fields
from datetime import datetime, timedelta, timezone
from typing import Any, Literal

from bot.claude.types import Schedule
from bot.engine import notices, nudges, quiet
from bot.textutil import parse_iso_utc

log = logging.getLogger(__name__)

PLATFORM = "discord"
KEY = "schedules"

DAYS = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")
DAY_SECS, WEEK_SECS = 86_400, 604_800
LATE_SECS = 12 * 3600        # a time that was missed for longer waits for the next one
SAID_CHARS = 400

How = Literal["ok", "failed", "cut"]


@dataclass(frozen=True, slots=True)
class Record:
    paused: bool = False
    at: str | None = None              # "HH:MM" in the owner's time zone
    days: tuple[str, ...] = ()         # none is every day
    next: str | None = None            # the time this version gave the row, ISO
    by: str | None = None              # the device that made it
    since: str | None = None           # it was resumed then, and counts from there
    ran: float | None = None
    how: How | None = None
    said: str = ""
    by_hand: bool = False              # that last run was asked for
    running: float | None = None       # one that was asked for began, and did not end
    held: bool = False                 # it was due and the weekly brake kept it


NONE = Record()
_FIELDS = {f.name for f in fields(Record)}


@dataclass(frozen=True, slots=True)
class When:
    """One of the three."""
    at: str | None = None              # with the days, none is every day
    days: tuple[str, ...] = ()
    hours: int | None = None
    once: datetime | None = None


@dataclass(frozen=True, slots=True)
class Last:
    at: float
    how: How | None                    # None: an earlier version ran it and did not say
    said: str
    by_hand: bool


def _record(raw: Any) -> Record:
    if not isinstance(raw, dict):
        return NONE
    known = {k: v for k, v in raw.items() if k in _FIELDS}
    known["days"] = tuple(d for d in known.get("days") or () if d in DAYS)
    return Record(**known)


def _raw(store: Any) -> dict[str, dict]:
    state = store.get_platform_state(PLATFORM)
    raw = state.get(KEY) if isinstance(state, dict) else None
    return dict(raw) if isinstance(raw, dict) else {}


def _write(store: Any, kept: dict[str, dict]) -> None:
    state = store.get_platform_state(PLATFORM)
    state[KEY] = kept
    store.set_platform_state(PLATFORM, state)


def of(store: Any, sid: str) -> Record:
    return _record(_raw(store).get(sid))


def put(store: Any, sid: str, **changed: Any) -> None:
    """Nothing for a row that is gone. What is as it always was is not written."""
    if store.get_schedule(sid) is None:
        return
    kept = _raw(store)
    mine = {**(kept.get(sid) or {}), **changed}
    kept[sid] = {k: list(v) if isinstance(v, tuple) else v for k, v in mine.items() if v or k not in _FIELDS}
    if not kept[sid]:
        del kept[sid]
    _write(store, kept)


def _forget(store: Any, *sids: str) -> None:
    kept = _raw(store)
    left = {sid: raw for sid, raw in kept.items() if sid not in sids}
    if len(left) < len(kept):
        _write(store, left)


# --- which ones ---

def is_own(row: Schedule) -> bool:
    """Not a wake, and not a nudge of config/nudges.json."""
    return not row.label and not row.resume_thread


def is_paused(store: Any, row: Schedule) -> bool:
    """Off in the store too: an earlier version may have switched it on again."""
    return is_own(row) and not row.enabled and of(store, row.id).paused


def own(store: Any) -> list[Schedule]:
    """Those that are on or paused. One that ran its only time is gone."""
    rows = [r for r in store.all_schedules() if is_own(r) and (r.enabled or is_paused(store, r))]
    return sorted(rows, key=lambda r: (not r.enabled, r.next_run_at or "", r.id))


def listed(store: Any) -> list[tuple[Schedule, Record]]:
    """What ``/schedule list`` shows: everything that is on, and what is paused."""
    return [(r, of(store, r.id) if is_own(r) else NONE) for r in store.all_schedules()
            if r.enabled or is_paused(store, r)]


def made_by(store: Any, devices: Collection[str]) -> list[str]:
    """The names of what these devices of the owner made and that goes on without them."""
    return [name(row) for row in own(store) if row.enabled and of(store, row.id).by in devices]


def exists(store: Any, sid: str) -> bool:
    """Whether it can be run again. Also when it is paused, or ran its only time."""
    row = store.get_schedule(sid)
    return row is not None and is_own(row)


def name(row: Schedule) -> str:
    return notices.plain(next((line for line in row.prompt.splitlines() if line.strip()), ""), 80) or row.id


# --- when ---

def _zone() -> str:
    return str(quiet.owner_tz())


def on_the_clock(at: str, days: Sequence[str], now: datetime) -> datetime:
    """The first such moment after ``now``, by the clock on the owner's wall."""
    return nudges.next_occurrence(at, list(days) or None, _zone(), now)


def next_time(row: Schedule, record: Record, now: datetime) -> datetime | None:
    """Counted from now. None for one that runs once."""
    if record.at:
        try:
            return on_the_clock(record.at, record.days, now)
        except nudges.NudgeConfigError as exc:
            log.error("Schedule %s has no usable time: %s", row.id, exc)
    if row.is_recurring and row.interval_secs:
        return now + timedelta(seconds=row.interval_secs)
    return None


def _set_next(store: Any, row: Schedule, at: datetime, **more: Any) -> None:
    row.next_run_at = at.isoformat()
    store.update_schedule(row)
    put(store, row.id, next=row.next_run_at if of(store, row.id).at else None, **more)


def at_start(store: Any, now: datetime) -> set[str]:
    """Give every row on the clock its time back, and gives those rows. An earlier
    version steps by a day from the end of a run, and does not know the clock."""
    clocks = set()
    for row in own(store):
        record = of(store, row.id)
        if not record.at:
            continue
        clocks.add(row.id)
        if row.enabled and (at := _after_a_stop(row, record, now)) is not None:
            _set_next(store, row, at)
    _forget(store, *(_raw(store).keys() - {r.id for r in own(store)}))
    return clocks


def _after_a_stop(row: Schedule, record: Record, now: datetime) -> datetime | None:
    due, ran = parse_iso_utc(record.next), parse_iso_utc(row.last_run_at)
    if record.held and due is not None and due <= now and (ran is None or ran < due):
        return due                # the brake kept it, so it was not missed
    missed = next_time(row, record, now - timedelta(seconds=LATE_SECS))
    if missed and missed <= now and (due is None or missed >= due) and (ran is None or ran < missed):
        return missed
    return next_time(row, record, now)


def counts_from(store: Any, row: Schedule) -> datetime | None:
    """Where the next run of an interval is counted from after a start: the last run,
    or the moment it was resumed."""
    ran, since = parse_iso_utc(row.last_run_at), parse_iso_utc(of(store, row.id).since)
    return max(ran, since) if ran and since else ran


# --- what the owner does with one ---

def add(store: Any, prompt: str, when: When, *, repo: tuple[str, str], mode: str, by: str | None = None) -> Schedule:
    now = datetime.now(timezone.utc)
    if when.once is not None:
        return _made(store, store.add_schedule(prompt, run_at=when.once.isoformat(), mode=mode, repo=repo), by=by)
    if when.hours is not None:
        return _made(store, store.add_schedule(prompt, interval_secs=when.hours * 3600, mode=mode, repo=repo), by=by)
    first = on_the_clock(when.at or "", when.days, now).isoformat()
    row = store.add_schedule(prompt, interval_secs=WEEK_SECS if when.days else DAY_SECS, mode=mode, repo=repo,
                             first=first)
    return _made(store, row, by=by, at=when.at, days=when.days, next=first)


def _made(store: Any, row: Schedule, **record: Any) -> Schedule:
    put(store, row.id, **record)
    return row


def pause(store: Any, row: Schedule) -> None:
    put(store, row.id, paused=True, held=False)
    row.enabled = False
    store.update_schedule(row)


def resume(store: Any, row: Schedule, now: datetime, once: datetime | None = None) -> bool:
    """It counts from now and catches up on nothing. False for one that runs once
    and whose moment is over: that needs a new one."""
    record = of(store, row.id)
    at = once or next_time(row, record, now) or parse_iso_utc(row.next_run_at)
    if at is None or at <= now:
        return False
    row.enabled = True
    if once:
        row.run_at = once.isoformat()
    _set_next(store, row, at, paused=False, since=now.isoformat())
    return True


def delete(store: Any, sid: str) -> bool:
    _forget(store, sid)
    if not store.delete_schedule(sid):
        return False
    notices.clear(store, "schedule_failed", sid)
    return True


# --- how it went ---

def note_held(store: Any, row: Schedule) -> None:
    """The brake keeps a row on the clock, so it stays due over a restart as well."""
    record = of(store, row.id)
    if is_own(row) and record.at and not record.held:
        put(store, row.id, held=True)


def _stands(store: Any, sid: str) -> bool:
    return any(row.id == sid for row in own(store))


def note_running(store: Any, sid: str) -> None:
    if _stands(store, sid):
        put(store, sid, running=time.time())


def note_ran(store: Any, sid: str, *, ok: bool, said: str, by_hand: bool, at: float) -> None:
    if _stands(store, sid):
        put(store, sid, ran=at, how="ok" if ok else "failed", said=notices.plain(said, SAID_CHARS),
            by_hand=by_hand, running=None, **({} if by_hand else {"held": False}))


def settle(store: Any, row: Schedule, summary: str | None, now: datetime) -> None:
    """Its planned run is over. One on the clock keeps its hour, whatever the run took."""
    row.last_run_at = now.isoformat()
    row.last_summary = summary
    if (again := next_time(row, of(store, row.id), now)) is not None:
        _set_next(store, row, again)
        return
    # It runs once. Also when it was paused meanwhile.
    row.enabled = False
    row.next_run_at = None
    store.update_schedule(row)
    _forget(store, row.id)


def last(row: Schedule, record: Record, *, running: bool) -> Last | None:
    """The newest of what is known. An earlier version only wrote in the row."""
    planned = parse_iso_utc(row.last_run_at)
    by_plan = planned.timestamp() if planned else 0.0
    if record.running and not running and record.running > by_plan:
        return Last(record.running, "cut", "", True)
    if record.ran and record.ran >= by_plan - 1:
        return Last(record.ran, record.how, record.said, record.by_hand)
    return Last(by_plan, None, notices.plain(row.last_summary or "", SAID_CHARS), False) if by_plan else None
