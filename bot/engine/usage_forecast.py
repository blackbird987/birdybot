"""What the weekly figure means for the rest of the week, in one or two sentences.

Pure, and only words: nothing is held back, slowed down or started because of what
is said here (``study/findings/`` has why a pace that acts was taken out). It has
one reading to go by, so it draws the line from the start of the week to the moment
of that reading. Not to now: then the sentence would change while nothing was
measured. What is not known is left out, and never filled in.

Docs: docs/design/plan-usage.md.
"""

from __future__ import annotations

from datetime import date, datetime, timedelta, timezone, tzinfo
from typing import NamedTuple

from bot.engine.plan_usage import STATE_OK, AccountUsage

WEEK = timedelta(days=7)
# One day says nothing about the six after it.
_TOO_EARLY = timedelta(days=1)
# From this close to its line the brake is worth a sentence.
_BRAKE_NEAR_PCT = 10


class Forecast(NamedTuple):
    text: str | None          # None: nothing to say that is known
    week_gone: float | None   # how much of the week was over at the reading, in percent


_NOTHING = Forecast(None, None)


class _Line(NamedTuple):
    """One limit, and where it goes at the pace of the week so far."""
    pct: float
    resets: datetime
    gone: float                  # of the week, 0 to 1
    full: datetime | None        # when it is full, before the reset

    @property
    def early(self) -> bool:
        return self.gone < _TOO_EARLY / WEEK

    @property
    def at_end(self) -> float:
        return self.pct / self.gone


def _line(pct: float | None, resets: datetime | None, read_at: datetime, now: datetime) -> _Line | None:
    if pct is None or resets is None or resets <= now:
        return None              # that week is over, and nothing was measured in the new one
    started = resets - WEEK
    gone = (read_at - started) / WEEK
    if not 0 < gone <= 1:
        return None
    full = read_at if pct >= 100 else started + WEEK * (gone * 100 / pct) if pct > 0 else None
    return _Line(pct, resets, gone, full if full and full < resets else None)


def _moment(when: datetime, tz: tzinfo) -> str:
    return when.astimezone(tz).strftime("%A %H:%M")


def _day(when: datetime, tz: tzinfo) -> str:
    return when.astimezone(tz).strftime("%A")


def _date(when: datetime, tz: tzinfo) -> date:
    return when.astimezone(tz).date()


def _sentence(line: _Line, now: datetime, tz: tzinfo) -> str:
    if line.pct >= 100:
        return f"Full until {_moment(line.resets, tz)}."
    if line.early:
        return "Too early to tell."
    if line.full and line.full <= now:
        return "At the pace of the last reading the week is full by now."
    if line.full:
        return f"At this pace the week is full on {_day(line.full, tz)}."
    at_end = min(99, round(line.at_end))
    if at_end == 0:
        return "Hardly anything is used this week."
    return f"At this pace about {at_end}% is used when the week starts again, {_moment(line.resets, tz)}."


def forecast(usage: AccountUsage, now: datetime, tz: tzinfo) -> Forecast:
    """For one account. ``now`` only tells a week that is over from one that goes on."""
    if usage.state != STATE_OK or not usage.fetched_at:
        return _NOTHING
    read_at = datetime.fromtimestamp(usage.fetched_at, timezone.utc)
    week = _line(usage.week_pct, usage.week_resets_at, read_at, now)
    if week is None:
        return _NOTHING
    said = [_sentence(week, now, tz)]
    # A limit of its own for one model, when that one is in the way first.
    if week.pct < 100:
        for name, pct, resets in usage.scoped:
            own = _line(pct, resets, read_at, now)
            if own is None or own.pct <= week.pct:
                continue
            if own.pct >= 100:
                said.append(f"{name} is full until {_moment(own.resets, tz)}.")
            elif not own.early and own.full and own.full > now and (week.full is None or _date(own.full, tz) < _date(week.full, tz)):
                said.append(f"{name} is full sooner, on {_day(own.full, tz)}.")
    return Forecast(" ".join(said), round(min(100.0, week.gone * 100), 1))


def brake_note(usages: list[AccountUsage], now: datetime, reserve: int, *, on: bool, holding: bool) -> str | None:
    """That the brake is near. It holds only when every account is over its line, so
    the account with the most left says how near. None: far off, or no brake."""
    if not on or reserve <= 0 or holding:
        return None
    weeks = [u.week_pct for u in usages if u.state == STATE_OK and u.week_pct is not None
             and u.week_resets_at is not None and u.week_resets_at > now]
    line = 100 - reserve
    if not weeks or min(weeks) < line - _BRAKE_NEAR_PCT:
        return None
    return f"From {line}% nothing starts by itself any more."
