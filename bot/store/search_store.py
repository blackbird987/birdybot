"""The index of what was said, in a file of its own (``data/search.db``).

It holds no text one can read back in order, but enough to tell what was said, so
it is as private as the conversations themselves. It can be thrown away at any
time: everything in it comes from the event log and from the copy of the older
conversations, and it is made again from those. Whatever is wrong with the file,
the answer is the same one: away with it.

A row is one text as it stands on the screen. Its number is the time it was said,
in whole seconds, so the newest comes first without sorting and a place in the
list stays right while new messages come in.

The index can say "maybe" where the answer is no. What it finds is always read
again from where it came from (``bot/app_server/search.py``).

Design note: ``docs/design/search.md``.
"""

from __future__ import annotations

import contextlib
import os
import sqlite3
from collections.abc import Iterable, Iterator, Sequence
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import quote

# Also one up when what goes in is worked out in another way: the fold of a word,
# or the rules for what counts as said.
SCHEMA_VERSION = 1
WRITE_TIMEOUT_SECS = 2.0
READ_TIMEOUT_SECS = 0.5
# Seconds from Unix time to Discord's, and so to row number nought.
EPOCH_SECS = 1_420_070_400
MAX_ROW = 2**62

LOG, OLD = 0, 1

_SCHEMA = (
    "CREATE VIRTUAL TABLE words USING fts5(text, content='', contentless_delete=1, detail=none,"
    " tokenize='trigram case_sensitive 1')",
    # ids: every message of a text from before the log. place: its event, or its first message.
    """CREATE TABLE said (
        row INTEGER PRIMARY KEY,
        thread INTEGER NOT NULL,
        store INTEGER NOT NULL,
        place INTEGER NOT NULL,
        ids TEXT NOT NULL,
        who TEXT NOT NULL
    )""",
    "CREATE INDEX said_thread ON said (thread, row)",
    "CREATE UNIQUE INDEX said_place ON said (store, place)",
    # What was in the copy of an old conversation when it was read.
    """CREATE TABLE old (
        thread INTEGER PRIMARY KEY,
        changed_at REAL NOT NULL,
        covered INTEGER,
        messages INTEGER NOT NULL
    )""",
    "CREATE TABLE meta (key TEXT PRIMARY KEY, value INTEGER NOT NULL) WITHOUT ROWID",
)


@dataclass(frozen=True)
class Row:
    """One text to put in. ``ids`` only for what is from before the log."""
    thread: int
    store: int
    place: int
    at: float
    who: str
    text: str
    ids: tuple[int, ...] = ()


@dataclass(frozen=True)
class Found:
    row: int
    thread: int
    store: int
    place: int
    ids: tuple[int, ...]
    who: str


@dataclass(frozen=True)
class OldThread:
    changed_at: float
    covered: int | None
    messages: int


class Unfit(Exception):
    """The file is missing, not finished, of another version, or damaged."""


def files(file: Path) -> list[Path]:
    """It and what SQLite keeps next to it. No other name is ever used."""
    return [Path(f"{file}{end}") for end in ("", "-wal", "-shm", "-journal")]


def remove(file: Path) -> bool:
    """Whether there was anything. The main file first: without it the others mean
    nothing to SQLite, and a stop halfway leaves no index that says too much."""
    there = False
    for name in files(file):
        with contextlib.suppress(FileNotFoundError):
            name.unlink()
            there = True
    return there


def is_damage(exc: BaseException) -> bool:
    """Whether the file is the trouble, and not a lock or a full disk."""
    return isinstance(exc, Unfit) or (
        isinstance(exc, sqlite3.DatabaseError) and not isinstance(exc, sqlite3.OperationalError)
    ) or (isinstance(exc, sqlite3.OperationalError) and "no such" in str(exc))


class Writer:
    """The one connection that writes, for the thread of the index."""

    def __init__(self, file: Path) -> None:
        os.close(os.open(file, os.O_CREAT | os.O_RDWR, 0o600))
        for name in files(file):
            if name.exists():
                os.chmod(name, 0o600)
        self.conn = sqlite3.connect(file, isolation_level=None, timeout=WRITE_TIMEOUT_SECS, check_same_thread=False)
        try:
            self._ready()
        except BaseException:
            self.conn.close()
            raise

    def _ready(self) -> None:
        run = self.conn.execute
        version = run("PRAGMA user_version").fetchone()[0]
        if version != SCHEMA_VERSION and (version or run("SELECT count(*) FROM sqlite_master").fetchone()[0]):
            raise Unfit(f"version {version}")
        run("PRAGMA journal_mode = WAL")
        run("PRAGMA synchronous = NORMAL")
        run("PRAGMA cache_size = -8000")
        run("PRAGMA journal_size_limit = 16000000")
        if version == 0:
            with self.whole():
                for statement in _SCHEMA:
                    run(statement)
                run(f"PRAGMA user_version = {SCHEMA_VERSION}")

    @contextlib.contextmanager
    def whole(self) -> Iterator[None]:
        """All of it or nothing."""
        self.conn.execute("BEGIN IMMEDIATE")
        try:
            yield
            self.conn.execute("COMMIT")
        except BaseException:
            with contextlib.suppress(sqlite3.Error):
                self.conn.execute("ROLLBACK")
            raise

    def close(self) -> None:
        with contextlib.suppress(sqlite3.Error):
            self.conn.close()

    def interrupt(self) -> None:
        """From any thread: what it is doing now ends with an error."""
        with contextlib.suppress(sqlite3.Error):
            self.conn.interrupt()

    def meta(self) -> dict[str, int]:
        return read_meta(self.conn)

    def set_meta(self, **values: int) -> None:
        self.conn.executemany("INSERT OR REPLACE INTO meta VALUES (?, ?)", list(values.items()))

    def old_threads(self) -> dict[int, OldThread]:
        return read_old_threads(self.conn)

    # --- inside ``whole`` ---

    def forget(self, store: int, places: Iterable[int]) -> dict[int, int]:
        """Take these out. Their numbers by their place, to put them back under."""
        was = {}
        for place in places:
            found = self.conn.execute("SELECT row FROM said WHERE store = ? AND place = ?", (store, place)).fetchone()
            if found:
                was[place] = found[0]
        self._drop(was.values())
        return was

    def forget_old(self, thread: int) -> None:
        self._drop([row[0] for row in self.conn.execute(
            "SELECT row FROM said WHERE thread = ? AND store = ? ORDER BY row", (thread, OLD))])

    def _drop(self, rows: Iterable[int]) -> None:
        numbers = [(row,) for row in sorted(rows)]
        self.conn.executemany("DELETE FROM words WHERE rowid = ?", numbers)
        self.conn.executemany("DELETE FROM said WHERE row = ?", numbers)

    def put(self, rows: Iterable[Row], was: dict[int, int] | None = None) -> None:
        """In order of number: the index is written out again at every step back.
        ``was``: the numbers that some places had until now, and keep."""
        was = was or {}
        kept = set(was.values())
        numbered: dict[int, Row] = {}
        for row in rows:
            number = was.get(row.place)
            if number is None:
                number = max(1, int(row.at) - EPOCH_SECS)
                while number in numbered or number in kept or self._taken(number):
                    number += 1
            numbered[number] = row
        for number in sorted(numbered):
            row = numbered[number]
            self.conn.execute("INSERT INTO said VALUES (?, ?, ?, ?, ?, ?)", (
                number, row.thread, row.store, row.place, ",".join(map(str, row.ids)), row.who))
            self.conn.execute("INSERT INTO words (rowid, text) VALUES (?, ?)", (number, row.text))

    def _taken(self, number: int) -> bool:
        return self.conn.execute("SELECT 1 FROM said WHERE row = ?", (number,)).fetchone() is not None

    def set_old(self, thread: int, now: OldThread) -> None:
        self.conn.execute("INSERT OR REPLACE INTO old VALUES (?, ?, ?, ?)",
                          (thread, now.changed_at, now.covered, now.messages))

    def drop_old(self, thread: int) -> None:
        self.conn.execute("DELETE FROM old WHERE thread = ?", (thread,))


def read_meta(conn: sqlite3.Connection) -> dict[str, int]:
    return dict(conn.execute("SELECT key, value FROM meta"))


def read_old_threads(conn: sqlite3.Connection) -> dict[int, OldThread]:
    return {row[0]: OldThread(*row[1:]) for row in conn.execute("SELECT thread, changed_at, covered, messages FROM old")}


@contextlib.contextmanager
def reading(file: Path) -> Iterator[sqlite3.Connection]:
    """A connection for one question. ``Unfit`` when there is no index to ask."""
    if not file.is_file():
        raise Unfit("no file")
    conn = sqlite3.connect(f"file:{quote(str(file))}?mode=ro", uri=True, timeout=READ_TIMEOUT_SECS,
                           isolation_level=None, check_same_thread=False)
    try:
        if conn.execute("PRAGMA user_version").fetchone()[0] != SCHEMA_VERSION:
            raise Unfit("another version, or not finished")
        yield conn
    finally:
        conn.close()


def candidates(conn: sqlite3.Connection, match: str, *, before: int = MAX_ROW, threads: Sequence[int] | None = None,
               who: str | None = None, without: Sequence[int] = ()) -> Iterator[Found]:
    """What may hold the words, newest first, read as far as somebody asks for it.
    ``threads``: only in these. ``without``: not in these."""
    where, args = ["words MATCH ?", "words.rowid < ?"], [match, before]
    if threads is not None:
        if not threads:
            return
        where.append(f"said.thread IN ({','.join(str(int(t)) for t in threads)})")
    if without:
        where.append(f"said.thread NOT IN ({','.join(str(int(t)) for t in without)})")
    if who is not None:
        where.append("said.who = ?")
        args.append(who)
    for row, thread, store, place, ids, name in conn.execute(
            "SELECT said.row, said.thread, said.store, said.place, said.ids, said.who"
            " FROM words CROSS JOIN said ON said.row = words.rowid"
            f" WHERE {' AND '.join(where)} ORDER BY words.rowid DESC", args):
        yield Found(row, thread, store, place, tuple(int(i) for i in ids.split(",") if i), name)
