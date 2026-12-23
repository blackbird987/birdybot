#!/usr/bin/env python3
"""Harness for the durations `/schedule` and scripts/schedule.py accept.

Both used to know one number and one unit. The script matched only the start of
the value, so ``--every 2h30m`` became two hours without a word. This pins that
both read the shared grammar (`textutil.read_duration`), require a unit, and
refuse what they cannot read.

Run: python scripts/test_schedule_durations.py
"""
from __future__ import annotations

import _bootstrap  # noqa: F401  -- relaunches under .venv if deps are missing

import asyncio
import importlib.util
import sys
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from bot.engine.settings_cmds import on_schedule  # noqa: E402

_spec = importlib.util.spec_from_file_location("schedule_cli", ROOT / "scripts" / "schedule.py")
cli = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(cli)

FAILS: list[str] = []


def check(label: str, ok: bool, detail: object = "") -> None:
    print(f"{'PASS' if ok else 'FAIL'}  {label}" + (f"  ({detail})" if detail and not ok else ""))
    if not ok:
        FAILS.append(label)


def schedule(text: str) -> tuple[dict | None, str]:
    """What `/schedule <text>` stored (or None) and what it answered."""
    added: list[dict] = []
    sent: list[str] = []

    def add_schedule(**kw):
        added.append(kw)
        return SimpleNamespace(id="sch-1", next_run_at=None)

    async def send_text(_channel, msg, **_kw):
        sent.append(msg)

    ctx = SimpleNamespace(channel_id="1", store=SimpleNamespace(add_schedule=add_schedule),
                          messenger=SimpleNamespace(send_text=send_text))
    asyncio.run(on_schedule(ctx, text))
    return (added[0] if added else None), "\n".join(sent)


def secs_from_now(iso: str) -> float:
    return (datetime.fromisoformat(iso) - datetime.now(timezone.utc)).total_seconds()


def raises(fn, value: str) -> bool:
    try:
        fn(value)
    except ValueError:
        return True
    return False


def main() -> int:
    print("/schedule every")
    for text, secs, prompt in (
        ("every 30m check mail", 1800, "check mail"),
        ("every 6h check mail", 21600, "check mail"),
        ("every 1d check mail", 86400, "check mail"),
        ("every 2w check mail", 1209600, "check mail"),
        ("every 2h30m check mail", 9000, "check mail"),
        ("every 1.5h check mail", 5400, "check mail"),
        ("every 1h 5m candles report", 3600, "5m candles report"),
    ):
        got, said = schedule(text)
        check(f"{text!r} -> {secs}s, prompt {prompt!r}",
              got and got["interval_secs"] == secs and got["prompt"] == prompt, got)
        check(f"{text!r} echoes the duration as typed", f"every {text.split()[1]}\n" in said, said)
    for text in ("every 30s x", "every 1h30s x", "every 5 x", "every 0.5m x", "every 0m x", "every 5 minutes x",
                 "every 3days x", "every 30m2h x", "every soon x", "every 2h30m"):
        got, said = schedule(text)
        check(f"{text!r} is refused with the usage line",
              got is None and "Usage" in said and "2h30m" in said, said)

    print("/schedule at")
    for text, secs in (("at +45s go", 45), ("at +2h go", 7200), ("at +2h30m go", 9000),
                       ("at +1w go", 604800)):
        got, said = schedule(text)
        check(f"{text!r} runs in {secs}s",
              got and abs(secs_from_now(got["run_at"]) - secs) < 5 and got["prompt"] == "go", got)
        check(f"{text!r} echoes the duration as typed", f"at {text.split()[1]}\n" in said, said)
    got, said = schedule("at 11:00 go")
    check("HH:MM still works", got and got["prompt"] == "go" and "11:00 UTC" in said, said)
    for text in ("at +5 go", "at +3days go", "at 2h go"):
        got, said = schedule(text)
        check(f"{text!r} is refused with the usage line",
              got is None and "Usage" in said and "2h30m" in said, said)

    print("scripts/schedule.py")
    for raw, secs in (("24h", 86400), ("30m", 1800), ("10s", 10), ("2w", 1209600), ("2h30m", 9000)):
        check(f"parse_interval({raw!r}) -> {secs}", cli.parse_interval(raw) == secs)
        check(f"parse_at('+{raw}') -> {secs}s from now",
              abs(secs_from_now(cli.parse_at(f"+{raw}")) - secs) < 5)
    for raw in ("24hours", "24", "2h30", "30m2h", "", "soon"):
        check(f"parse_interval({raw!r}) raises", raises(cli.parse_interval, raw))
        check(f"parse_at('+{raw}') raises", raises(cli.parse_at, f"+{raw}"))
    check("parse_at('11:00') still works", 0 < secs_from_now(cli.parse_at("11:00")) <= 86400)

    print()
    print(f"{len(FAILS)} failure(s)" if FAILS else "All checks passed")
    return 1 if FAILS else 0


if __name__ == "__main__":
    sys.exit(main())
