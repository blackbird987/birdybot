"""What the page Settings of the own app shows, as the shapes of ``BotSettings`` in
app/contract/api.ts. The Discord layer fills them in (``bot/discord/app_settings.py``).

Docs: docs/design/app-server.md, "Settings of the bot".
"""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class BotSettings:
    usage: list[dict]            # ``Usage[]``, from model.public_usage
    usage_note: str | None       # that the brake is near
