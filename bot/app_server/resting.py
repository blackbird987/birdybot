"""What rests: sessions that go on by themselves, and what the owner has to do
about the ones that do not.

The bot knows of four things that start a session later: a wake, a watch on a
job, a queue entry and a parked run. Here they become one ``Rest`` for a thread,
or an item for the owner when nothing is going to happen without them. Sessions
that wait for helpers are found in ``model.py``, which knows the families.

Nothing is read from what a session wrote in prose
(study/findings/2026-07-02-scanning-reply-prose-to-arm-a-wake-misfired.md).
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Literal

from bot.app_server.capture import Capture, Held, Wait
from bot.engine import waiting
from bot.engine.notices import Notice
from bot.engine.waiting import WaitingItem

# The scheduler and the queue look every half minute, and one start waits for
# another. What is this far past its time did not start and is not going to.
LATE_AFTER = 600.0

Why = Literal["wake", "watch", "usage", "brake", "restart", "others"]
Can = Literal["start_now", "stop_waiting"]
BOTH: tuple[Can, ...] = ("start_now", "stop_waiting")


@dataclass(frozen=True, slots=True)
class Rest:
    id: str                       # of what waits, so a tap ends this one and no later one
    thread_id: str
    why: Why
    since: float
    what: str = ""
    until: float | None = None
    count: int = 0                # of the helpers it waits for
    can: tuple[Can, ...] = ()


@dataclass
class Rests:
    """By thread, apart from ``asks``."""
    starts: dict[str, Rest] = field(default_factory=dict)   # a held start
    waits: dict[str, Rest] = field(default_factory=dict)    # a wake or a watch
    # What can be done about the wait of a thread, also when it is the owner's
    # turn there: the wait is late, or only they can end it.
    offers: dict[str, Rest] = field(default_factory=dict)
    asks: list[WaitingItem] = field(default_factory=list)


def _start(h: Held) -> Rest:
    # A restart is over in a minute, and nobody can go before it.
    return Rest(h.id, h.thread_id, h.why, h.asked_at, h.prompt, h.until, can=() if h.why == "restart" else BOTH)


def _wait(cap: Capture, w: Wait, since: float) -> Rest:
    why, until = w.why, w.until
    if w.why == "wake" and cap.brake.holding and not w.owner_started and (w.until or 0) <= cap.now:
        why, until = "brake", cap.brake.lifts_at
    elif w.why == "watch" and not _is_late(cap, w):
        until = None              # when it gives up says nothing about the job
    return Rest(w.id, w.thread_id, why, since, w.what, until,
                can=("stop_waiting",) if w.owner_started else BOTH)


def _is_late(cap: Capture, w: Wait) -> bool:
    return w.until is not None and cap.now - w.until > LATE_AFTER


def sort_out(cap: Capture) -> Rests:
    """Pure: the same answer for the same copy."""
    found = Rests()
    threads = cap.threads.threads

    def ask(kind: str, key: str, tid: str, detail: str, since: float | None) -> None:
        ref = threads[tid]
        found.asks.append(WaitingItem(
            kind=kind, key=key, repo=ref.repo, thread_id=tid, title=waiting._title(ref),
            detail=detail, since=since, hidden=ref.repo in cap.hidden))

    for h in sorted(cap.held, key=lambda h: h.asked_at):
        if h.thread_id not in threads:
            continue
        if h.asks:
            ask("start_pick", f"start:{h.id}", h.thread_id, h.prompt, h.asked_at)
        else:
            found.starts.setdefault(h.thread_id, _start(h))

    for w in cap.waits:
        ref = threads.get(w.thread_id)
        if ref is None or w.thread_id in found.offers:
            continue
        rest = _wait(cap, w, w.since or ref.last_turn_at or cap.now)
        found.offers[w.thread_id] = rest
        if rest.why != "brake" and _is_late(cap, w):
            ask("late_wait", f"late:{w.thread_id}:{int(w.until or 0)}", w.thread_id, w.what, w.until or 0)
        elif w.asks_owner:
            # Never the time of this look: it would be a new one at every look.
            since = w.since or ref.last_turn_at
            ask("owner_wait", f"wait:{w.thread_id}:{int(since or 0)}", w.thread_id, w.what, since)
        else:
            found.waits[w.thread_id] = rest
    found.asks += [_notice(cap, n) for n in cap.notices.values()]
    return found


def _notice(cap: Capture, n: Notice) -> WaitingItem:
    """With no thread, also when it is about one: it is not what that session waits
    for, and the session keeps its own line."""
    title = f"{n.kind.title}: {n.name}" if n.name and n.name != n.repo else n.kind.title
    return WaitingItem(kind=waiting.NOTICE_OF[n.kind.group], key=n.key, repo=n.repo, title=title,
                       detail=n.text, since=n.since, hidden=n.repo in cap.hidden)
