"""Tests for what the weekly figure means for the rest of the week
(``bot/engine/usage_forecast.py``). Fixed moments, invented accounts, no network.

Run: ``python scripts/test_usage_forecast.py`` (exit 0 on pass).
"""

from __future__ import annotations

import _bootstrap  # noqa: F401

import asyncio
import os
import sys
from datetime import datetime, timedelta, timezone
from unittest import mock
from zoneinfo import ZoneInfo

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from bot import config  # noqa: E402
from bot.engine import plan_usage  # noqa: E402
from bot.engine.plan_usage import AccountUsage  # noqa: E402
from bot.engine.usage_forecast import brake_note, forecast  # noqa: E402

_failures: list[str] = []
UTC = timezone.utc
HOME = ZoneInfo("Europe/Amsterdam")
RESET = datetime(2027, 3, 15, 9, 0, tzinfo=UTC)          # a Monday, 10:00 at home
START = RESET - timedelta(days=7)


def check(cond: bool, msg: str, detail: object = "") -> None:
    print(f"  {'ok  ' if cond else 'FAIL'} {msg}{'' if cond else f'  got: {detail!r}'}")
    if not cond:
        _failures.append(msg)


def reading(pct: float | None, days: float, *, resets: datetime | None = RESET, state: str = "ok",
            scoped: list | None = None, stale: bool = False) -> AccountUsage:
    """What was read ``days`` after the week began."""
    return AccountUsage(label="Main", config_dir="/somewhere", state=state, week_pct=pct, week_resets_at=resets,
                        scoped=scoped or [], fetched_at=(START + timedelta(days=days)).timestamp(), stale=stale)


def said(usage: AccountUsage, days: float | None = None, tz=HOME) -> str | None:  # noqa: ANN001
    now = START + timedelta(days=days) if days is not None else datetime.fromtimestamp(usage.fetched_at, UTC)
    return forecast(usage, now, tz).text


def test_the_week() -> None:
    print("\nOne week")
    check(said(reading(20, 0.5)) == "Too early to tell.", "the first day says nothing yet")
    check(said(reading(50, 2)) == "At this pace the week is full on Friday.", "full before the reset", said(reading(50, 2)))
    check(said(reading(40, 4)) == "At this pace about 70% is used when the week starts again, Monday 10:00.",
          "not full, with the reset in the owner's time", said(reading(40, 4)))
    check(said(reading(40, 4), tz=UTC).endswith("Monday 09:00."), "and in another zone it is another time")
    check(said(reading(100, 3)) == "Full until Monday 10:00.", "full already")
    check(said(reading(104, 0.2)) == "Full until Monday 10:00.", "also on the first day, and over a hundred")
    check(said(reading(0, 3)) == "Hardly anything is used this week.", "nothing used")
    check(said(reading(0, 0.1)) == "Too early to tell.", "nothing used on the first day")
    check("about 99%" in (said(reading(100 * 4 / 7 - 0.01, 4)) or ""), "just not full is never called a hundred",
          said(reading(100 * 4 / 7 - 0.01, 4)))


def test_what_is_not_known() -> None:
    print("\nWhat is not known is left out")
    nothing = (None, None)
    now = START + timedelta(days=3)
    for name, usage in {
        "no figure": reading(None, 3), "no reset": reading(40, 3, resets=None),
        "signed out": reading(None, 3, state="signed_out"), "an error": reading(40, 3, state="error"),
        "a login that expired": reading(40, 3, state="expired"),
        "a reset further away than a week": reading(40, 3, resets=RESET + timedelta(days=9)),
    }.items():
        check(forecast(usage, now, HOME) == nothing, name, forecast(usage, now, HOME))
    never = reading(40, 3)
    never.fetched_at = 0
    check(forecast(never, now, HOME) == nothing, "never read")
    check(forecast(reading(40, 6), RESET + timedelta(minutes=1), HOME) == nothing, "a reset that has passed")


def test_the_reading_counts() -> None:
    print("\nAn older reading")
    old = reading(40, 4, stale=True)
    check(said(old, 4) == said(old, 4.5) == said(old, 6.9), "says the same until something is measured",
          (said(old, 4), said(old, 6.9)))
    check(forecast(old, START + timedelta(days=6), HOME).week_gone == 57.1, "and so does how far the week was")


def test_an_old_reading() -> None:
    print("\nA day that has passed since is not promised any more")
    usage = reading(50, 2)                                # full on day 4
    check(said(usage, 3.9) == "At this pace the week is full on Friday.", "as long as it is still to come")
    check(said(usage, 4.1) == "At the pace of the last reading the week is full by now.", "and then in other words",
          said(usage, 4.1))


def test_one_model() -> None:
    print("\nA limit of its own for one model")
    def with_model(pct: float | None, resets: datetime | None = RESET, week: float = 40, days: float = 4) -> str:
        return said(reading(week, days, scoped=[("Largest", pct, resets)])) or ""
    check(with_model(80).endswith(" Largest is full sooner, on Saturday."), "fuller than the week: said next to it", with_model(80))
    check(with_model(100).endswith(" Largest is full until Monday 10:00."), "full already", with_model(100))
    check("Largest" not in with_model(80, week=79), "on the same day as the week is no news")
    check("Largest" not in with_model(30), "less full is no news")
    check("Largest" not in with_model(50), "nor one that does not get full")
    check("Largest" not in with_model(80, None), "nor one without a reset")
    check("Largest" not in with_model(80, week=100), "nor when nothing works any more")


def test_brake() -> None:
    print("\nThe brake is near")
    now = START + timedelta(days=5)
    def note(*pcts: float | None, reserve: int = 10, on: bool = True, holding: bool = False) -> str | None:
        return brake_note([reading(p, 5) for p in pcts], now, reserve, on=on, holding=holding)
    check(note(85) == "From 90% nothing starts by itself any more.", "near its line", note(85))
    check(note(75, reserve=20) == "From 80% nothing starts by itself any more.", "with the number that is set")
    check(note(60) is None, "not when it is far off")
    check(note(85, on=False) is None and note(85, reserve=0) is None, "not when it is off")
    check(note(92, holding=True) is None, "not when it holds already")
    check(note(95, 20) is None and note(95, 88) is not None, "the account with the most left says how near")
    check(note(None) is None and note() is None, "nothing known, nothing said")


async def test_known() -> None:
    print("\nReadings that are there already")
    plan_usage._reset_cache()

    async def never(*_a: object, **_kw: object) -> None:
        raise AssertionError("somebody was asked")
    with mock.patch.object(plan_usage, "account_dirs", lambda: ["/a", "/b"]), \
            mock.patch.object(plan_usage, "_http_get", never):
        check(plan_usage.known() == [], "none yet")
        plan_usage._cache["/b"] = (0.0, "", reading(40, 4))
        check([u.week_pct for u in plan_usage.known()] == [40], "an old one is still one, and nobody is asked")
    plan_usage._reset_cache()


def main() -> int:
    assert config.OWNER_TZ
    test_the_week()
    test_what_is_not_known()
    test_the_reading_counts()
    test_an_old_reading()
    test_one_model()
    test_brake()
    asyncio.run(test_known())
    print(f"\n{'All checks passed.' if not _failures else f'{len(_failures)} FAILED: ' + '; '.join(_failures)}")
    return 1 if _failures else 0


if __name__ == "__main__":
    raise SystemExit(main())
