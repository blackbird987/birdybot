"""An invented log and an invented copy of the older conversations, for the harness
of the search. Every name, word and id is invented."""

from __future__ import annotations

import json
import sqlite3
import time
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path
from typing import Any

import _older_world as world

from bot.app_server.events import EventReader
from bot.app_server.search_index import Index
from bot.discord import older, older_form
from bot.discord.app_inbox import AppInbox
from bot.store import event_log, older_store

DISCORD_EPOCH_MS = 1_420_070_400_000
NOW = 1_780_000_000.0


def id_at(ts: float, n: int = 0) -> int:
    return (int(ts * 1000 - DISCORD_EPOCH_MS) << 22) + n


class Inbox:
    """The part of the bot the index asks: the real reading, with an invented owner."""

    def __init__(self) -> None:
        self.sent: dict[int, dict[str, str]] = {}
        self.read = 0

    def sent_from_app(self) -> dict[int, dict[str, str]]:
        return self.sent

    def old_said(self, kept: Sequence[older_store.Stored], me: int, sent: Mapping[str, str],
                 go_on: Callable[[], None], *, as_kept: bool = False) -> list:
        self.read += len(kept)
        messages = [older_form.message(m) for m in kept if not m.purged]
        return older.read(messages, me=me, is_owner=lambda id_: id_ == world.OWNER, go_on=go_on, as_kept=as_kept,
                          from_app={**sent, **{str(m.id): m.sent for m in messages if m.sent}})

    old_whole = AppInbox.old_whole


class Data:
    """A data folder with a log and a copy in it."""

    def __init__(self, folder: Path) -> None:
        self.folder = folder
        self.log_file, self.old_file, self.file = folder / "events.db", folder / "older.db", folder / "search.db"
        self.inbox = Inbox()
        self.log = self.new_log()
        self._ids = 0

    def new_log(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.log_file, isolation_level=None, check_same_thread=False)
        conn.execute("PRAGMA journal_mode = WAL")
        for statement in event_log._SCHEMA:
            conn.execute(statement)
        conn.execute(f"PRAGMA user_version = {event_log.SCHEMA_VERSION}")
        return conn

    def message_id(self) -> str:
        self._ids += 1
        return str(900000000000000100 + self._ids)

    def say(self, thread: int, kind: str, body: str = "", *, ts: float = NOW, actor: str = "", msg: str | None = None,
            run: str | None = None, source: str = "", **data: Any) -> int:
        actor = actor or {"inbound": "owner", "result": "session"}.get(kind, "bot")
        return self.log.execute(
            "INSERT INTO events (ts, thread_id, kind, actor, source, message_id, instance_id, body, data)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (ts, str(thread), kind, actor, source, msg, run, body, json.dumps(data))).lastrowid

    def old(self, thread: int, messages: list[dict], *, done: bool = True, me: bool = True) -> None:
        """As the copier keeps them, all at once."""
        writer = older_store.Writer(self.old_file)
        try:
            if me:
                writer.set_me(world.ME)
            ids = [int(m["id"]) for m in messages]
            writer.keep(thread, [(int(m["id"]), older_form.stored(m)) for m in messages], floor=0, done=done,
                        top=max(ids, default=thread) + 1, at=min(ids, default=thread), title="", project="")
        finally:
            writer.close()

    def index(self) -> Index:
        return Index(self.file, EventReader(self.log_file), self.inbox)


def settle(index: Index, sent: Mapping[int, Mapping[str, str]] | None = None, secs: float = 30.0) -> None:
    """Until everything there is now is in it, or could not be put in."""
    number = index.wake(sent or {})
    until = time.monotonic() + secs
    while index._done < number:
        if time.monotonic() > until:
            raise TimeoutError(str(index.state))
        time.sleep(0.002)


def ended(index: Index, secs: float = 5.0) -> float:
    """Stops it. How long that took."""
    began = time.monotonic()
    thread = index.stop()
    if thread is not None:
        thread.join(secs)
        assert not thread.is_alive()
    return time.monotonic() - began
