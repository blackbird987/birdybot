"""What the owner said in a thread, from the event log when the log can prove it
has all of it, and else from Discord. Never a mix (docs/design/discord-away.md).

The log holds what the bot heard, so what it cannot hold is what was typed in
Discord while nobody listened: the bot or its log was off, or the gateway session
was lost and could not be resumed. That leaves no trace by itself, and the judge
holds only on an empty list, so a missing "don't merge this yet" would go unseen.
The proof is therefore about the time the bot listened: each new gateway session
writes a ``listening`` event, and only a thread made after the newest one counts.

``note_*`` is called on the event loop by ``bot/discord``. Reading happens in a
worker, with a connection of its own that cannot write.
"""

from __future__ import annotations

import asyncio
import json
import logging
import sqlite3
import time
from collections.abc import Awaitable, Callable
from contextlib import closing
from dataclasses import dataclass, field
from typing import Any, NamedTuple
from urllib.parse import quote

from bot import config
from bot.platform.recording import may_send
from bot.platform.redact import redact_secrets
from bot.store import event_log

log = logging.getLogger(__name__)

LISTENING = "listening"
# A thread's id says when Discord made it, and the mark is on this machine's clock.
CLOCK_MARGIN_SECS = 60.0
# For what the log still has to write, and for the gateway's answer.
SETTLE_SECS = 5.0
_TIMEOUT_SECS = 5.0
_DISCORD_EPOCH_MS = 1420070400000
# Stands in the input of a reader that may go on with less than everything.
INCOMPLETE = "Discord could not be asked, so some of the owner's messages may be missing here."


class Words(NamedTuple):
    messages: list[str]
    complete: bool


@dataclass
class _Ear:
    """Whether ``on_message`` hears everything right now, and since when."""
    since: float | None = None
    connected: bool = False
    # One round trip over the gateway. Whatever was typed before it has then arrived.
    answers: Callable[[], Awaitable[bool]] | None = None
    # What people typed that came in and has no event yet, per thread. What never
    # gets one (a hold, a refusal, an empty message) keeps its thread unproven.
    open: dict[str, set[str]] = field(default_factory=dict)


_ear = _Ear()


def note_new_session() -> None:
    """A gateway session that does not go on from the last one. Until
    ``note_listening``, what was typed in between may be missing."""
    _ear.since, _ear.connected = None, True


def note_listening(answers: Callable[[], Awaitable[bool]]) -> None:
    """``on_message`` takes messages from here on, in this session."""
    _ear.since, _ear.answers = time.time(), answers
    # No thread, like a ``gap``: an older version takes any unknown kind in a
    # thread for news and would open closed sessions again.
    event_log.record(LISTENING, "", actor="system")


def note_lost() -> None:
    _ear.connected = False


def note_resumed() -> None:
    """The same session goes on, and Discord gave what was missed again."""
    _ear.connected = True


def note_heard(thread_id: str, message_id: str) -> None:
    """A person typed something in Discord. Called before anything can return."""
    _ear.open.setdefault(thread_id, set()).add(message_id)


def note_logged(thread_id: str, message_id: str) -> None:
    found = _ear.open.get(thread_id)
    if found is not None:
        found.discard(message_id)
        if not found:
            del _ear.open[thread_id]


# --- Reading -------------------------------------------------------------------

def _made_at(thread_id: str) -> float:
    return ((int(thread_id) >> 22) + _DISCORD_EPOCH_MS) / 1000


async def _proven(thread_id: str) -> bool:
    """Whether the log holds every word of the owner in this thread. What only the
    file can tell is checked in ``_read``, in the transaction that reads the words."""
    since = _ear.since
    if since is None or not _ear.connected or _ear.answers is None:
        return False
    if _made_at(thread_id) <= since + CLOCK_MARGIN_SECS:
        return False
    if not await _ear.answers():
        return False
    # The round trip first: what it brought in must be written too.
    if not await asyncio.to_thread(event_log.settled, SETTLE_SECS):
        return False
    return _ear.connected and _ear.since == since and thread_id not in _ear.open


def _connect() -> sqlite3.Connection:
    conn = sqlite3.connect(f"file:{quote(str(config.EVENT_LOG_FILE))}?mode=ro", uri=True,
                           timeout=_TIMEOUT_SECS, isolation_level=None)
    conn.row_factory = sqlite3.Row
    return conn


def _facts(row: sqlite3.Row) -> dict:
    found = json.loads(row["data"] or "{}")
    return found if isinstance(found, dict) else {}


def _complete(conn: sqlite3.Connection, thread_id: str) -> bool:
    made = _made_at(thread_id)
    newest = conn.execute("SELECT MAX(ts) FROM events WHERE thread_id = '' AND kind = ?", (LISTENING,)).fetchone()[0]
    if newest is None or newest < (_ear.since or float("inf")) or made <= newest + CLOCK_MARGIN_SECS:
        return False
    return conn.execute("SELECT 1 FROM events WHERE thread_id = '' AND kind = 'gap' AND ts >= ? LIMIT 1",
                        (newest,)).fetchone() is None


def _purged(conn: sqlite3.Connection, thread_id: str) -> bool:
    return any(_facts(row).get("purged") for row in conn.execute(
        "SELECT data FROM events WHERE thread_id = ? AND kind IN ('inbound', 'changed')"
        " AND actor = 'owner' AND data LIKE '%\"purged\"%'", (thread_id,)))


@dataclass
class _Said:
    text: str
    names: list[str]
    client_id: str
    message_ids: frozenset[str]
    cancelled: bool = False

    def shown(self) -> str:
        names = ", ".join(self.names)
        return redact_secrets(f"{self.text}\n[attached: {names}]" if names else self.text).strip()


def _theirs(rows: list[sqlite3.Row]) -> list[str]:
    """The owner's words, as ``adapter.owner_messages`` reads them from Discord."""
    said: list[_Said] = []
    for row in rows:
        facts = _facts(row)
        client_id = str(facts.get("client_id") or "")
        ids = frozenset(str(i) for i in [*(facts.get("message_ids") or []), row["message_id"]] if i)
        if row["kind"] == "inbound":
            if row["actor"] != "owner" or any(facts.get(k) for k in ("prompt", "unattributed", "test_webhook")):
                continue
            # Nothing of theirs stands in the thread: the form of a quick task.
            if not (ids or client_id):
                continue
            said.append(_Said(row["body"].strip(), [str(n) for n in facts.get("attachments") or []], client_id, ids))
            continue
        about = next((s for s in reversed(said)
                      if (client_id and s.client_id == client_id) or (ids & s.message_ids)), None)
        if about is None:
            continue
        if row["kind"] == "cancelled":
            about.cancelled = True
        elif row["body"].strip():
            about.text = row["body"].strip()
    return [text for s in said if not s.cancelled and (text := s.shown())]


def _read(thread_id: str, *, must_be_complete: bool) -> Words | None:
    with closing(_connect()) as conn:
        conn.execute("BEGIN")
        complete = _complete(conn, thread_id) and not _purged(conn, thread_id)
        if must_be_complete and not complete:
            return None
        if not complete:
            first = conn.execute("SELECT ts FROM events ORDER BY id LIMIT 1").fetchone()
            if first is None or _made_at(thread_id) <= first["ts"]:
                return None  # the log began later, so what it lacks is not "some"
        rows = conn.execute(
            "SELECT kind, actor, message_id, body, data FROM events WHERE thread_id = ?"
            " AND kind IN ('inbound', 'changed', 'cancelled') ORDER BY id", (thread_id,)).fetchall()
        return Words(_theirs(rows), complete)


async def _from_log(thread_id: str, *, must_be_complete: bool) -> Words | None:
    try:
        if not thread_id.isdigit() or not event_log.active():
            return None
        if must_be_complete and not await _proven(thread_id):
            return None
        if not must_be_complete:
            await asyncio.to_thread(event_log.settled, SETTLE_SECS)
        return await asyncio.to_thread(_read, thread_id, must_be_complete=must_be_complete)
    except Exception as exc:
        # Never a fault: Discord is there to be asked. No text of an event in the log.
        event_log.warn("owner_words", "the owner's words could not be read from it (%s)", type(exc).__name__)
        return None


async def _from_discord(messenger: Any, channel_id: str) -> list[str] | None:
    try:
        if not await may_send(str(channel_id)):
            return None  # words from the app that are not there yet could be missing
        return await messenger.owner_messages(channel_id)
    except Exception:
        log.warning("Could not read the owner's messages in %s", channel_id, exc_info=True)
        return None


async def read(messenger: Any, channel_id: str) -> list[str] | None:
    """All the owner said in this thread, oldest first. None: that can't be told.
    For the judge, which then holds."""
    found = await _from_log(str(channel_id), must_be_complete=True)
    return found.messages if found else await _from_discord(messenger, channel_id)


async def read_some(messenger: Any, channel_id: str) -> Words | None:
    """``read`` for a caller that can use a part of it, and then says so."""
    if (found := await read(messenger, channel_id)) is not None:
        return Words(found, True)
    found = await _from_log(str(channel_id), must_be_complete=False)
    return Words(found.messages, False) if found and found.messages else None


# --- The last exchange, for a briefing when Discord can't be asked ---------------

def _turns(thread_id: str, limit: int) -> tuple[list[tuple[str, str]], bool]:
    with closing(_connect()) as conn:
        conn.execute("BEGIN")
        rows = conn.execute(
            "SELECT id, kind, actor, message_id, body, data FROM events WHERE thread_id = ?"
            " AND kind IN ('inbound', 'changed', 'cancelled', 'message', 'result') ORDER BY id DESC LIMIT ?",
            (thread_id, limit)).fetchall()[::-1]
        complete = _complete(conn, thread_id) and not _purged(conn, thread_id)
    out: list[tuple[str, str]] = []
    later = [row for row in rows if row["kind"] in ("changed", "cancelled")]
    for row in rows:
        if row["kind"] == "inbound":
            out += [("user", text) for text in _theirs([row, *(r for r in later if r["id"] > row["id"])])]
        elif row["kind"] in ("message", "result") and row["actor"] == "bot" and row["body"].strip():
            # What another machine or a guest said keeps out: here it would stand
            # without the mark that says so.
            if not any(_facts(row).get(k) for k in ("untrusted", "purged")):
                out.append(("bot", row["body"].strip()))
    return out, complete


async def last_turns(thread_id: str, limit: int) -> tuple[list[tuple[str, str]], bool] | None:
    """The newest ``limit`` things said in a thread as (role, text), oldest first,
    and whether that is all there was. None: the log can't tell."""
    try:
        if not event_log.active():
            return None
        proven = await _proven(thread_id)
        await asyncio.to_thread(event_log.settled, SETTLE_SECS)
        found, complete = await asyncio.to_thread(_turns, thread_id, limit)
        return found, complete and proven
    except Exception as exc:
        event_log.warn("owner_words", "a thread could not be read from it (%s)", type(exc).__name__)
        return None
