"""The page Settings of the own app: what is set for the whole bot, and changing it.

Every reading is of what the bot knows already. Opening the page fetches nothing.

Docs: docs/design/app-server.md, "Settings of the bot".
"""

from __future__ import annotations

from datetime import datetime, timezone

from bot import config
from bot.app_server.bot_settings import BotSettings
from bot.app_server.model import public_usage
from bot.discord.app_accounts import AppAccounts
from bot.engine import plan_usage, usage_brake, usage_forecast


class AppSettings(AppAccounts):
    """The settings of the bot, on top of the other taps."""

    async def bot_settings(self) -> BotSettings:
        self._check_ready()
        # Nothing is awaited here, so all of it is of one moment.
        store, now = self._bot._store, datetime.now(timezone.utc)
        usage = plan_usage.known()
        return BotSettings(public_usage(usage, now), usage_forecast.brake_note(
            usage, now, usage_brake.reserve_pct(store),
            on=config.USAGE_BRAKE_ENABLED and usage_brake.off_until(store) is None,
            holding=usage_brake.holding_now(store).holding))
