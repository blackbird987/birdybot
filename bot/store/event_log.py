"""Append-only log of what happens in each thread (docs/design/event-log.md).

One SQLite file, ``DATA_DIR/events.db``, one row per event: what a person said,
what the engine sent (whole, before it is cut for Discord), cards, buttons,
edits, deletions, taps and run progress. Only the own app's server reads it
(``bot/app_server/events.py``, read-only), so nothing in Discord depends on it.

Rules that must hold:

- Inert until ``start()``. Only ``bot/app.py`` calls that, so importing this
  module, a harness or a script never creates the file.
- ``record()`` never raises and never waits on the disk. It puts the event on a
  bounded queue; one daemon thread owns the only write connection. When the
  queue is full the event is dropped and counted, and a ``gap`` event says how
  many are missing.
- Everything goes through ``redact_secrets`` before it is written. That happens
  on the writer thread, so a long result is not filtered twice on the event
  loop, and a filter that fails drops the event rather than storing it raw.
- The table refuses UPDATE and DELETE. An edit or a deletion of a message is a
  new event that points at its ``message_id``. The one way to take text out is
  ``scripts/event_log_purge.py``, by hand and with the bot stopped.

``id`` is the cursor: one sequence over every thread, so a reader resumes with
"everything after N".
"""

from __future__ import annotations

import contextlib
import json
import logging
import os
import sqlite3
import threading
import time
from collections import deque
from collections.abc import Iterator
from contextvars import ContextVar
from pathlib import Path
from typing import Any
from urllib.parse import quote

from bot.platform.redact import redact_secrets

log = logging.getLogger(__name__)

SCHEMA_VERSION = 1

# What the queue may hold while the disk is slow or refusing. The characters of
# the bodies are bounded as well as the events, because one result can be
# hundreds of kilobytes. ``data`` is small and not counted.
MAX_EVENTS = 20_000
MAX_CHARS = 16_000_000
BATCH_EVENTS = 200
# A write that fails is retried with the same batch, waiting this long at first
# and doubling up to the maximum.
RETRY_FIRST_SECS = 0.5
RETRY_MAX_SECS = 60.0
BUSY_TIMEOUT_MS = 5000
# The same problem is logged at most this often, so a full disk cannot flood
# bot.log (which sits on that same disk).
WARN_EVERY_SECS = 300.0

ACTORS = frozenset({"owner", "guest", "bot", "system", "peer"})

# On its own because scripts/event_log_purge.py takes it off and puts it back.
NO_UPDATE_TRIGGER = """CREATE TRIGGER events_no_update BEFORE UPDATE ON events
       BEGIN SELECT RAISE(ABORT, 'events is append-only'); END"""
_SCHEMA = (
    """CREATE TABLE events (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        ts REAL NOT NULL,
        thread_id TEXT NOT NULL,
        kind TEXT NOT NULL,
        actor TEXT NOT NULL,
        source TEXT NOT NULL,
        message_id TEXT,
        instance_id TEXT,
        body TEXT NOT NULL,
        data TEXT NOT NULL
    )""",
    "CREATE INDEX events_thread ON events (thread_id, id)",
    "CREATE INDEX events_message ON events (message_id) WHERE message_id IS NOT NULL",
    NO_UPDATE_TRIGGER,
    """CREATE TRIGGER events_no_delete BEFORE DELETE ON events
       BEGIN SELECT RAISE(ABORT, 'events is append-only'); END""",
)
_INSERT = (
    "INSERT INTO events (ts, thread_id, kind, actor, source, message_id,"
    " instance_id, body, data) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)"
)


class EventLogError(RuntimeError):
    """The log cannot be used. The bot runs without it."""


# --- Rate-limited warnings ---------------------------------------------------

_warned: dict[str, float] = {}


def warn(key: str, message: str, *args: Any, exc_info: bool = False) -> None:
    """Log a problem with the log itself. ``key`` names the problem: the same
    one is repeated at most once per ``WARN_EVERY_SECS``. Hook points use this
    too, since one that fails tends to fail on every message."""
    now = time.monotonic()
    last = _warned.get(key)
    if last is not None and now - last < WARN_EVERY_SECS:
        return
    _warned[key] = now
    log.warning("Event log: " + message, *args, exc_info=exc_info)


# --- What gets stored --------------------------------------------------------


def _clean(text: Any) -> str:
    """Redacted, and valid UTF-8 (a lone surrogate would fail the whole batch)."""
    if text is None:
        return ""
    out = redact_secrets(text if isinstance(text, str) else str(text))
    return out.encode("utf-8", "replace").decode("utf-8")


def _scrub(value: Any) -> Any:
    """``value`` as plain JSON types with every string redacted."""
    if value is None or isinstance(value, (bool, int, float)):
        return value
    if isinstance(value, dict):
        return {_clean(k): _scrub(v) for k, v in value.items()}
    if isinstance(value, (list, tuple, set, frozenset)):
        return [_scrub(v) for v in value]
    return _clean(value)


def _ref(value: Any) -> str | None:
    return str(value) if value else None


def _row(event: tuple) -> tuple:
    ts, thread_id, kind, actor, source, message_id, instance_id, body, data = event
    return (
        ts, str(thread_id or ""), kind, actor, str(source or ""),
        _ref(message_id), _ref(instance_id), _clean(body),
        json.dumps(_scrub(data or {}), ensure_ascii=False),
    )


# --- The file ----------------------------------------------------------------


def _open(path: Path) -> sqlite3.Connection:
    """The write connection, with the schema in place and the file private.

    SQLite gives ``-wal`` and ``-shm`` the mode of the main file, so creating
    that one as 0600 first covers all three.
    """
    fd = os.open(path, os.O_CREAT | os.O_RDWR, 0o600)
    os.close(fd)
    for name in (path, Path(f"{path}-wal"), Path(f"{path}-shm")):
        if name.exists():
            os.chmod(name, 0o600)
    # Opened here so a bad file fails start(), then used by the writer alone.
    conn = sqlite3.connect(
        path, isolation_level=None, check_same_thread=False,
        timeout=BUSY_TIMEOUT_MS / 1000,
    )
    try:
        conn.execute("PRAGMA journal_mode = WAL")
        conn.execute("PRAGMA synchronous = NORMAL")
        version = conn.execute("PRAGMA user_version").fetchone()[0]
        if version > SCHEMA_VERSION:
            raise EventLogError(
                f"{path.name} has schema {version}, this bot knows {SCHEMA_VERSION}")
        if version == 0:
            conn.execute("BEGIN IMMEDIATE")
            for statement in _SCHEMA:
                conn.execute(statement)
            conn.execute(f"PRAGMA user_version = {SCHEMA_VERSION}")
            conn.execute("COMMIT")
    except BaseException:
        conn.close()
        raise
    return conn


def read_only(path: str | os.PathLike) -> sqlite3.Connection:
    """A connection of the caller's own, for a worker thread, that cannot write."""
    conn = sqlite3.connect(f"file:{quote(str(path))}?mode=ro", uri=True,
                           timeout=BUSY_TIMEOUT_MS / 1000, isolation_level=None)
    conn.row_factory = sqlite3.Row
    return conn


class _Writer:
    """The queue and the one thread that empties it into the file."""

    def __init__(self, path: Path) -> None:
        self._conn = _open(path)
        self._wal = Path(f"{path}-wal")
        self._cond = threading.Condition()
        self._queue: deque[tuple[tuple, int]] = deque()
        self._chars = 0
        self._dropped = 0
        # How many events were queued, and how many of those are in the file.
        self._queued = 0
        self._done = 0
        self._closing = False
        self._stop = threading.Event()  # wakes a writer that waits out a failure
        self._thread = threading.Thread(target=self._run, name="event-log", daemon=True)
        self._thread.start()

    # --- Any thread ---

    def put(self, event: tuple) -> None:
        size = len(event[7]) if isinstance(event[7], str) else 0
        with self._cond:
            if self._closing:
                return
            full = len(self._queue) >= MAX_EVENTS or self._chars + size > MAX_CHARS
            if full:
                self._dropped += 1
            else:
                gap = self._take_gap()
                if gap is not None:
                    self._queue.append((gap, 0))
                    self._queued += 1
                self._queue.append((event, size))
                self._queued += 1
                self._chars += size
                self._cond.notify_all()
        if full:
            warn("full", "queue is full, dropping events until it drains")

    def settled(self, timeout: float) -> bool:
        """Wait until all that is queued by now is in the file. Not for the event loop."""
        with self._cond:
            upto = self._queued
            self._cond.wait_for(lambda: self._done >= upto or self._closing, timeout)
            return self._done >= upto and not self._closing and not self._dropped

    def on_disk(self, timeout: float) -> bool:
        """``settled``, and then also safe from a power cut."""
        if not self.settled(timeout):
            return False
        try:
            fd = os.open(self._wal, os.O_RDONLY)
        except FileNotFoundError:
            return True  # SQLite has put it in the file itself, which it syncs
        try:
            os.fsync(fd)
        finally:
            os.close(fd)
        return True

    def close(self, timeout: float) -> None:
        with self._cond:
            self._closing = True
            self._cond.notify()
        self._stop.set()
        self._thread.join(timeout)
        if self._thread.is_alive():
            log.warning("Event log: still writing after %.1fs, %d event(s) may be lost",
                        timeout, len(self._queue))

    # --- Writer thread ---

    def _take_gap(self) -> tuple | None:
        """The pending ``gap`` event, if any. Call with the lock held."""
        if not self._dropped:
            return None
        count, self._dropped = self._dropped, 0
        return (time.time(), "", "gap", "system", "event_log", None, None, "",
                {"dropped": count})

    def _take(self) -> list[tuple] | None:
        """The next events in order, or None when closed and empty."""
        with self._cond:
            while not (self._queue or self._dropped or self._closing):
                self._cond.wait()
            batch: list[tuple] = []
            while self._queue and len(batch) < BATCH_EVENTS:
                event, size = self._queue.popleft()
                self._chars -= size
                batch.append(event)
            if not self._queue:
                # Whatever was dropped came after everything just taken.
                gap = self._take_gap()
                if gap is not None:
                    batch.append(gap)
                    self._queued += 1
            return batch or None

    def _rows(self, batch: list[tuple]) -> list[tuple]:
        rows = []
        for event in batch:
            try:
                rows.append(_row(event))
            except Exception:
                warn("row", "could not prepare a %s event, dropped", event[2], exc_info=True)
                with self._cond:
                    self._dropped += 1
        return rows

    def _insert(self, rows: list[tuple]) -> None:
        self._conn.execute("BEGIN IMMEDIATE")
        try:
            self._conn.executemany(_INSERT, rows)
            self._conn.execute("COMMIT")
        except BaseException:
            with contextlib.suppress(sqlite3.Error):
                self._conn.execute("ROLLBACK")
            raise

    def _write(self, rows: list[tuple]) -> bool:
        """Commit ``rows``, retrying until it works. False: given up at close."""
        delay = RETRY_FIRST_SECS
        while True:
            closing = self._stop.is_set()
            try:
                self._insert(rows)
                return True
            except Exception as exc:
                warn("write", "write failed (%s: %s), will retry", type(exc).__name__, exc)
            if closing:
                return False
            self._stop.wait(delay)
            delay = min(delay * 2, RETRY_MAX_SECS)

    def _run(self) -> None:
        try:
            while (batch := self._take()) is not None:
                rows = self._rows(batch)
                if rows and not self._write(rows):
                    log.warning("Event log: closed with %d event(s) unwritten",
                                len(rows) + len(self._queue))
                    break
                with self._cond:
                    self._done += len(batch)
                    self._cond.notify_all()
        except Exception:
            log.exception("Event log: the writer stopped, nothing more is recorded")
            with self._cond:
                self._closing = True
                self._cond.notify_all()
        finally:
            with contextlib.suppress(Exception):
                self._conn.close()


# --- Public API --------------------------------------------------------------

_writer: _Writer | None = None


def start(path: str | os.PathLike) -> None:
    """Open the log. Raises when the file cannot be used; a second call is a no-op."""
    global _writer
    if _writer is None:
        _writer = _Writer(Path(path))


def active() -> bool:
    return _writer is not None


def settled(timeout: float) -> bool:
    """Whether everything recorded by now is in the file, waiting at most ``timeout``
    seconds for it. False too when the log is off or lost something. Not for the loop."""
    writer = _writer
    return writer is not None and writer.settled(timeout)


def on_disk(timeout: float) -> bool:
    """Whether everything recorded by now would outlive a power cut, waiting at most
    ``timeout`` seconds and the disk's own time for it. SQLite does not see to that
    after every batch. Only for what stands nowhere else: the caller waits."""
    writer = _writer
    try:
        return writer is not None and writer.on_disk(timeout)
    except OSError:
        warn("sync", "could not be synced", exc_info=True)
        return False


def stop(timeout: float = 5.0) -> None:
    """Write out what is queued and close, waiting at most ``timeout`` seconds."""
    global _writer
    writer, _writer = _writer, None
    if writer is not None:
        writer.close(timeout)


def record(
    kind: str, thread_id: str | None, body: str = "", *,
    actor: str = "bot", source: str = "",
    message_id: str | None = None, instance_id: str | None = None,
    data: dict | None = None,
) -> None:
    """Queue one event. Does nothing before ``start()``, and never raises.

    ``body`` is the text as the engine or the person wrote it; everything
    structured goes in ``data``, which must not be changed by the caller after
    this returns.
    """
    writer = _writer
    if writer is None:
        return
    try:
        if actor not in ACTORS:
            raise ValueError(f"unknown actor {actor!r}")
        if instance_id is None and kind != "inbound":
            instance_id = _run_here()
        writer.put((time.time(), thread_id, kind, actor, source, message_id,
                    instance_id, body or "", data))
    except Exception:
        warn("record", "could not queue a %s event", kind, exc_info=True)


# --- of_run() ----------------------------------------------------------------


class _Run:
    __slots__ = ("id",)

    def __init__(self, id_: str | None) -> None:
        self.id = id_


_run: ContextVar[_Run | None] = ContextVar("event_log_run", default=None)


@contextlib.contextmanager
def of_run(instance_id: str | None = None) -> Iterator[None]:
    """What the bot sends in here belongs to one run, also a line that does not say so.

    Whoever starts the run opens the block, before there is an id, and
    ``name_run()`` fills it in. What starts a turn (``inbound``) is never tied to
    it. A task that outlives the block is on its own again.
    """
    run = _Run(instance_id)
    token = _run.set(run)
    try:
        yield
    finally:
        run.id = None
        _run.reset(token)


def name_run(instance_id: str) -> None:
    if (run := _run.get()) is not None:
        run.id = instance_id


def _run_here() -> str | None:
    run = _run.get()
    return run.id if run is not None else None


# --- covered() ---------------------------------------------------------------


class _Cover:
    __slots__ = ("open",)

    def __init__(self) -> None:
        self.open = True


_cover: ContextVar[_Cover | None] = ContextVar("event_log_cover", default=None)


@contextlib.contextmanager
def covered() -> Iterator[None]:
    """Messages sent in here are pieces of an event the caller records itself.

    ``RecordingMessenger`` stays quiet inside the block; ``record()`` does not.
    A task started inside inherits the contextvar, so the block closes its own
    marker on exit: that task's later messages are recorded again.
    """
    cover = _Cover()
    token = _cover.set(cover)
    try:
        yield
    finally:
        cover.open = False
        _cover.reset(token)


def is_covered() -> bool:
    cover = _cover.get()
    return cover is not None and cover.open
