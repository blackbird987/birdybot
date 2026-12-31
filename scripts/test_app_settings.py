"""Harness: the page Settings of the own app, on the bot's side
(``bot/discord/app_settings.py``).

    python scripts/test_app_settings.py

The stand-ins are those of ``test_app_inbox``. No live bot, no Discord, no network.
"""

from __future__ import annotations

import _bootstrap  # noqa: F401

import asyncio
import shutil
import sys
import time
import traceback
from datetime import datetime, timedelta, timezone

import test_app_inbox as base
from test_app_closing import world
from test_app_inbox import TMP, check, patched, running

from bot import config
from bot.engine import plan_usage, usage_brake
from bot.engine.plan_usage import AccountUsage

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
