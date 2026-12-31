"""What the page Settings of the own app shows, as the shapes of ``BotSettings`` in
app/contract/api.ts. The Discord layer fills them in (``bot/discord/app_settings.py``).

Docs: docs/design/app-server.md, "Settings of the bot".
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal

ScheduleAction = Literal["pause", "resume", "run_now", "delete"]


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
class AtTime:
    """By the clock on the owner's wall."""
    at: str                      # "HH:MM"
    days: tuple[str, ...]        # none is every day


@dataclass(frozen=True)
class Every:
    every_secs: int


@dataclass(frozen=True)
class Once:
    once: str                    # "YYYY-MM-DDTHH:MM", on the same clock


When = AtTime | Every | Once


@dataclass(frozen=True)
class ScheduleRun:
    at: float
    how: Literal["ok", "failed", "cut"] | None     # None: it ran and nobody wrote that down
    said: str
    by_hand: bool


@dataclass(frozen=True)
class OwnSchedule:
    """One the owner made, in the app or with ``/schedule``."""
    id: str
    name: str                    # the first line of its text
    text: str
    repo: str
    change_files: bool
    when: When
    paused: bool
    running: bool
    held: bool                   # it is due, and the weekly brake keeps it
    over: bool                   # paused past its only moment, so it needs a new one
    next: float | None
    last: ScheduleRun | None


@dataclass(frozen=True)
class Nudge:
    """Out of config/nudges.json, so only to be seen."""
    id: str
    text: str
    repo: str
    every_secs: int
    next: float | None


@dataclass(frozen=True)
class NewSchedule:
    repo: str
    text: str
    when: When
    change_files: bool


@dataclass(frozen=True)
class BotSettings:
    usage: list[dict]            # ``Usage[]``, from model.public_usage
    usage_note: str | None       # that the brake is near
    quiet: QuietHours
    brake: Brake | None          # None: the bot is set up without one
    schedules: tuple[OwnSchedule, ...]
    nudges: tuple[Nudge, ...]
    bot: BotSelf
