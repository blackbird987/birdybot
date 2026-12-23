#!/usr/bin/env python3
"""Harness for the shared helpers in bot/textutil.py.

``parse_iso_utc`` replaced a parser copied into about twenty modules, half of
which did not handle a naive timestamp: a hand-edited or migrated state file
carrying one raised ``TypeError`` against an aware ``now`` deep inside a
scheduler, cooldown or retention loop. This pins the one contract they all
share now, and that no module grows a private copy again.
"""
from __future__ import annotations

import _bootstrap  # noqa: F401  -- relaunches under .venv if deps are missing

import re
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from bot.textutil import (  # noqa: E402
    directive_duration, hard_clip, parse_duration, parse_iso_utc, read_duration, shown_value,
)

FAILS: list[str] = []


def check(label: str, ok: bool, detail: str = "") -> None:
    print(f"{'PASS' if ok else 'FAIL'}  {label}" + (f"  ({detail})" if detail and not ok else ""))
    if not ok:
        FAILS.append(label)


def main() -> int:
    aware = datetime(2026, 10, 12, 8, 30, tzinfo=timezone.utc)

    check("aware stamp round-trips", parse_iso_utc(aware.isoformat()) == aware)
    naive = parse_iso_utc("2026-10-12T08:30:00")
    check("naive stamp is read as UTC", naive == aware and naive.tzinfo is not None)
    check("trailing Z parses", parse_iso_utc("2026-10-12T08:30:00Z") == aware)
    plus2 = parse_iso_utc("2026-10-12T10:30:00+02:00")
    check("an explicit offset is kept, not overwritten", plus2 == aware
          and plus2.utcoffset() == timedelta(hours=2))
    for bad in (None, "", "   ", "yesterday", "2026-13-45", 42, object(), b"2026-10-12"):
        check(f"{bad!r} -> None", parse_iso_utc(bad) is None)

    # The naive case is the reason it exists: comparing against an aware now
    # must not raise.
    now = datetime.now(timezone.utc)
    try:
        _ = now - parse_iso_utc("2020-01-01T00:00:00")
        ok = True
    except TypeError:
        ok = False
    check("naive stamp subtracts from an aware now", ok)

    # Durations. Every single form reads exactly as before compounds existed.
    for raw, want in (("45s", 45), ("90m", 5400), ("6h", 21600), ("3d", 259200),
                      ("2w", 1209600), ("300", 300), ("1.5h", 5400), ("2 h", 7200),
                      (" 2H ", 7200), ("0", 0), (300, 300)):
        check(f"duration {raw!r} -> {want}", read_duration(raw) == want, str(read_duration(raw)))
    for raw, want in (("2h30m", 9000), ("2h 30m", 9000), ("1d6h", 108000),
                      ("1w 2d 3h 4m 5s", 604800 + 172800 + 10800 + 245),
                      ("1H30M", 5400), (" 2 h 30 m ", 9000), ("1h5s", 3605)):
        check(f"compound {raw!r} -> {want}", read_duration(raw) == want, str(read_duration(raw)))
    for raw in (None, "", " ", "3days", "30m2h", "2h2h", "2h30", "1.5h30m", "2h1.5m", "-5",
                "soonish", "2h3x", "x2h", "2h,30m", "h", "2 hours", "9" * 5000 + "h30m",
                "9" * 400 + "h"):
        check(f"unreadable {str(raw)[:12]!r}", read_duration(raw) is None)
        check(f"unreadable {str(raw)[:12]!r} gives the default", parse_duration(raw, 777) == 777)
    started = time.monotonic()
    read_duration("2h" + " " * 20000 + "x")
    check("a long unreadable value is refused quickly", time.monotonic() - started < 2)

    for args, want in (
        ("delay=2h30m reason=x", "2h30m"),
        ("delay=2h 30m reason=x", "2h 30m"),
        ("delay=2 hours", "2 hours"),
        ('delay="2h 30m" reason="y"', "2h 30m"),
        ("delay='90m'", "90m"),
        ("delay=2h reason=x 30m", "2h"),
        ("delay=2h please", "2h"),
        ("delay=2h 5=x", "2h"),
        ('reason="use delay=9h next time"', None),
        ('reason="was delay=9h" delay=1h', "1h"),
        ("delay=1h delay=2h", "2h"),
        ("delay_secs=600", "600"),
        ("delay_secs=600 delay=1h", "1h"),
        ('delay="" delay_secs=600', "600"),
        ("reason=x", None), ("", None), (None, None),
    ):
        got = directive_duration(args, "delay", "delay_secs")
        check(f"directive_duration({args!r}) -> {want!r}", got == want, repr(got))

    shown = shown_value("`a`\n@everyone " + "z" * 90)
    check("a quoted value is one short line with no backtick or live mention",
          "\n" not in shown and "`" not in shown and "@everyone" not in shown
          and len(shown) <= 41 and shown.endswith("..."), shown)

    # hard_clip is exact: Discord rejects one char over, so it must land on
    # the limit and never past it.
    long = "word " * 500
    for n, suf in ((1024, "..."), (256, "\u2026"), (200, "\u2026")):
        out = hard_clip(long, n, suf)
        check(f"hard_clip({n}, {suf!r}) is exactly {n}", len(out) == n and out.endswith(suf))
    check("hard_clip leaves short text alone", hard_clip("abc", 10) == "abc")
    check("hard_clip of None/empty is ''", hard_clip(None, 5) == "" and hard_clip("", 5) == "")
    check("hard_clip with a limit under the suffix stays in bounds",
          len(hard_clip("abcdef", 2, "...")) == 2 and hard_clip("abc", -1) == "")

    # No module keeps a private copy: every bare fromisoformat left in bot/
    # is one of the deliberate exceptions below.
    allowed = {
        "bot/textutil.py",           # the helper itself
        "bot/services/meeting_watch.py",  # compares naive local times on purpose
        "bot/discord/orchestrator.py",    # restamps a naive entry, so must see it
    }
    offenders = []
    for path in sorted((ROOT / "bot").rglob("*.py")):
        rel = path.relative_to(ROOT).as_posix()
        if rel in allowed:
            continue
        for n, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
            code = line.split("#", 1)[0]
            if re.search(r"\.fromisoformat\(", code) and "`" not in line:
                offenders.append(f"{rel}:{n}")
    check("no private ISO parser copies in bot/", not offenders, ", ".join(offenders[:5]))

    print()
    print(f"{len(FAILS)} failure(s)" if FAILS else "All checks passed")
    return 1 if FAILS else 0


if __name__ == "__main__":
    sys.exit(main())
