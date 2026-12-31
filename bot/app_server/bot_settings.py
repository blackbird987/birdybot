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
class Times:
    start: str                   # "HH:MM"
    end: str


@dataclass(frozen=True)
class QuietHours:
    on: bool
    times: Times                 # now, or the ones they come back with
    zone: str                    # of the owner, and of the times
    usual: Times | None          # what is configured, when that is something else
    until: float | None          # they hold now
    awake: bool                  # they would, but the owner was there just now
    away_min: int                # how long away counts as gone


@dataclass(frozen=True)
class Brake:
    """How much of the week is kept for the owner."""
    kept: int                    # percent, 0 for nothing
    choices: tuple[int, ...]
    standing: Literal["holding", "off", "open", "no_reading", "last_hours"]
    lifts_at: float | None       # of one that holds
    waits: tuple[str, ...]       # what it holds, a kind of work each
    off_until: float | None
    off_guess: bool              # that end is no known start of a week


@dataclass(frozen=True)
class BotSettings:
    usage: list[dict]            # ``Usage[]``, from model.public_usage
    usage_note: str | None       # that the brake is near
    quiet: QuietHours
    brake: Brake | None          # None: the bot is set up without one
    bot: BotSelf
