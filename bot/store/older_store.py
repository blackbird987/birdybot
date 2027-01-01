"""The copy of what was said before the event log was there: ``older.db``.

One SQLite file in the data folder. ``scripts/older_copy.py`` fills it from
Discord, ``bot/discord/app_inbox.py`` reads it, and
``scripts/event_log_purge.py`` can empty a message in it. This module knows how
it is kept, and nothing of Discord: a message is an id and some JSON
(``bot/discord/older_form.py``).

Rules that must hold (docs/design/older-copy.md):

- Reading never makes, changes or keeps open the file, and never raises. No
  copy, half a copy and one that can't be read are all the same: None, and the
  bot asks Discord.
- One page and the place it was read to go in together, or not at all.
- ``covered`` only goes up. A later try that stops or fails takes nothing away.
- A purged message keeps its ids and its mark, so copying again leaves it empty.
"""

from __future__ import annotations

import contextlib
import json
import logging
import os
import sqlite3
import time
from collections.abc import Iterable, Iterator, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from urllib.parse import quote

from bot import config

log = logging.getLogger(__name__)

SCHEMA_VERSION = 1
# The one that reads is somebody waiting for a page, and Discord can answer too.
READ_TIMEOUT_SECS = 1.0
WRITE_TIMEOUT_SECS = 5.0

BUSY, COMPLETE, GONE, FAILED = "busy", "complete", "gone", "failed"

_SCHEMA = (
    # covered: everything below this id is in here. top, floor and at belong to the
    # stretch that is being copied: from top down to floor, going on before at.
    """CREATE TABLE threads (
        id INTEGER PRIMARY KEY,
        state TEXT NOT NULL,
        covered INTEGER,
        top INTEGER,
        floor INTEGER NOT NULL DEFAULT 0,
        at INTEGER,
        messages INTEGER NOT NULL DEFAULT 0,
        changed_at REAL NOT NULL,
        error TEXT,
        title TEXT NOT NULL DEFAULT '',
        project TEXT NOT NULL DEFAULT ''
    )""",
    """CREATE TABLE messages (
        thread_id INTEGER NOT NULL,
        id INTEGER NOT NULL,
        body TEXT NOT NULL,
        purged INTEGER NOT NULL DEFAULT 0,
        PRIMARY KEY (thread_id, id)
    ) WITHOUT ROWID""",
    "CREATE TABLE meta (key TEXT PRIMARY KEY, value TEXT NOT NULL) WITHOUT ROWID",
)
_THREAD = "id, state, covered, top, floor, at, messages, changed_at, error, title, project"


class StoreError(RuntimeError):
    """The file is not one this version can use. It is left as it is."""


@dataclass(frozen=True)
class Thread:
    id: int
    state: str
    covered: int | None
    top: int | None
    floor: int
    at: int | None
    messages: int
    changed_at: float
    error: str | None
    title: str
    project: str


@dataclass(frozen=True)
class Stored:
    id: int
    body: dict[str, Any]
    purged: bool = False


@dataclass(frozen=True)
class Batch:
    """Up to so many messages before an id, newest first."""
    me: int
    messages: list[Stored]


def path() -> Path:
    """Worked out each time and no constant, so that whoever points the data
    folder at a scratch one never opens the owner's conversations."""
    return config.DATA_DIR / "older.db"


def lock_path() -> Path:
    return config.DATA_DIR / "older.lock"


# --- One at a time ---


class InUse(RuntimeError):
    """Another process has the lock."""


@contextlib.contextmanager
def only_one(file: Path) -> Iterator[None]:
    """Held by this process, and free again when it is gone, however it ends."""
    fd = os.open(file, os.O_CREAT | os.O_RDWR, 0o600)
    try:
        try:
            if os.name == "nt":
                import msvcrt
                msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            raise InUse from None
        yield
    finally:
        os.close(fd)


# --- Writing: only the scripts ---


def _private(file: Path) -> None:
    """0600 before there is anything in it. SQLite gives its side files the mode
    of this one."""
    os.close(os.open(file, os.O_CREAT | os.O_RDWR, 0o600))
    for name in (file, Path(f"{file}-wal"), Path(f"{file}-shm")):
        if name.exists():
            os.chmod(name, 0o600)


class Writer:
    """The one connection that writes. Open for a whole run, which keeps the purge
    out as well: that one wants the file to itself."""

    def __init__(self, file: Path) -> None:
        _private(file)
        self._conn = sqlite3.connect(file, isolation_level=None, timeout=WRITE_TIMEOUT_SECS)
        try:
            self._ready(file)
        except sqlite3.Error as exc:
            self._conn.close()
            raise StoreError(f"{file.name} can't be used ({type(exc).__name__})") from None
        except BaseException:
            self._conn.close()
            raise

    def _ready(self, file: Path) -> None:
        # Asked before anything that writes, so a newer file stays as it is.
        version = self._conn.execute("PRAGMA user_version").fetchone()[0]
        tables = self._conn.execute("SELECT count(*) FROM sqlite_master").fetchone()[0]
        if version != SCHEMA_VERSION and (version or tables):
            raise StoreError(f"{file.name} has version {version}, this one knows {SCHEMA_VERSION}")
        if version and self._conn.execute("PRAGMA quick_check(1)").fetchone()[0] != "ok":
            raise StoreError(f"{file.name} is damaged")
        self._conn.execute("PRAGMA journal_mode = WAL")
        self._conn.execute("PRAGMA synchronous = NORMAL")
        if version == 0:
            with self._whole():
                for statement in _SCHEMA:
                    self._conn.execute(statement)
                self._conn.execute(f"PRAGMA user_version = {SCHEMA_VERSION}")

    @contextlib.contextmanager
    def _whole(self) -> Iterator[None]:
        self._conn.execute("BEGIN IMMEDIATE")
        try:
            yield
            self._conn.execute("COMMIT")
        except BaseException:
            with contextlib.suppress(sqlite3.Error):
                self._conn.execute("ROLLBACK")
            raise

    def close(self) -> None:
        self._conn.close()

    def me(self) -> int | None:
        return read_me(self._conn)

    def set_me(self, id_: int) -> None:
        self._conn.execute("INSERT OR REPLACE INTO meta VALUES ('me', ?)", (str(id_),))

    def threads(self) -> dict[int, Thread]:
        return read_threads(self._conn)

    def thread(self, id_: int) -> Thread | None:
        row = self._conn.execute(f"SELECT {_THREAD} FROM threads WHERE id = ?", (id_,)).fetchone()
        return Thread(*row) if row else None

    def keep(self, id_: int, messages: Iterable[tuple[int, str]], *, top: int, floor: int, at: int, done: bool,
             title: str, project: str) -> int:
        """One page, and how far the stretch is now. How many were new."""
        with self._whole():
            before = self._conn.total_changes
            self._conn.executemany("INSERT OR IGNORE INTO messages (thread_id, id, body) VALUES (?, ?, ?)",
                                   ((id_, message, body) for message, body in messages))
            new = self._conn.total_changes - before
            self._conn.execute(
                "INSERT INTO threads (id, state, covered, top, floor, at, messages, changed_at, title, project)"
                " VALUES (:id, :state, :covered, :top, :floor, :at, :new, :now, :title, :project)"
                " ON CONFLICT (id) DO UPDATE SET state = :state, top = :top, floor = :floor, at = :at,"
                " covered = CASE WHEN :covered IS NULL THEN covered ELSE max(ifnull(covered, 0), :covered) END,"
                " messages = messages + :new, changed_at = :now, error = NULL, title = :title, project = :project",
                {"id": id_, "state": COMPLETE if done else BUSY, "covered": top if done else None, "top": top,
                 "floor": floor, "at": at, "new": new, "now": time.time(), "title": title, "project": project})
        return new

    def refused(self, id_: int, state: str, error: str, *, title: str, project: str) -> None:
        """It could not be read (on). What is in here of it stays, and counts."""
        self._conn.execute(
            "INSERT INTO threads (id, state, changed_at, error, title, project) VALUES (?, ?, ?, ?, ?, ?)"
            " ON CONFLICT (id) DO UPDATE SET state = excluded.state, changed_at = excluded.changed_at, error = excluded.error",
            (id_, state, time.time(), error, title, project))


# --- Reading ---


def read_me(conn: sqlite3.Connection) -> int | None:
    row = conn.execute("SELECT value FROM meta WHERE key = 'me'").fetchone()
    return int(row[0]) if row else None


def read_threads(conn: sqlite3.Connection) -> dict[int, Thread]:
    return {row[0]: Thread(*row) for row in conn.execute(f"SELECT {_THREAD} FROM threads")}


@contextlib.contextmanager
def reading(file: Path) -> Iterator[sqlite3.Connection]:
    """One connection and one read transaction. ``FileNotFoundError`` when there
    is no copy, ``StoreError`` or ``sqlite3.Error`` when it is no good."""
    if not file.exists():
        raise FileNotFoundError(file.name)
    conn = sqlite3.connect(f"file:{quote(str(file))}?mode=ro", uri=True,
                           timeout=READ_TIMEOUT_SECS, isolation_level=None)
    try:
        conn.execute("BEGIN")
        if conn.execute("PRAGMA user_version").fetchone()[0] != SCHEMA_VERSION:
            raise StoreError("another version, or not finished")
        yield conn
    finally:
        conn.close()


# Why the copy could not be read, as far as the log was told.
_told: set[str] = set()


@contextlib.contextmanager
def _asked() -> Iterator[sqlite3.Connection | None]:
    """The copy, or None. Whatever goes wrong while it is read ends the block."""
    conn = None
    try:
        with reading(path()) as conn:
            yield conn
        _told.clear()
    except FileNotFoundError:
        yield None
    except (StoreError, sqlite3.Error, OSError, ValueError, TypeError) as exc:
        why = type(exc).__name__
        if why not in _told:
            _told.add(why)
            log.warning("The copy of the older conversations can't be read (%s), so they come from Discord", why)
        if conn is None:
            yield None


# Longer than copying one conversation takes, with every wait Discord asks for.
_COPY_TAKES_SECS = 3600


def _reaches(thread: Thread, limit: int | None) -> bool:
    """Whether it was read from Discord up to there."""
    return thread.covered is not None and (limit is None or thread.covered >= limit)


def _covers(thread: Thread, limit: int | None, since: float | None) -> bool:
    if _reaches(thread, limit):
        return True
    if thread.state == GONE:
        return thread.messages > 0
    # It went on after it was copied. The log ran by then, so whatever was said
    # since is in there, and between the copy and its first event there is nothing.
    return thread.state == COMPLETE and since is not None and thread.changed_at - _COPY_TAKES_SECS >= since


def batch(thread_id: int, before: int, count: int, *, limit: int | None = None, since: float | None = None,
          whatever: bool = False) -> Batch | None:
    """The messages right before an id, or None when the copy does not cover the
    thread up to ``limit`` (None: the thread has nothing in the log). ``since``: when
    the log itself began.

    ``whatever``: also when it does not cover it. For a thread Discord no longer has.
    """
    found = None
    with _asked() as conn:
        if conn is None:
            return None
        row = conn.execute(f"SELECT {_THREAD} FROM threads WHERE id = ?", (thread_id,)).fetchone()
        me = read_me(conn)
        if row is None or me is None:
            return None
        thread = Thread(*row)
        if not (_covers(thread, limit, since) or whatever and thread.messages):
            return None
        if thread.covered is not None and thread.state != GONE:
            before = min(before, thread.covered)    # above that there can be a hole yet
        found = Batch(me, [Stored(id_, json.loads(body), bool(purged)) for id_, body, purged in conn.execute(
            "SELECT id, body, purged FROM messages WHERE thread_id = ? AND id < ? ORDER BY id DESC LIMIT ?",
            (thread_id, before, count))])
    return found


@dataclass(frozen=True)
class Span:
    """The messages next to a place, oldest first."""
    me: int
    messages: list[Stored]
    # Whether the copy has more before these, and after them.
    above: bool
    below: bool
    # Nothing was said after the last one that is not in the log.
    whole: bool


def span(thread_id: int, at: int, before: int, after: int, *, limit: int | None = None,
         since: float | None = None) -> Span | None:
    """So many messages up to an id, that one included, and so many after it. None when
    there can be a hole next to them. ``limit`` and ``since`` as in ``batch``."""
    found = None
    with _asked() as conn:
        if conn is None:
            return None
        row = conn.execute(f"SELECT {_THREAD} FROM threads WHERE id = ?", (thread_id,)).fetchone()
        me = read_me(conn)
        if row is None or me is None:
            return None
        thread = Thread(*row)
        ends = [n for n in (limit, None if thread.state == GONE else thread.covered) if n is not None]
        end = min(ends, default=2**63 - 1)
        if thread.state != GONE and thread.covered is None or at >= end:
            return None
        rows = conn.execute("SELECT id, body, purged FROM messages WHERE thread_id = ? AND id <= ? ORDER BY id DESC LIMIT ?",
                            (thread_id, at, before + 1)).fetchall()
        more = conn.execute("SELECT id, body, purged FROM messages WHERE thread_id = ? AND id > ? AND id < ? ORDER BY id LIMIT ?",
                            (thread_id, at, end, after + 1)).fetchall()
        found = Span(me, [Stored(id_, json.loads(body), bool(purged)) for id_, body, purged in rows[:before][::-1] + more[:after]],
                     len(rows) > before, len(more) > after,
                     _reaches(thread, limit) or thread.state != GONE and _covers(thread, limit, since))
    return found


def covers(thread_id: int, limit: int | None, since: float | None) -> bool:
    """Whether a page right before ``limit`` comes out of the copy."""
    found = False
    with _asked() as conn:
        if conn is not None and read_me(conn) is not None:
            row = conn.execute(f"SELECT {_THREAD} FROM threads WHERE id = ?", (thread_id,)).fetchone()
            found = row is not None and _covers(Thread(*row), limit, since)
    return found


def threads() -> dict[int, Thread] | None:
    """How far the copy is with every conversation. None: there is no copy to read."""
    found = None
    with _asked() as conn:
        if conn is not None and read_me(conn) is not None:
            found = read_threads(conn)
    return found


@dataclass(frozen=True)
class Along:
    """Some messages with what stands between and next to them, oldest first."""
    me: int
    messages: list[Stored]
    # Whether the copy has more before these, and after them.
    above: bool
    below: bool


def along(thread_id: int, ids: Sequence[int], side: int) -> Along | None:
    """These messages as they are now, everything between them, and so many more on
    both sides. Without what was purged. None when one of them is not there, or not
    any more."""
    found = None
    with _asked() as conn:
        if conn is None:
            return None
        row = conn.execute(f"SELECT {_THREAD} FROM threads WHERE id = ?", (thread_id,)).fetchone()
        me = read_me(conn)
        if row is None or me is None or not ids:
            return None
        thread = Thread(*row)
        # Above that there can be a hole yet, as in ``batch``.
        end = thread.covered if thread.covered is not None and thread.state != GONE else 2**63 - 1

        def read(which: str, *values: int) -> list[tuple[int, str]]:
            return conn.execute("SELECT id, body FROM messages WHERE thread_id = ? AND NOT purged AND id < ? AND " + which,
                                (thread_id, end, *values)).fetchall()

        here = read("id BETWEEN ? AND ? ORDER BY id", ids[0], ids[-1])
        if not {row[0] for row in here}.issuperset(ids):
            return None
        before = read("id < ? ORDER BY id DESC LIMIT ?", ids[0], side + 1)
        after = read("id > ? ORDER BY id LIMIT ?", ids[-1], side + 1)
        found = Along(me, [Stored(id_, json.loads(body)) for id_, body in before[:side][::-1] + here + after[:side]],
                      len(before) > side, len(after) > side)
    return found


def purged(thread_id: int) -> frozenset[int]:
    """The messages of a thread that were emptied by hand. Not known when the copy
    can't be read."""
    found: frozenset[int] = frozenset()
    with _asked() as conn:
        if conn is not None:
            found = frozenset(row[0] for row in conn.execute(
                "SELECT id FROM messages WHERE thread_id = ? AND purged", (thread_id,)))
    return found
