"""A session put off until later: out of the waiting list, and back by itself.

One small record per thread, in state.json. ``waiting.collect`` is the only
reader, so The Ark, the Control Rooms, ``/list attention`` and the own app agree
on what is put off.

A record says until when, and when that was asked. It holds for as long as
nothing happened in the thread since: an answer, a word of the owner or a new
item on the list ends it early, by itself and without a write. That is also why
nothing here has to be told about a turn.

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


@dataclass(frozen=True, slots=True)
class Snooze:
    until: float
    at: float                   # when it was asked
    before: float | None = None  # when the snooze before this one ran out


def _read(record: Any) -> Snooze | None:
    try:
        before = record.get("before")
        return Snooze(float(record["until"]), float(record["at"]),
                      float(before) if before is not None else None)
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


def put_off(store: Any, thread_id: str, until: float, *, now: float) -> None:
    """Set one, or move the one that is there."""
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
    store.put_snooze(thread_id, record, now=now)


def take_back(store: Any, thread_id: str, *, now: float) -> None:
    """Back in the list now."""
    record = store.get_snooze(thread_id)
    held = _read(record)
    if held is None or held.until <= now:
        return
    if "undo" in record and now - held.at < UNDO_SECS:
        store.put_snooze(thread_id, record["undo"], now=now)
    else:
        # Not removed: what is past its age limit by now would go with it.
        store.put_snooze(thread_id, {"until": now, "at": held.at, "before": held.before}, now=now)
