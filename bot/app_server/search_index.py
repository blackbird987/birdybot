"""Keeps the index of the search in step with what it is made from.

One thread of its own, that starts when the app's port opens for the first time.
It reads the event log first and then the old conversations, newest first, and
after that only what is new. Nobody waits for it: it looks when it is told to
(``wake``), and a question gives it a moment and then goes on with what is there.

It must not slow the bot down. Its work is mostly Python, and only one thread at a
time runs that, so it gives way after every few milliseconds. Nor may it hold up a
stop, so it looks at every message whether it has to.

Design note: ``docs/design/search.md``.
"""

from __future__ import annotations

import contextlib
import logging
import os
import sqlite3
import sys
import threading
import time
from collections import OrderedDict
from collections.abc import Callable, Mapping
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Literal, Protocol

from bot.app_server.events import EventReader, LogUnavailable
from bot.app_server.inbox import OldMessage
from bot.app_server.older import MAX_ID
from bot.app_server.search_words import fold, visible
from bot.app_server.thread_fold import COLUMNS, WANTED, Item, ThreadFold, join_pieces
from bot.platform.redact import redact_secrets
from bot.store import older_store, search_store
from bot.store.search_store import LOG, OLD, OldThread, Row

log = logging.getLogger(__name__)

# How long it works before it lets the others go first, and for how long.
WORK_SECS = 0.003
REST_SECS = 0.001
# A thread that waits for the processor while it holds Python's lock holds up the
# bot, so it goes only a little to the back.
NICE = 5
STOP_SECS = 1.0
# One transaction holds about this much text, or one conversation.
BATCH_CHARS = 1_000_000
# From here on it says how far it is, and a question does not wait for it.
MUCH = 3_000
FOLDS_CHARS = 4_000_000


class OldReader(Protocol):
    """The part of ``Inbox`` that knows what is in a stored message."""

    def old_said(self, kept, me: int, sent: Mapping[str, str], go_on: Callable[[], None]) -> list[OldMessage]: ...  # noqa: ANN001


Sent = Mapping[int, Mapping[str, str]]


@dataclass(frozen=True)
class State:
    """What a search can count on now."""
    # How far the first time is, in hundredths. None: everything is in there.
    percent: int | None = 0
    log: bool = True
    old: Literal["whole", "partly", "missing"] = "whole"
    # It could not be written. What is in there still counts.
    broken: bool = False


class Stopped(Exception):
    """Whoever asked for this does not want it any more."""


class _AnotherLog(Exception):
    """The index is of a log that is not there any more."""


class Folds:
    """What the conversations in the log say now, for the ones asked about last. For
    one thread at a time."""

    def __init__(self, events: EventReader, room: int = FOLDS_CHARS) -> None:
        self._events = events
        self._room = room
        self._folds: OrderedDict[int, ThreadFold] = OrderedDict()
        self._of: tuple[int, int] = (0, 0)

    def get(self, thread: int, *, seen_to: int = 0, go_on: Callable[[], None] = lambda: None) -> ThreadFold:
        """Up to date. ``changed`` has what came after the event ``seen_to``."""
        fold_ = self._folds.pop(thread, None)
        with self._events.connection() as conn:
            latest = conn.execute("SELECT COALESCE(MAX(id), 0) FROM events").fetchone()[0]
            first = conn.execute("SELECT id, ts FROM events ORDER BY id LIMIT 1").fetchone() or (0, 0)
            if first != self._of or fold_ is not None and latest < fold_.last:
                self._folds.clear()
                self._of, fold_ = first, None
            fold_ = fold_ or ThreadFold()
            rows = conn.execute(f"SELECT {COLUMNS} FROM events WHERE thread_id = ? AND id > ? AND {WANTED} ORDER BY id",
                                (str(thread), fold_.last)).fetchall()
        for row in rows:
            if row[0] > seen_to >= fold_.last:
                fold_.changed.clear()
            fold_.add(row)
            go_on()
        if fold_.last <= seen_to:
            fold_.changed.clear()
        self._folds[thread] = fold_
        while len(self._folds) > 1 and sum(f.chars for f in self._folds.values()) > self._room:
            self._folds.popitem(last=False)
        return fold_


def text_of(item: Item, *, as_logged: bool = False) -> str:
    """The words of something in the log, as they are on the screen. Filtered once
    more: a key can have been stored after it was logged. ``as_logged`` leaves that
    out, for a look that nobody hears about."""
    return "\n".join(visible(part if as_logged else redact_secrets(part)) for part in item.parts if part.strip())


class Index:
    """``start``, ``wake``, ``wait`` and ``stop`` are for the event loop, and
    everything else is for the thread."""

    def __init__(self, file: Path, events: EventReader, old: OldReader) -> None:
        self.file = file
        self._events = events
        self._old = old
        self._folds = Folds(events)
        self._sent: Sent = {}
        self._thread: threading.Thread | None = None
        self._writer: search_store.Writer | None = None
        self._inode = 0
        self._news = threading.Condition()
        self._asked = self._done = 0        # the last look somebody asked for, and the last one that is over
        self._stopping = False
        self._began = 0.0
        self._state = State()

    @property
    def state(self) -> State:
        return self._state

    # --- From the loop ---

    def wake(self, sent: Sent) -> int:
        """Look what is new. Starts the thread the first time. The number is for ``wait``."""
        with self._news:
            if self._stopping:
                return self._asked
            self._sent = sent
            self._asked += 1
            self._news.notify_all()
            if self._thread is None:
                self._thread = threading.Thread(target=self._run, name="app-search-index", daemon=True)
                self._thread.start()
            return self._asked

    def wait(self, number: int, secs: float) -> None:
        """In a worker: until that look at the log is over, or this long."""
        with self._news:
            self._news.wait_for(lambda: self._done >= number or self._stopping or self._state.percent is not None, secs)

    def stop(self) -> threading.Thread | None:
        """At once. The thread is over within a second, for whoever wants to know."""
        with self._news:
            self._stopping = True
            self._news.notify_all()
        if self._writer is not None:
            self._writer.interrupt()
        return self._thread

    # --- The thread ---

    def _run(self) -> None:
        if sys.platform == "linux":
            with contextlib.suppress(OSError):
                os.setpriority(os.PRIO_PROCESS, threading.get_native_id(), NICE)
        looked = 0
        try:
            while True:
                with self._news:
                    self._news.wait_for(lambda: self._stopping or self._asked > looked)
                    if self._stopping:
                        return
                    looked = self._asked
                self._look()
                with self._news:
                    self._done = max(self._done, looked)
                    self._news.notify_all()
        except Stopped:
            pass
        finally:
            self._close()

    def _look(self) -> None:
        """One time over everything. Never raises, except ``Stopped``."""
        for first in (True, False):
            try:
                self._began = time.perf_counter()
                self._open()
                readable = self._read_log()
                self._read_old(readable)
                self._state = replace(self._state, percent=None, broken=False)
                return
            except Stopped:
                raise
            except _AnotherLog as exc:
                self._throw_away("it was of another event log")
                if not first:       # it could not be taken away
                    self._fail(exc)
            except (search_store.Unfit, sqlite3.Error, OSError) as exc:
                self._give_way()
                self._close()
                if first and search_store.is_damage(exc):
                    self._throw_away(f"it can't be used, {type(exc).__name__}")
                    continue
                self._fail(exc)
                return
            except Exception as exc:
                self._give_way()
                self._close()
                self._fail(exc)
                return

    def _fail(self, exc: BaseException) -> None:
        if not self._state.broken:
            log.warning("App: the index of the search could not be written (%s). Trying again at the next search.",
                        type(exc).__name__)
        self._state = replace(self._state, broken=True)

    def _throw_away(self, why: str) -> None:
        self._close()
        self._state = replace(self._state, percent=0)
        log.info("App: making the index of the search again (%s)", why)
        with contextlib.suppress(OSError):
            search_store.remove(self.file)

    def _open(self) -> None:
        there = self.file.stat().st_ino if self.file.exists() else 0
        if self._writer is not None and there == self._inode:
            return
        self._close()
        if not there:
            search_store.remove(self.file)      # what an earlier one left next to it
        self._writer = search_store.Writer(self.file)
        self._folds = Folds(self._events)       # they know what is in the file, not in this one
        self._inode = self.file.stat().st_ino

    def _close(self) -> None:
        writer, self._writer = self._writer, None
        if writer is not None:
            writer.close()

    def _give_way(self) -> None:
        """At every message. Lets the others go first, and ends when it has to."""
        if self._stopping:
            raise Stopped
        now = time.perf_counter()
        if now - self._began >= WORK_SECS:
            time.sleep(REST_SECS)
            self._began = time.perf_counter()

    def _left(self, done: float, of: float, low: int, high: int) -> None:
        if self._state.percent is not None:
            self._state = replace(self._state, percent=min(99, low + int((high - low) * done / max(of, 1))))

    # --- The log ---

    def _read_log(self) -> bool:
        """Whether there is a log to read. The place it reached moves at the end only,
        so a stop halfway costs no more than reading a part again."""
        assert self._writer is not None
        meta = self._writer.meta()
        reached = meta.get("reached", 0)
        try:
            with self._events.connection() as conn:
                latest = conn.execute("SELECT COALESCE(MAX(id), 0) FROM events").fetchone()[0]
                first = conn.execute("SELECT ts FROM events ORDER BY id LIMIT 1").fetchone()
                of = {"log_start": int(first[0] * 1000) if first else 0, "log_file": self._events.inode() % 2**62}
                if "log_file" in meta and (latest < reached or any(meta[k] != v for k, v in of.items() if reached)):
                    raise _AnotherLog
                threads = [int(row[0]) for row in conn.execute(
                    f"SELECT thread_id FROM events WHERE id > ? AND id <= ? AND {WANTED}"
                    " GROUP BY thread_id ORDER BY MAX(id) DESC", (reached, latest)) if str(row[0]).isdigit()]
            much = "built" not in meta or latest - reached > MUCH
            self._state = replace(self._state, percent=(self._state.percent or 0) if much else None)
            for n, thread in enumerate(threads):
                self._left(n, len(threads), 0, 15)
                self._put_thread(thread, reached)
        except LogUnavailable:
            self._state = replace(self._state, log=False)
            return False
        with self._writer.whole():
            self._writer.set_meta(reached=latest, **of)
        self._state = replace(self._state, log=True)
        return True

    def _put_thread(self, thread: int, reached: int) -> None:
        assert self._writer is not None
        now = self._folds.get(thread, seen_to=reached, go_on=self._give_way)
        changed = sorted(now.changed)
        rows = []
        for event in changed:
            self._give_way()
            item = now.said(event)
            if item is not None and (text := fold(text_of(item))):
                rows.append(Row(thread, LOG, event, item.ts, item.who, text))
        if changed:
            with self._writer.whole():
                self._writer.put(rows, self._writer.forget(LOG, changed))
        now.changed.clear()

    # --- Before the log ---

    def _read_old(self, had_log: bool) -> None:
        assert self._writer is not None
        kept = older_store.threads()
        if kept is None:
            self._state = replace(self._state, old="missing")
            with self._writer.whole():
                self._writer.set_meta(built=1)
            return
        usable = {id_: t for id_, t in kept.items() if t.messages and (
            t.covered is not None or t.state == older_store.GONE)}
        partly = any(t.covered is None and t.state != older_store.GONE for t in kept.values())
        self._state = replace(self._state, old="partly" if partly else "whole")
        there = self._writer.old_threads()
        gone = [id_ for id_ in there if id_ not in usable]
        new = [t for id_, t in usable.items() if there.get(id_) != as_kept(t)]
        new.sort(key=lambda t: t.top or t.id, reverse=True)
        total, done = sum(t.messages for t in new), 0
        if total > MUCH:
            self._state = replace(self._state, percent=max(self._state.percent or 0, 15))
        rows: list[Row] = []
        batch: list[older_store.Thread] = []
        chars = 0
        for thread in new:
            self._left(done, total, 15, 100)
            found = self._old_rows(thread)
            if found is None:
                # It could not be read now, and is new again the next time.
                self._state = replace(self._state, old="partly")
                continue
            rows += found
            batch.append(thread)
            done += thread.messages
            chars += sum(len(row.text) for row in found)
            if chars >= BATCH_CHARS or len(batch) >= 100:
                self._put_old(batch, rows)
                rows, batch, chars = [], [], 0
                if had_log and self._asked > self._done:
                    asked = self._asked
                    self._read_log()
                    with self._news:
                        self._done = max(self._done, asked)
                        self._news.notify_all()
        self._put_old(batch, rows)
        with self._writer.whole():
            for id_ in gone:
                self._writer.forget_old(id_)
                self._writer.drop_old(id_)
            self._writer.set_meta(built=1)

    def _old_rows(self, thread: older_store.Thread) -> list[Row] | None:
        self._give_way()
        batch = older_store.batch(thread.id, MAX_ID, thread.messages + 1, whatever=True)
        if batch is None:
            return None
        said = self._old.old_said([m for m in reversed(batch.messages) if not m.purged], batch.me,
                                  self._sent.get(thread.id, {}), self._give_way)
        rows = []
        for whole in join_pieces(said):
            self._give_way()
            if text := fold(visible(whole.text)):
                rows.append(Row(thread.id, OLD, whole.ids[0], whole.at, whole.who, text, whole.ids))
        return rows

    def _put_old(self, threads: list[older_store.Thread], rows: list[Row]) -> None:
        assert self._writer is not None
        if not threads:
            return
        self._give_way()
        with self._writer.whole():
            for thread in threads:
                self._writer.forget_old(thread.id)
            self._writer.put(rows)
            for thread in threads:
                self._writer.set_old(thread.id, as_kept(thread))


def as_kept(thread: older_store.Thread) -> OldThread:
    return OldThread(thread.changed_at, thread.covered, thread.messages)
