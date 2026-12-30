"""The lock that keeps the turns of one thread apart.

A drop-in for ``asyncio.Lock`` (``async with``, ``acquire``, ``release``,
``locked``) with three things a plain one cannot do, all for steering
(``bot/engine/steering.py``, ``docs/design/kill-steer.md``):

* **Order.** First come, first served, except that a waiting message the owner
  sent now goes ahead. The order is read when the lock is let go and not when a
  waiter joins, so a mark set before the waiter reached the lock counts too.
* **A direct handover.** ``release`` gives the lock to the next waiter in the same
  step. ``locked()`` is never False between two holders, and a waiting message is
  ``started`` from that step on: no tap can still cancel or change it.
* **A mark on whoever holds it.** An interrupt belongs to this holder. The next one
  is a new holder without the mark, so an interrupt can never hit the wrong turn.
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
from types import TracebackType
from typing import Protocol


class Entry(Protocol):
    """What the lock reads and writes on a waiting message (``PendingPrompt``)."""

    state: str
    # 0, or its turn among the ones sent now: the highest goes first.
    first: int


WAITING, HELD, STARTED, CANCELLED = "waiting", "held", "started", "cancelled"


@dataclass(eq=False)
class Holder:
    """One turn that has the lock."""

    entry: Entry | None = None
    interrupted: bool = False
    # What started it (``RequestContext.source``), "" for work with no message.
    source: str = ""
    # The stop that is under way for it, so that a second tap joins the first.
    stopping: asyncio.Future | None = None


@dataclass(eq=False)
class _Waiter:
    entry: Entry | None
    turn: asyncio.Future = field(repr=False)


class TurnLock:
    def __init__(self) -> None:
        self.holder: Holder | None = None
        self._waiters: list[_Waiter] = []
        # What people said to a turn that was interrupted before the session heard
        # it, with its uploads. The next message that runs takes it along.
        self.unheard: list[tuple[str, list[str]]] = []

    def locked(self) -> bool:
        return self.holder is not None

    async def acquire(self, entry: Entry | None = None) -> bool:
        if self.holder is None and not (entry is not None and entry.state == HELD):
            self._give(entry)
            return True
        waiter = _Waiter(entry, asyncio.get_running_loop().create_future())
        self._waiters.append(waiter)
        try:
            await waiter.turn
        except asyncio.CancelledError:
            if waiter in self._waiters:
                self._waiters.remove(waiter)
            elif waiter.turn.done() and not waiter.turn.cancelled():
                self.release()  # it was already ours, pass it on
            raise
        return True

    def release(self) -> None:
        if self.holder is None:
            raise RuntimeError("Lock is not acquired.")
        self.holder = None
        self.poke()

    def poke(self) -> None:
        """Give a free lock to whoever may go next. Also called when a message
        that was being changed may run again."""
        if self.holder is not None:
            return
        self._waiters = [w for w in self._waiters if not w.turn.done()]
        ready = [w for w in self._waiters if w.entry is None or w.entry.state != HELD]
        if not ready:
            return
        # max keeps the first of equals, so without a mark it is the oldest.
        waiter = max(ready, key=lambda w: w.entry.first if w.entry else 0)
        self._waiters.remove(waiter)
        self._give(waiter.entry)
        waiter.turn.set_result(None)

    def _give(self, entry: Entry | None) -> None:
        self.holder = Holder(entry)
        if entry is not None and entry.state == WAITING:
            entry.state = STARTED

    def interrupted(self) -> bool:
        """Whether the turn that has the lock was told to make room."""
        return self.holder is not None and self.holder.interrupted

    async def __aenter__(self) -> None:
        await self.acquire()

    async def __aexit__(self, kind: type[BaseException] | None, exc: BaseException | None,
                        tb: TracebackType | None) -> None:
        self.release()
