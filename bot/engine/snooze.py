"""A session put off until later: out of the waiting list, and back by itself.

One small record per thread, in state.json. ``waiting.collect`` is the only
reader, so The Ark, the Control Rooms, ``/list attention`` and the own app agree
on what is put off.

A record says until when, and when that was asked. It holds for as long as
nothing happened in the thread since: an answer, a word of the owner or a new
item on the list ends it early, by itself and without a write. That is also why
nothing here has to be told about a turn.

One can also be put off until the owner's list is short. That record has the
latest moment as its time like any other, which is also what a version from
before this reads, and ``short``. The bot ends it sooner with ``come_back``, one
session at a time. ``short`` stays on the record then: it says that this is the
one that came back, and the next has to wait for it.

``quiet`` is on a record that was ended by the owner's tap or by the short list,
and not by its own time. What comes back like that is no news, so no device is
pinged about it. A version from before that key keeps it and reads past it.

Rules and reasons: ``docs/design/needs-you.md``. Harness:
``scripts/test_waiting.py``.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

MAX_DAYS = 14
# Taken back this soon it was a slip, and everything is as it was. Later the
# session comes back as one that was away, however old it got in the meantime.
UNDO_SECS = 60.0
# With this many sessions in the inbox or fewer, the list is short.
SHORT_LIST = 3


@dataclass(frozen=True, slots=True)
class Snooze:
    until: float
    at: float                   # when it was asked
    before: float | None = None  # when the snooze before this one ran out
    short: bool = False         # or sooner, when the owner's list is short
    quiet: bool = False         # ended by a tap or the short list, not by its time


def _read(record: Any) -> Snooze | None:
    try:
        before = record.get("before")
        return Snooze(float(record["until"]), float(record["at"]),
                      float(before) if before is not None else None, record.get("short") is True,
                      record.get("quiet") is True)
    except (AttributeError, KeyError, TypeError, ValueError):
        return None


class Snoozes:
    """The records that still hold, as of one moment."""

    def __init__(self, records: Mapping[str, Any], threads: Mapping[str, Any]) -> None:
        self._held: dict[str, Snooze] = {}
        for tid, record in records.items():
            found, ref = _read(record), threads.get(str(tid))
            if found is None or ref is None:
                continue
            if max(ref.last_turn_at or 0, ref.last_human_at or 0) <= found.at:
                self._held[str(tid)] = found

    def of(self, thread_id: str | None) -> Snooze | None:
        return self._held.get(thread_id) if thread_id else None

    def keeps(self, since: float, max_age: float, thread_id: str | None, now: float) -> bool:
        """Whether something past its age limit still shows, because it was put
        off while it did. Its age starts again when it comes back."""
        s = self.of(thread_id)
        return (
            s is not None and since <= s.at
            and s.at - max(since, s.before or 0) <= max_age
            and now - s.until <= max_age
        )


def latest(now: float) -> float:
    """As far as one can be put off."""
    return now + MAX_DAYS * 86_400


def put_off(store: Any, thread_id: str, until: float, *, now: float, short: bool = False,
            persist: bool = True) -> None:
    """Set one, or move the one that is there. Without ``persist`` the caller saves."""
    old = store.get_snooze(thread_id)
    was = _read(old)
    record: dict[str, Any] = {"until": until, "at": now, "before": None}
    if was is not None and was.until > now:
        record["before"] = was.before
    else:
        # What came back from a snooze shows for longer than its own age says.
        # The next one has to know that, or it would come back to nothing.
        record["before"] = was.until if was else None
        record["undo"] = {k: v for k, v in old.items() if k != "undo"} if was else None
    if short:
        record["short"] = True
    store.put_snooze(thread_id, record, now=now, persist=persist)


def take_back(store: Any, thread_id: str, *, now: float, persist: bool = True) -> None:
    """Back in the list now."""
    record = store.get_snooze(thread_id)
    held = _read(record)
    if held is None or held.until <= now:
        return
    if "undo" in record and now - held.at < UNDO_SECS:
        store.put_snooze(thread_id, record["undo"], now=now, persist=persist)
    else:
        # Not removed: what is past its age limit by now would go with it.
        store.put_snooze(thread_id, {"until": now, "at": held.at, "before": held.before, "quiet": True},
                         now=now, persist=persist)


def waits_for_short(store: Any, *, now: float) -> dict[str, float]:
    """What is put off until the list is short, and since when. Not one that can
    still be taken back as a slip."""
    return {tid: s.at for tid, record in store.list_snoozes().items()
            if (s := _read(record)) and s.short and s.until > now and now - s.at >= UNDO_SECS}


def come_back(store: Any, thread_id: str, *, now: float) -> None:
    """The list is short, and this one was away longest."""
    held = _read(store.get_snooze(thread_id))
    if held is not None and held.until > now:
        store.put_snooze(thread_id, {"until": now, "at": held.at, "before": held.before, "short": True,
                                     "quiet": True}, now=now)
