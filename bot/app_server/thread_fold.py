"""What a conversation says now, worked out from the events of its log.

The log only grows at its end, so an event holds what was said then. An edit, a
delete or a message that was taken back comes later. ``app/src/lib/fold.ts`` works
that out for the screen, and this does it for the search, with the same rules and
the same cases to prove it (``app/fixtures/search-cases.json``). What is no text,
such as buttons and the states of a run, is left out here.

The second half does the same for the pieces of a long text from before the log
(``app/src/lib/older.ts``).
"""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Iterable, Iterator, Sequence
from dataclasses import dataclass, field
from typing import Any, Literal

from bot.app_server.events import COPIED, IS_COPY_IN, NOTHING_NEW, copy_in, file_name
from bot.app_server.inbox import OldMessage, Who

# What ``ThreadFold`` has to see, and nothing it can do without.
COLUMNS = ("id, ts, kind, actor, source, message_id, instance_id,"
           " CASE WHEN kind = 'progress' THEN '' ELSE body END, CASE WHEN kind = 'progress' THEN '' ELSE data END")
SKIPPED = ("tap", "expand", "collapse", "suggested", "buttons_removed", "closed", "gap", "removed")
WANTED = f"kind NOT IN ({', '.join(repr(kind) for kind in SKIPPED)})"


def rows_of(conn: sqlite3.Connection, thread_id: str, after: int = 0) -> Iterator[Sequence[Any]]:
    """What ``ThreadFold`` gets of a thread, in order."""
    return conn.execute(
        f"SELECT {COLUMNS} FROM events WHERE id > ? AND (thread_id = ? AND {WANTED} OR {IS_COPY_IN}) ORDER BY id",
        (after, thread_id, copy_in(thread_id)))


Kind = Literal["said", "answer", "note", "card", "files"]


@dataclass
class Item:
    """One thing on the screen."""
    event: int
    ts: float
    kind: Kind | Literal["run", "other"]
    who: Who = "bot"
    # Every text of it. Each one was filtered by itself when it was logged.
    parts: list[str] = field(default_factory=list)
    instance: str | None = None
    client_id: str | None = None
    automated: bool = False
    cancelled: bool = False
    # Its messages that are still there, and whether it ever had more than one.
    messages: set[str] = field(default_factory=set)
    split: bool = False


def _facts(data: Any) -> dict:
    try:
        value = json.loads(data) if data else {}
    except ValueError:
        return {}
    return value if isinstance(value, dict) else {}


def _strings(value: Any) -> list[str]:
    return [str(v) for v in value if v] if isinstance(value, list) else []


def _who(actor: str, facts: dict) -> Who:
    if actor == "owner":
        return "guest" if facts.get("unattributed") is True or facts.get("test_webhook") is True else "owner"
    return "guest" if actor in ("guest", "peer") else "bot"


class ThreadFold:
    """The events of one thread go in, in order and each once. ``changed`` has what
    is new or different since somebody emptied it."""

    def __init__(self) -> None:
        self.items: dict[int, Item] = {}
        self.changed: set[int] = set()
        self.last = 0
        self.chars = 0
        self._of: dict[str, int] = {}
        self._runs: dict[str, int] = {}
        self._quiet: set[str] = set()

    def said(self, event: int) -> Item | None:
        """This one, when it stands on the screen as words of somebody."""
        item = self.items.get(event)
        if item is None or item.kind in ("run", "other") or item.automated or item.cancelled:
            return None
        if item.instance is not None and item.instance in self._quiet:
            return None
        return item if any(part.strip() for part in item.parts) else None

    def everything(self) -> Iterator[Item]:
        return (item for event in list(self.items) if (item := self.said(event)) is not None)

    def add(self, row: Sequence[Any]) -> None:
        event, ts, kind, actor, _source, message_id, instance, body, data = row
        self.last = event
        facts = _facts(data)
        body = body or ""
        if facts.get("purged") and kind not in ("progress", "delete"):
            return self._purged(event, ts, kind, message_id, instance)
        if kind in ("edit", "delete") and facts.get("delivered") is False:
            return None
        new = Item(event, ts, "other", instance=instance)
        ids = [message_id, *_strings(facts.get("message_ids"))]
        if kind == "inbound":
            new.kind, new.who = "said", _who(actor, facts)
            new.automated = facts.get("prompt") is True
            new.client_id = facts.get("client_id")
            # What the bot wrote itself is never found, so it takes no room either.
            new.parts = [""] if new.automated else [body, *_strings(facts.get("attachments"))]
        elif kind == "result":
            new.kind, new.who = "answer", "session"
            new.parts = [body, str(facts.get("error_text") or "")]
        elif kind in ("message", "list"):
            if facts.get("repeats") == "tap":
                return None
            new.kind, new.parts = "note", [body]
        elif kind == "card":
            fields = facts.get("fields")
            new.kind = "card"
            new.parts = [str(facts.get("title") or ""), body, *(
                str(text) for pair in (fields if isinstance(fields, list) else []) if isinstance(pair, list)
                for text in pair)]
        elif kind == "file":
            files = facts.get("files")
            new.kind = "files"
            # A page goes by its title, as it stands on its card.
            new.parts = [body, *(str(f.get("title") or "") or file_name(f.get("name") or "") for f in (files if isinstance(files, list) else [])
                                 if isinstance(f, dict))]
        elif kind == "progress":
            return self._progress(event, ts, message_id, instance)
        elif kind == "edit":
            return self._edit(message_id, body, facts)
        elif kind == COPIED:
            return self._copied(facts)
        elif kind in ("changed", "cancelled"):
            return self._taken_back(kind, message_id, body, facts)
        elif kind == "delete":
            return self._delete(message_id)
        elif kind == NOTHING_NEW:
            runs = set(_strings(facts.get("runs")))
            self._quiet |= runs
            self.changed |= {e for e, item in self.items.items() if item.instance in runs}
            return None
        elif kind in SKIPPED:
            return None
        else:
            ids = [message_id]      # a line, and what this version does not know
        self._put(new, ids)
        return None

    def _put(self, item: Item, ids: Iterable[str | None]) -> None:
        self.items[item.event] = item
        self.changed.add(item.event)
        self.chars += sum(map(len, item.parts)) + 200
        named = {str(id_) for id_ in ids if id_}
        item.split = len(named) > 1
        for id_ in named:
            self._link(item, id_)

    def _link(self, item: Item, message_id: str) -> None:
        self._of[message_id] = item.event
        item.messages.add(message_id)

    def _target(self, message_id: str | None) -> Item | None:
        event = self._of.get(message_id) if message_id is not None else None
        return self.items.get(event) if event is not None else None

    def _purged(self, event: int, ts: float, kind: str, message_id: str | None, instance: str | None) -> None:
        known = message_id is not None and message_id in self._of
        was = self._target(message_id)
        if was is not None and was.kind == "said" and kind in ("cancelled", "changed"):
            was.cancelled = was.cancelled or kind == "cancelled"
            if kind == "changed":
                was.parts[0] = ""
            self.changed.add(was.event)
        self._put(Item(event, ts, "other", instance=instance), [] if known else [message_id])

    def _progress(self, event: int, ts: float, message_id: str | None, instance: str | None) -> None:
        at = self._of.get(message_id) if message_id is not None else None
        if at is None and instance is not None:
            at = self._runs.get(instance)
        run = self.items.get(at) if at is not None else None
        if at is not None and run is None:
            return      # its card is gone, and a late state does not bring it back
        if run is None or run.kind != "run":
            run = Item(event, ts, "run", instance=instance)
            self._put(run, [message_id])
        elif message_id is not None and message_id not in self._of:
            self._link(run, message_id)
        if instance is not None:
            self._runs[instance] = run.event

    def _edit(self, message_id: str | None, body: str, facts: dict) -> None:
        item = self._target(message_id)
        if item is None or item.kind in ("run", "other") or facts.get("text_unchanged") or item.split:
            return
        item.parts[1 if item.kind == "card" else 0] = body
        self.changed.add(item.event)

    def _taken_back(self, kind: str, message_id: str | None, body: str, facts: dict) -> None:
        item = self._target(message_id)
        client = facts.get("client_id")
        if item is None and client:
            item = next((i for i in self.items.values() if i.kind == "said" and i.client_id == client), None)
        if item is None or item.kind != "said":
            return
        if kind == "cancelled":
            item.cancelled = True
        else:
            item.parts[0] = body
        self.changed.add(item.event)

    def _copied(self, facts: dict) -> None:
        """Discord got it later. What is said about those messages is about this."""
        item = self.items.get(facts.get("of") or 0)
        if item is None or item.kind in ("run", "other"):
            return
        for message_id in _strings(facts.get("message_ids")):
            self._link(item, message_id)
        item.split = item.split or len(item.messages) > 1

    def _delete(self, message_id: str | None) -> None:
        item = self._target(message_id)
        if item is None or message_id is None:
            return
        item.messages.discard(message_id)
        if item.kind != "run":
            self._of.pop(message_id, None)
        if item.messages:
            return
        if item.kind == "run":
            del self.items[item.event]
        elif item.kind != "other":
            item.kind, item.parts = "other", []
            self.changed.add(item.event)


def stands(conn: sqlite3.Connection, thread_id: str, event: int) -> bool:
    """Whether this event of this thread is on the screen now, as words of somebody."""
    fold = ThreadFold()
    for row in rows_of(conn, thread_id):
        fold.add(row)
    return fold.said(event) is not None


# --- Before the log ---

_PIECES_SECS = 30
_FULL_PIECE = 1500


@dataclass(frozen=True)
class OldText:
    """One text from before the log, with every message it came in."""
    ids: tuple[int, ...]
    at: float
    who: Who
    text: str


def _length(text: str) -> int:
    """As the app counts it: an emoji is two."""
    return len(text) + sum(c > "\uffff" for c in text)


def join_pieces(messages: Iterable[OldMessage]) -> list[OldText]:
    """Long texts whole again, by the rule of ``join`` in app/src/lib/older.ts."""
    whole: list[tuple[OldMessage, list[int], list[str]]] = []
    last: OldMessage | None = None
    for message in messages:
        goes_on = last is not None and last.who == message.who and not last.pictures and (
            message.at - last.at <= _PIECES_SECS) and (
            message.who == "session" or message.who == "bot" and _length(last.text) >= _FULL_PIECE)
        if not goes_on:
            whole.append((message, [], []))
        whole[-1][1].append(int(message.id))
        whole[-1][2].append(message.text)
        last = message
    return [OldText(tuple(ids), first.at, first.who, "\n".join(texts)) for first, ids, texts in whole]
