"""Reads the event log for the app. Read-only, on connections of its own.

Every read opens the file with ``mode=ro`` and closes it again, so nothing here
can write to the log, keep its write-ahead file from being cleaned up, or hold
on to a file that was replaced.

A page is one read transaction: its events, the ``gap`` and ``removed`` events
that fall inside it, and the newest id in the log. Read one by one, an event
that is written in between would fall in a hole: newer than the page, and older
than the place the app goes on from.

Design note: ``docs/design/event-log.md``.
"""

from __future__ import annotations

import contextlib
import json
import sqlite3
from collections.abc import Iterator
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath, PureWindowsPath
from typing import Any
from urllib.parse import quote

from bot.pictures import KINDS
from bot.platform.redact import redact_secrets
from bot.store.event_log import SCHEMA_VERSION
from bot.store.event_copies import fetched_id

TIMEOUT_SECS = 5.0
# The verdict on a run (bot/engine/nothing_new.py), and the runs it is about.
NOTHING_NEW = "nothing_new"
MAX_LIMIT = 500
# They change what is already there. They are no sign of life in a thread, and
# a closed one stays closed after them.
HOUSEKEEPING = frozenset({"edit", "delete", "buttons_removed", "expand", "collapse", "changed", "cancelled", "suggested",
                          NOTHING_NEW})
_SPOKEN = frozenset({"inbound", "result", "message", "card"})
# An event of its own for a message in Discord, and not for a change to one.
_SENT = _SPOKEN | {"file"}
# How far after its start a log can still name a message from before it.
_FIRST_ONES = 50
# What an event calls a picture when the bot has no copy that says so.
_PICTURE_ENDINGS = frozenset({".jpeg", *(f".{kind}" for kind in KINDS)})
# What the app opens as plain text. Not a page or a drawing: what is worth seeing
# of those is not how they are written. Those can be saved, like everything else.
_READ_ENDINGS = frozenset({
    ".md", ".txt", ".log", ".diff", ".patch", ".json", ".jsonl", ".csv", ".yaml", ".yml", ".toml",
    ".py", ".sh", ".js", ".ts", ".tsx", ".css", ".sql", ".ini", ".cfg", ".cs", ".rs", ".go", ".java",
})
_COLUMNS = "id, ts, thread_id, kind, actor, source, message_id, instance_id, body, data"

# A copy that Discord got later, or never will (bot/discord/late_copies.py). Like a
# ``gap`` it has no thread of its own, and it says in its data which one it is about.
COPIED = "copied"
IS_COPY_IN = f"thread_id = '' AND kind = '{COPIED}' AND instr(data, ?) > 0"

# They change or say more about something that is there already.
_ABOUT = ("edit", "delete", "changed", "cancelled", "tap", "buttons_removed", "expand", "collapse", NOTHING_NEW)


class LogUnavailable(Exception):
    """The log is off, missing, or from a newer version of the bot."""


@dataclass
class LogIndex:
    """What the log says about every thread, without its text."""
    started_at: float | None = None
    last_at: dict[str, float] = field(default_factory=dict)
    # The event with the last thing somebody said in the thread.
    last_said: dict[str, int] = field(default_factory=dict)
    # Threads whose last word was that the bot closed them, and when.
    closed_at: dict[str, float] = field(default_factory=dict)
    # The checks in a thread that found nothing new. What they sent is no news, and
    # a thread they closed again was closed all along.
    quiet: dict[str, set[str]] = field(default_factory=dict)

    def forget(self, thread: str) -> None:
        for facts in (self.last_at, self.last_said, self.closed_at):
            facts.pop(thread, None)

    def add(self, id_: int, ts: float, thread: str, kind: str, has_text: int, data: str | None,
            run: str | None, source: str) -> None:
        if self.started_at is None:
            self.started_at = ts
        if not thread or kind in HOUSEKEEPING:
            return
        facts = _json(data) if data else {}
        if kind == "inbound":
            # What it leads to is the news, or that it led to nothing.
            if source == "wake" and facts.get("prompt"):
                return
        elif run and run in self.quiet.get(thread, ()):
            return
        self.last_at[thread] = ts
        if kind == "closed" and facts.get("delivered") is not False:
            self.closed_at[thread] = ts
        elif kind != "closed":
            self.closed_at.pop(thread, None)
        if kind in _SPOKEN and has_text and not facts.get("prompt"):
            self.last_said[thread] = id_


@dataclass(frozen=True)
class Page:
    events: list[dict]
    next_after: int
    has_more: bool
    has_earlier: bool
    latest_id: int
    # What came after this page and changes something on it. Only for a page that is
    # shown apart from the newest: that one has it.
    later: list[dict] = field(default_factory=list)


@dataclass(frozen=True)
class Begin:
    """Where the log starts for one thread."""
    ts: float | None = None
    # Its first messages. One can be older than its event: a voice message is
    # written out first, and one that had to wait is logged when its turn comes.
    message_ids: frozenset[str] = frozenset()
    # And where the log starts at all.
    since: float | None = None


@dataclass(frozen=True)
class FileRef:
    """One picture or other file of one event, and what is needed to find it."""
    event_id: int
    at: int
    ts: float
    # Of the copy the bot made when it was sent, and of one it fetches later.
    ids: tuple[str, ...]
    # The messages in Discord it is in, together with the others of its event.
    message_ids: tuple[str, ...]
    on_a_card: bool
    # Of a page: whether the bot said, when it was sent, that its scripts may run.
    scripts: bool = False


def _json(text: str) -> dict:
    try:
        value = json.loads(text)
    except ValueError:
        return {}
    return value if isinstance(value, dict) else {}


def file_name(path: Any) -> str:
    """The last part of a path from either kind of machine."""
    return PureWindowsPath(PurePosixPath(str(path)).name).name


def copy_in(thread_id: str) -> str:
    """What ``IS_COPY_IN`` looks for: the thread as the log writes it down."""
    return json.dumps({"thread": thread_id})[1:-1]


def _again(value: Any) -> Any:
    """Redacted once more: a key that was stored later is hidden here too."""
    if isinstance(value, str):
        return redact_secrets(value) if value else value
    if isinstance(value, dict):
        return {k: _again(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_again(v) for v in value]
    return value


def _names(kind: str, facts: dict) -> list[str]:
    """The files of an event in order. A picture is known by its place here."""
    if kind == "file":
        files = facts.get("files")
        return [str(f.get("name") or "") if isinstance(f, dict) else ""
                for f in (files if isinstance(files, list) else [])]
    if kind == "inbound":
        attached = facts.get("attachments")
        return [str(name) for name in (attached if isinstance(attached, list) else [])]
    return [str(facts["image"])] if kind == "card" and facts.get("image") else []


def _copies(facts: dict, count: int, of: str = "pictures") -> dict[int, dict]:
    """The copies the log names, by their place. ``of``: ``copies`` has those of
    the files that are no picture."""
    kept = facts.get(of)
    return {p["at"]: p for p in (kept if isinstance(kept, list) else [])
            if isinstance(p, dict) and isinstance(p.get("at"), int) and 0 <= p["at"] < count}


def _pictures(kind: str, facts: dict, message_id: str | None) -> list[dict]:
    """``PictureInfo`` for each picture of an event. The id of a copy stays here.

    One from before the bot kept copies goes by the ending of its name, and only
    when it did get to Discord, the one place it can still come from.
    """
    names = _names(kind, facts)
    copies = _copies(facts, len(names))
    found = []
    for at, name in enumerate(names):
        copy = copies.get(at)
        if copy is None and not (message_id and PurePosixPath(name.lower()).suffix in _PICTURE_ENDINGS):
            continue
        sides = [copy.get(side) if copy else None for side in ("width", "height")]
        known = all(isinstance(side, int) and side > 0 for side in sides)
        found.append({"at": at} | (dict(zip(("width", "height"), sides, strict=True)) if known else {}))
    return found


def _files(facts: dict, shown: list[dict], message_id: str | None) -> list[dict]:
    """``FileInfo`` for each file the bot sent. ``open`` says what the app can do
    with one: nothing for a picture, which is shown, and nothing for one that never
    got to Discord and has no copy either. That something is a page is said by the
    copy the bot made of it, and never by its name or by what the log says it is."""
    files = [f for f in facts["files"] if isinstance(f, dict)]
    copies = _copies(facts, len(files), "copies")
    seen = {p["at"] for p in shown}
    found = []
    for at, file in enumerate(files):
        name = file_name(file.get("name") or "")
        copy = copies.get(at)
        info = {k: v for k, v in file.items() if k not in ("open", "scripts")} | {"name": name}
        if (copy or {}).get("kind") == "page":
            # One that did not get out is not there either: its copy was dropped.
            if facts.get("delivered") is not False or facts.get("late") is True:
                info["open"] = "page"
        elif at not in seen and (copy or message_id):
            reads = PurePosixPath(name.lower()).suffix in _READ_ENDINGS and (copy or {}).get("kind") != "bin"
            info["open"] = "text" if reads else "save"
        found.append(info)
    return found


def public_event(row: tuple) -> dict:
    """One row the way ``ThreadEvent`` in app/contract/events.ts has it."""
    id_, ts, thread_id, kind, actor, source, message_id, instance_id, body, data = row
    facts = _again(_json(data))
    if shown := _pictures(kind, facts, message_id):
        facts["pictures"] = shown
    else:
        facts.pop("pictures", None)
    if facts.get("result_file"):
        facts["result_file"] = file_name(facts["result_file"])
    if facts.get("image"):
        facts["image"] = file_name(facts["image"])
    if kind == "file" and isinstance(facts.get("files"), list):
        facts["files"] = _files(facts, shown, message_id)
    facts.pop("copies", None)
    # What Discord still gets, as it goes out there. The app has the words already.
    if facts.pop("owed", None) is not None:
        facts.pop("not_here", None)
    return {
        "id": id_, "ts": ts, "thread_id": thread_id, "kind": kind, "actor": actor,
        "source": source, "message_id": message_id, "instance_id": instance_id,
        "body": _again(body), "data": facts,
    }


class EventReader:
    def __init__(self, path: Path) -> None:
        self._path = path
        self._index = LogIndex()
        self._read_to = 0
        self._inode: int | None = None

    @contextlib.contextmanager
    def _open(self) -> Iterator[sqlite3.Connection]:
        """One connection and one read transaction."""
        conn = None
        try:
            if not self._path.is_file():
                raise LogUnavailable("there is no log")
            # No transactions of Python's own: the one below is the only one.
            conn = sqlite3.connect(f"file:{quote(str(self._path))}?mode=ro", uri=True,
                                   timeout=TIMEOUT_SECS, isolation_level=None)
            conn.execute("BEGIN")
            if conn.execute("PRAGMA user_version").fetchone()[0] != SCHEMA_VERSION:
                raise LogUnavailable("the log has another version")
            yield conn
        except (sqlite3.Error, OSError) as exc:
            raise LogUnavailable(type(exc).__name__) from None
        finally:
            if conn is not None:
                conn.close()

    def connection(self) -> contextlib.AbstractContextManager[sqlite3.Connection]:
        """The log as it is at this moment, for the index of the search."""
        return self._open()

    def inode(self) -> int:
        """Another number is another file, also under the same name."""
        try:
            return self._path.stat().st_ino
        except OSError:
            raise LogUnavailable("there is no log") from None

    def index(self) -> LogIndex:
        """Brought up to date with what is new. One worker at a time."""
        with self._open() as conn:
            inode = self._path.stat().st_ino
            latest = conn.execute("SELECT COALESCE(MAX(id), 0) FROM events").fetchone()[0]
            if inode != self._inode or latest < self._read_to:
                self._index, self._read_to, self._inode = LogIndex(), 0, inode
            columns = ("SELECT id, ts, thread_id, kind, body != '',"
                       " CASE WHEN kind IN ('inbound', 'closed') THEN data END, instance_id, source FROM events")
            # First, because a verdict comes after the events it is about.
            for thread in self._learn_quiet(conn):
                self._index.forget(thread)
                for row in conn.execute(f"{columns} WHERE thread_id = ? AND id <= ? ORDER BY id",
                                        (thread, self._read_to)):
                    self._index.add(*row)
            for row in conn.execute(f"{columns} WHERE id > ? ORDER BY id", (self._read_to,)):
                self._index.add(*row)
                self._read_to = row[0]
        return self._index

    def _learn_quiet(self, conn: sqlite3.Connection) -> list[str]:
        """Take in the new verdicts. Returns the threads that were read without them."""
        again: list[str] = []
        for thread, data in conn.execute(
                "SELECT thread_id, data FROM events WHERE id > ? AND kind = ? ORDER BY id",
                (self._read_to, NOTHING_NEW)):
            runs = _json(data).get("runs") if data else None
            if not thread or not isinstance(runs, list):
                continue
            self._index.quiet.setdefault(thread, set()).update(str(run) for run in runs)
            if self._read_to and thread not in again:
                again.append(thread)
        return again

    def bodies(self, ids: list[int]) -> dict[int, str]:
        """The text of these events, as it is in the log."""
        found: dict[int, str] = {}
        if ids:
            with self._open() as conn:
                for start in range(0, len(ids), 500):
                    some = ids[start : start + 500]
                    found.update(conn.execute(
                        f"SELECT id, body FROM events WHERE id IN ({','.join('?' * len(some))})", some))
        return found

    def answer(self, thread_id: str, event_id: int) -> str | None:
        """The answer this event is, the way the app got it. None for anything else
        and for one of another thread."""
        with self._open() as conn:
            row = conn.execute("SELECT body FROM events WHERE id = ? AND thread_id = ? AND kind = 'result'",
                               (event_id, thread_id)).fetchone()
        return _again(row[0] or "") if row else None

    def begin(self, thread_id: str) -> Begin:
        with self._open() as conn:
            first = conn.execute("SELECT ts FROM events WHERE thread_id = ? ORDER BY id LIMIT 1", (thread_id,)).fetchone()
            since = conn.execute("SELECT ts FROM events ORDER BY id LIMIT 1").fetchone()
            rows = conn.execute(
                f"SELECT message_id, data FROM events WHERE thread_id = ? AND kind IN ({','.join('?' * len(_SENT))})"
                " ORDER BY id LIMIT ?", (thread_id, *sorted(_SENT), _FIRST_ONES)).fetchall()
        ids: set[str] = set()
        for message_id, data in rows:
            more = _json(data).get("message_ids")
            ids.update(str(id_) for id_ in (message_id, *(more if isinstance(more, list) else [])) if id_)
        return Begin(first[0] if first else None, frozenset(ids), since[0] if since else None)

    def picture(self, thread_id: str, event_id: int, at: int) -> FileRef | None:
        """The picture in this place of this event, if that is in this thread."""
        return self._ref(thread_id, event_id, at, "pictures")

    def file(self, thread_id: str, event_id: int, at: int) -> FileRef | None:
        """The same for a file the bot sent that is no picture."""
        return self._ref(thread_id, event_id, at, "copies")

    def page_made(self, thread_id: str, event_id: int, at: int) -> FileRef | None:
        """The same for a page a session made. Nobody else has it, so there is only
        the one copy."""
        return self._ref(thread_id, event_id, at, "page")

    def _ref(self, thread_id: str, event_id: int, at: int, of: str) -> FileRef | None:
        with self._open() as conn:
            row = conn.execute("SELECT ts, kind, message_id, data FROM events WHERE id = ? AND thread_id = ?",
                               (event_id, thread_id)).fetchone()
        if row is None:
            return None
        ts, kind, message_id, data = row
        facts = _json(data)
        shown = _pictures(kind, facts, message_id)
        if of == "pictures":
            there = any(p["at"] == at for p in shown)
        else:
            files = _files(facts, shown, message_id) if kind == "file" and isinstance(facts.get("files"), list) else []
            opens = files[at].get("open") if at < len(files) else None
            there = opens == "page" if of == "page" else opens in ("text", "save")
        if not there:
            return None
        if of == "page":
            own = _copies(facts, at + 1, "copies")[at].get("id")
            told = [f for f in facts["files"] if isinstance(f, dict)][at]
            return FileRef(event_id, at, ts, (str(own),), (), False, told.get("scripts") is True)
        copy = _copies(facts, at + 1, of).get(at, {})
        sent = facts.get("message_ids")
        ids = [str(id_) for id_ in sent] if isinstance(sent, list) else []
        return FileRef(event_id, at, ts, tuple(filter(None, (copy.get("id"), fetched_id(event_id, at)))),
                       tuple(ids or filter(None, [message_id])), kind == "card")

    def page(self, thread_id: str, *, after: int | None = None, before: int | None = None,
             around: int | None = None, apart: bool = False, limit: int = 100) -> Page:
        """See ``ThreadRequest`` and ``ThreadResponse`` in app/contract/api.ts."""
        limit = max(1, min(limit, MAX_LIMIT))
        with self._open() as conn:
            latest = conn.execute("SELECT COALESCE(MAX(id), 0) FROM events").fetchone()[0]

            def exists(where: str, *args: Any) -> bool:
                return conn.execute(
                    f"SELECT 1 FROM events WHERE thread_id = ? AND {where} LIMIT 1", (thread_id, *args),
                ).fetchone() is not None

            if around is not None:
                half = max(1, limit // 2)
                rows = conn.execute(
                    f"SELECT {_COLUMNS} FROM events WHERE thread_id = ? AND id <= ? ORDER BY id DESC LIMIT ?",
                    (thread_id, around, half)).fetchall()[::-1]
                # From where somebody asked something, so that an answer has its question.
                rows = rows[next((i for i, row in enumerate(rows) if row[3] == "inbound" and row[0] < around), 0):]
                has_earlier = bool(rows) and exists("id < ?", rows[0][0])
                rest = conn.execute(
                    f"SELECT {_COLUMNS} FROM events WHERE thread_id = ? AND id > ? ORDER BY id LIMIT ?",
                    (thread_id, around, half + 1)).fetchall()
                has_more, rows = len(rest) > half, rows + rest[:half]
                low, high = rows[0][0] if rows else around, rows[-1][0] if has_more else latest
                next_after = high
            elif after is not None:
                rows = conn.execute(
                    f"SELECT {_COLUMNS} FROM events WHERE thread_id = ? AND id > ? ORDER BY id LIMIT ?",
                    (thread_id, after, limit + 1)).fetchall()
                has_more, rows = len(rows) > limit, rows[:limit]
                has_earlier = exists("id <= ?", after)
                low, high = after + 1, rows[-1][0] if has_more else latest
                next_after = high if has_more else max(latest, after)
            else:
                rows = conn.execute(
                    f"SELECT {_COLUMNS} FROM events WHERE thread_id = ? AND id < ? ORDER BY id DESC LIMIT ?",
                    (thread_id, before if before is not None else latest + 1, limit + 1)).fetchall()
                has_earlier, rows = len(rows) > limit, rows[:limit][::-1]
                has_more = before is not None and exists("id >= ?", before)
                # A gap between the last event and now belongs to the newest page.
                high = latest if before is None else before - 1
                low = rows[0][0] if rows else high + 1
                next_after = latest
            holes = conn.execute(
                f"SELECT {_COLUMNS} FROM events WHERE id BETWEEN ? AND ?"
                f" AND (thread_id = '' AND kind IN ('gap', 'removed') OR {IS_COPY_IN}) ORDER BY id",
                (low, high, copy_in(thread_id))).fetchall()
            later = _later(conn, thread_id, rows, high) if apart or around is not None else []
        # The filter runs on hundreds of texts, so not inside the transaction.
        events = [public_event(row) for row in sorted(rows + holes)]
        return Page(events, next_after, has_more, has_earlier, latest, [public_event(row) for row in later])


def _asked_by(facts: dict) -> str | None:
    """The run whose choices this tap or removed row is about: what a question goes by
    that Discord did not have yet."""
    name, _, rest = str(facts.get("callback") or facts.get("prefix") or "").partition(":")
    return rest.partition(":")[0] if name == "choice" else None


def _later(conn: sqlite3.Connection, thread_id: str, rows: list[Any], high: int) -> list[Any]:
    """The events after ``high`` that are about something in these rows. Without them
    a text would stand there that was taken back, and an old question would look open."""
    runs, clients, texts, cards, late = set(), set(), set(), set(), set()
    for id_, _, _, kind, _, _, message_id, instance_id, _, data in rows:
        facts = _json(data)
        more = facts.get("message_ids")
        ids = {str(sent) for sent in (message_id, *(more if isinstance(more, list) else ())) if sent}
        if facts.get("late"):
            late.add(id_)
        if kind == "progress":
            cards |= ids
        elif kind in _SENT:
            texts |= ids
        if kind == "inbound" and facts.get("client_id"):
            clients.add(facts["client_id"])
        if instance_id:
            runs.add(instance_id)
    wanted: list[int] = []
    for id_, data in conn.execute(f"SELECT id, data FROM events WHERE {IS_COPY_IN} AND id > ? ORDER BY id",
                                  (copy_in(thread_id), high)) if late else ():
        facts = _json(data)
        if facts.get("of") in late:
            wanted.append(id_)
            # What is said about it from here on goes by the messages it got.
            texts.update(map(str, facts.get("message_ids") or ()))
    # How a run went on: only its last word, because there are many.
    last: dict[str, int] = {}
    for id_, kind, message_id, instance_id, data in conn.execute(
            "SELECT id, kind, message_id, instance_id,"
            " CASE WHEN kind IN ('changed', 'cancelled', 'nothing_new') OR message_id IS NULL AND kind IN ('tap', 'buttons_removed')"
            " THEN data END FROM events"
            f" WHERE thread_id = ? AND id > ? AND kind IN ('progress', {','.join('?' * len(_ABOUT))}) ORDER BY id",
            (thread_id, high, *_ABOUT)):
        if kind == "progress":
            if instance_id in runs or message_id in cards:
                last[instance_id or message_id] = id_
        elif message_id in texts or (kind == "delete" and message_id in cards):
            wanted.append(id_)
        elif data:
            facts = _json(data)
            if facts.get("client_id") in clients or (
                    kind == NOTHING_NEW and runs.intersection(map(str, facts.get("runs") or ()))) or (
                    _asked_by(facts) in runs):
                wanted.append(id_)
    wanted = sorted({*wanted, *last.values()})
    found: list[Any] = []
    for start in range(0, len(wanted), 500):
        some = wanted[start : start + 500]
        found += conn.execute(
            f"SELECT {_COLUMNS} FROM events WHERE id IN ({','.join('?' * len(some))}) ORDER BY id", some)
    return found
