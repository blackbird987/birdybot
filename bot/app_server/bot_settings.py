"""What the page Settings of the own app shows, as the shapes of ``BotSettings`` in
app/contract/api.ts. The Discord layer fills them in (``bot/discord/app_settings.py``).

Docs: docs/design/app-server.md, "Settings of the bot".
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal


@dataclass(frozen=True)
class Newer:
    """What is merged and does not run yet."""
    version: str | None          # None: it has the number of the one that runs
    changes: tuple[str, ...]


@dataclass(frozen=True)
class Restart:
    state: Literal["put_off", "holding", "going"]
    since: float
    until: float                 # it goes ahead by then, or a little later for a background job


@dataclass(frozen=True)
class BotSelf:
    """The bot itself: what runs, and starting it again."""
    version: str
    since: float | None
    newer: Newer | None
    restart: Restart | None      # one that was asked for
    works: tuple[str, ...]       # what goes on now, and a restart waits for
    longest_min: int             # that it waits, at most
    background_min: int          # and at most for a background job


@dataclass(frozen=True)
class BotSettings:
    usage: list[dict]            # ``Usage[]``, from model.public_usage
    usage_note: str | None       # that the brake is near
    bot: BotSelf
