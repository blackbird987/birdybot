"""What Discord still has to get, and making it there (docs/design/discord-away.md).

A message that can't go out because Discord is away is written down in the event log
with ``late`` and the pieces as they would have gone out (``recording.Owed``). That
makes the log the list of what is owed, and nothing else keeps one. What is settled
is one ``copied`` event, with no thread of its own, so that an older version does not
take it for news.

Rules that must hold:

- No copy starts a turn, pings anybody or has a button.
- A message whose answer got lost can stand in Discord already. So what the bot posted
  there is read first, and a message with the same content counts as the copy, each
  one once and in order. Our ``nonce`` covers only a second try of a copy.
- In one thread everything goes out in the order in which it happened. A live message
  waits for what is owed before it, and when that takes too long it is owed itself.
- What can't be settled is left out with a line in the log, and never holds up a
  thread for good.
"""

from __future__ import annotations

import asyncio
import json
import logging
import re
import sqlite3
import time
from collections import deque
from contextlib import closing
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import TYPE_CHECKING, Any
from urllib.parse import quote

import discord

from bot import config
from bot.discord import mirror, reach
from bot.discord.reach import DiscordAway
from bot.engine import owner_marks
from bot.platform import recording
from bot.store import event_log

if TYPE_CHECKING:
    from bot.discord.bot import ClaudeBot

log = logging.getLogger(__name__)

COPIED = "copied"

# What is older than this stays out of Discord. The log is read further back, so that
# this is written down too.
TOO_OLD_SECS = 7 * 86400.0
LOOK_BACK_SECS = 14 * 86400.0
# Between two copies, so that what is said live comes first.
PAUSE_SECS = 1.0
# What a live answer waits for the copies before it.
LIVE_WAITS_SECS = 20.0
# After a copy that Discord had a fault with: after this, twice as long each time.
AGAIN_SECS = 30.0
TRIES = 5
# A copy that comes sooner than this needs no words about it.
NO_WORDS_SECS = 120.0
# When nobody says that there is something to do.
_LOOK_SECS = 30.0
# What may have been posted before the first thing that is owed was written down, and
# how many messages are read to find it.
_BEFORE_SECS = 600.0
_MESSAGES = 1000
_LOG_SECS = 2.0
_LIMIT = 2000

_WANTED = (COPIED, "cancelled", "changed")


@dataclass
class _Debt:
    """One event that Discord does not have, or not all of."""
    id: int
    at: float
    thread: str
    kind: str
    pieces: list[dict]
    run: str | None
    client_id: str | None
    had: list[str]                     # the messages that did go out
    not_here: list[str]                # lines about files that were never to be in it
    found: dict[int, str] = field(default_factory=dict)  # by the place of a piece
    looked: bool = False
    tries: int = 0
    again_at: float = 0.0

    @property
    def ids(self) -> list[str]:
        return [*self.had, *(self.found[i] for i in sorted(self.found) if self.found[i])]


@dataclass
class _Read:
    debts: list[_Debt] = field(default_factory=list)
    settled: list[tuple[int, list[str]]] = field(default_factory=list)
    cancelled: set[str] = field(default_factory=set)
    changed: dict[str, str] = field(default_factory=dict)
    upto: int = 0
    whole: bool = False                # all that was recorded before is in it


# --- the log, on a worker thread ---

def _connect() -> sqlite3.Connection:
    conn = sqlite3.connect(f"file:{quote(str(config.EVENT_LOG_FILE))}?mode=ro", uri=True, timeout=5,
                           isolation_level=None)
    conn.row_factory = sqlite3.Row
    return conn


def _facts(row: sqlite3.Row) -> dict:
    try:
        found = json.loads(row["data"] or "{}")
    except ValueError:
        return {}
    return found if isinstance(found, dict) else {}


def _strings(value: Any) -> list[str]:
    return [str(v) for v in value if v] if isinstance(value, list) else []


def _first_after(conn: sqlite3.Connection, moment: float) -> int:
    """The id to read from, without an index on the time: ids go up with it."""
    low, high = 1, (conn.execute("SELECT MAX(id) FROM events").fetchone()[0] or 0) + 1
    while low < high:
        middle = (low + high) // 2
        row = conn.execute("SELECT ts FROM events WHERE id >= ? ORDER BY id LIMIT 1", (middle,)).fetchone()
        if row is None or row["ts"] >= moment:
            high = middle
        else:
            low = middle + 1
    return low


def _read_log(after: int | None) -> _Read:
    """What was written down after event ``after``, or in the last weeks."""
    found = _Read(whole=event_log.settled(_LOG_SECS))
    with closing(_connect()) as conn:
        conn.execute("BEGIN")  # one moment for all of it
        if after is None:
            after = _first_after(conn, time.time() - LOOK_BACK_SECS) - 1
        found.upto = max(after, conn.execute("SELECT MAX(id) FROM events").fetchone()[0] or 0)
        rows = conn.execute(
            "SELECT id, ts, thread_id, kind, message_id, instance_id, data, "
            "CASE kind WHEN 'changed' THEN body END AS body FROM events "
            "WHERE id > ? AND (kind IN (?, ?, ?) OR instr(data, '\"owed\"') > 0) ORDER BY id",
            (after, *_WANTED))
        for row in rows:
            facts = _facts(row)
            client_id = facts.get("client_id")
            if row["kind"] == COPIED:
                if isinstance(facts.get("of"), int):
                    found.settled.append((facts["of"], _strings(facts.get("message_ids"))))
            elif row["kind"] == "cancelled" and client_id:
                found.cancelled.add(client_id)
            elif row["kind"] == "changed" and client_id:
                found.changed[client_id] = row["body"] or ""
            pieces = facts.get("owed")
            if row["thread_id"] and facts.get("late") and isinstance(pieces, list):
                found.debts.append(_Debt(
                    id=row["id"], at=row["ts"], thread=row["thread_id"], kind=row["kind"],
                    pieces=[p for p in pieces if isinstance(p, dict)], run=row["instance_id"],
                    client_id=client_id if row["kind"] == "inbound" else None,
                    had=_strings(facts.get("message_ids")) or _strings([row["message_id"]]),
                    not_here=_strings(facts.get("not_here"))))
    return found


def _known_ids(thread: str, since: float) -> set[str]:
    """The messages in a thread that belong to an event already."""
    event_log.settled(_LOG_SECS)
    known: set[str] = set()
    with closing(_connect()) as conn:
        for row in conn.execute("SELECT message_id, data FROM events WHERE thread_id = ? AND ts >= ?",
                                (thread, since)):
            known.update(_strings([row["message_id"], *_strings(_facts(row).get("message_ids"))]))
        for row in conn.execute("SELECT data FROM events WHERE thread_id = '' AND kind = ?", (COPIED,)):
            facts = _facts(row)
            if str(facts.get("thread")) == thread:
                known.update(_strings(facts.get("message_ids")))
    return known


# --- a message of Discord next to a piece ---

def _flat(text: Any) -> str:
    return " ".join(str(text or "").split())


def _named(text: str) -> str:
    """A file's name as Discord may have changed it."""
    return re.sub(r"[^a-z0-9]", "", text.lower())


def _bare(content: str) -> tuple[str, str]:
    """The words of a message, and apart from those the lines about files."""
    lines = recording.without_ping(content or "").split("\n")
    files = [line for line in lines if line.startswith(mirror.NOT_HERE)]
    words = [line for line in lines if not line.startswith((mirror.NOT_HERE, mirror.LATE))]
    return _flat(" ".join(words)), " ".join(files)


def _card(embed: dict) -> tuple:
    return (_flat(embed.get("title")), _flat(embed.get("description")),
            tuple((_flat(f.get("name")), _flat(f.get("value"))) for f in embed.get("fields") or []))


def _same(piece: dict, message: Any) -> bool:
    words, _ = _bare(piece.get("content") or "")
    shown, lines = _bare(message.content)
    if words != shown:
        return False
    embed = message.embeds[0].to_dict() if message.embeds else {}
    # A link in the words gets a card of its own in Discord.
    if "embed" in piece or not words:
        if _card(piece.get("embed") or {}) != _card(embed):
            return False
    if "embed" in piece:
        return True
    there = _named(" ".join([lines, *(a.filename for a in message.attachments)]))
    return all(_named(name) in there for name in piece.get("not_here") or [])


# --- a copy ---

def _posts(piece: dict, since: float | None) -> list[str]:
    """The texts of the messages for one piece. The embed goes with the first."""
    content = piece.get("content") or ""
    if since is not None:
        line = f"{mirror.LATE}, this is from <t:{int(since)}:f>."
        marked = content.startswith(mirror.MARKER)
        rest = content.removeprefix(mirror.MARKER) if marked else content and f"\n{content}"
        said = f"{mirror.MARKER}\n{line}{rest}" if marked else f"{line}{rest}"
        content = said if len(said) <= _LIMIT else content
    if names := [str(n) for n in piece.get("not_here") or []]:
        under = f"{mirror.NOT_HERE}{', '.join(names)}, {NOT_THEN}"
        return mirror.with_lines([content], [under]) if content else mirror.with_lines([], [under])
    return [content]


NOT_THEN = "Discord couldn't be reached."


class LateCopies:
    """One for the whole bot. Everything here runs on the event loop."""

    def __init__(self, bot: ClaudeBot) -> None:
        self._bot = bot
        self._debts: dict[int, _Debt] = {}
        # Said to be owed, and not read from the log yet.
        self._marked: dict[str, int] = {}
        self._marks = 0
        self._upto: int | None = None
        # Messages of the app that wait no more, or wait with other words.
        self._cancelled: set[str] = set()
        self._changed: dict[str, str] = {}
        self._mine: dict[str, set[str]] = {}         # what was posted here, by thread
        self._told: set[str] = set()                 # the threads that heard since when
        self._waiting: dict[str, float] = {}         # a live message, and until when
        self._over = asyncio.Event()                 # replaced each time something is settled
        self._wake = asyncio.Event()
        self._first = asyncio.Event()
        # Held for one whole event, with writing down what became of it.
        self._posting = asyncio.Lock()
        # Two reads from the same place would bring back what one of them settled.
        self._reading = asyncio.Lock()
        self._log_behind = False
        self._task: asyncio.Task | None = None

    def start(self) -> None:
        if self._task is not None or not event_log.active():
            return
        recording.set_late_copies(recording.LateCopies(
            owed=self.owed, my_turn=self.my_turn, behind=self.behind))
        reach.listen(lambda _there: self._wake.set())
        self._task = asyncio.create_task(self._work(), name="late-copies")

    async def stop(self) -> None:
        recording.set_late_copies(None)
        if self._task is not None:
            self._task.cancel()
            await asyncio.gather(self._task, return_exceptions=True)

    # --- what others ask ---

    def behind(self, thread: str) -> bool:
        return thread in self._marked or any(d.thread == thread for d in self._debts.values())

    def owed(self, thread: str) -> None:
        self._marks += 1
        self._marked[thread] = self._marks
        self._wake.set()

    async def my_turn(self, thread: str) -> bool:
        """Whether a live message may go out. One wait for all that comes while the
        copies are made, so an answer in ten pieces does not wait ten times."""
        if not self._first.is_set():
            try:
                await asyncio.wait_for(self._first.wait(), LIVE_WAITS_SECS)
            except TimeoutError:
                return True
        if not self.behind(thread):
            return True
        until = self._waiting.setdefault(thread, time.monotonic() + LIVE_WAITS_SECS)
        self._wake.set()
        while self.behind(thread):
            left = until - time.monotonic()
            if left <= 0 or not reach.there():
                return False
            over = self._over
            try:
                await asyncio.wait_for(over.wait(), min(left, 1.0))
            except TimeoutError:
                pass
        return True

    async def take_back(self, client_id: str) -> list[str]:
        """A message of the app is cancelled: no copy of it is made any more. Gives
        the messages that stand in Discord already."""
        self._cancelled.add(client_id)
        async with self._posting:
            self._drop_cancelled()
        return self._ids_of(client_id)

    async def new_words(self, client_id: str, words: str) -> list[str] | None:
        """The same with other words. None when the copy is made with those, so that
        there is nothing to change in Discord."""
        self._changed[client_id] = words
        async with self._posting:
            # Until now it may have been on its way into the log.
            await self._read()
            debt = next((d for d in self._debts.values() if d.client_id == client_id), None)
            if debt is not None and not debt.ids:
                return None
            self._changed.pop(client_id, None)
            if debt is not None:
                # Part of it is there. Whoever changes that adds what is missing.
                self._settle(debt, given_up="changed")
        return self._ids_of(client_id)

    def _ids_of(self, client_id: str) -> list[str]:
        return list((self._bot._store.get_app_send(client_id) or {}).get("message_ids") or [])

    # --- the one task ---

    async def _work(self) -> None:
        while True:
            try:
                await self._read()
            except Exception:
                # Nothing is held up for a log that can't be read.
                log.warning("Late copies: the log could not be read", exc_info=True)
                self._marked.clear()
            self._first.set()
            self._tell_waiting()
            debt = self._next()
            if debt is None:
                self._wake.clear()
                if self._marked:
                    self._wake.set()
                try:
                    await asyncio.wait_for(self._wake.wait(), self._rest())
                except TimeoutError:
                    pass
                continue
            try:
                async with self._posting:
                    if debt.id in self._debts:
                        await self._settle_one(debt)
            except Exception:
                log.exception("Late copies: event %d could not be settled", debt.id)
                self._later(debt, "a fault of the bot's own")
            await asyncio.sleep(PAUSE_SECS)

    def _can(self) -> bool:
        return reach.there() and self._bot.is_ready()

    def _rest(self) -> float | None:
        """How long there is nothing to do, None for until somebody says so."""
        if not self._debts:
            return _LOOK_SECS if self._log_behind else None
        return _LOOK_SECS if not reach.there() else 1.0

    def _next(self) -> _Debt | None:
        """The oldest of a thread, first of one where something live waits for it."""
        if not self._can():
            return None
        first: dict[str, _Debt] = {}
        for debt in self._debts.values():
            first.setdefault(debt.thread, debt)
        now = time.monotonic()
        ready = [d for d in first.values() if d.again_at <= now]
        return min(ready, key=lambda d: (self._waiting.get(d.thread, float("inf")), d.id), default=None)

    def _tell_waiting(self) -> None:
        over, self._over = self._over, asyncio.Event()
        over.set()
        for thread in [t for t in self._waiting if not self.behind(t)]:
            del self._waiting[thread]
        for thread in [t for t in self._told if not self.behind(t)]:
            self._told.discard(thread)
            self._mine.pop(thread, None)

    async def _read(self) -> None:
        async with self._reading:
            await self._read_on()

    async def _read_on(self) -> None:
        marks = self._marks
        found = await asyncio.to_thread(_read_log, self._upto)
        self._upto = found.upto
        self._debts.update((d.id, d) for d in found.debts)
        for of, ids in found.settled:
            if (debt := self._debts.pop(of, None)) is not None and ids:
                # The bot ended between writing this down and the record.
                self._fill_record(debt, ids)
        self._cancelled |= found.cancelled
        for client_id, words in found.changed.items():
            self._changed.setdefault(client_id, words)
        self._drop_cancelled()
        for debt in self._debts.values():
            if debt.client_id in self._changed and not debt.ids:
                debt.pieces = _reworded(debt, self._changed.pop(debt.client_id))
        # Read by now, or lost, or still on its way into a log that is slow. Nothing
        # waits for the last two, and a later look still finds what comes in.
        for thread, mark in list(self._marked.items()):
            if mark <= marks:
                del self._marked[thread]
        self._log_behind = not found.whole

    def _drop_cancelled(self) -> None:
        for debt in [d for d in self._debts.values() if d.client_id in self._cancelled]:
            self._settle(debt, given_up="cancelled")

    # --- one event ---

    async def _settle_one(self, debt: _Debt) -> None:
        if time.time() - debt.at > TOO_OLD_SECS:
            return self._settle(debt, given_up="too old")
        channel: Any = self._bot.get_partial_messageable(int(debt.thread))
        try:
            if not debt.looked:
                await self._look(channel, debt.thread)
            for at, piece in enumerate(debt.pieces):
                if at not in debt.found:
                    debt.found[at] = await self._post(channel, debt, at, piece)
        except DiscordAway:
            # It may stand there without us knowing.
            debt.looked = False
            if reach.there():
                self._later(debt)   # only this call, so there is no outage to wait for
        except discord.HTTPException as exc:
            if 400 <= exc.status < 500 and exc.status != 429:
                self._settle(debt, given_up=f"refused ({exc.status})")
            else:
                debt.looked = False
                self._later(debt, type(exc).__name__)
        else:
            self._settle(debt)
            await self._rest_again(debt.thread)

    def _later(self, debt: _Debt, why: str = "") -> None:
        """``why`` is what Discord has against it, which ends after some tries."""
        debt.tries += 1
        debt.again_at = time.monotonic() + AGAIN_SECS * 2 ** min(debt.tries - 1, TRIES)
        if why and debt.tries >= TRIES and debt.id in self._debts:
            self._settle(debt, given_up=why)

    async def _look(self, channel: Any, thread: str) -> None:
        """Find what stands in Discord already of all that this thread still gets."""
        debts = [d for d in self._debts.values() if d.thread == thread and not d.looked]
        since = min(d.at for d in debts) - _BEFORE_SECS
        known = await asyncio.to_thread(_known_ids, thread, since) | self._mine.get(thread, set())
        known.update(mirror.sent_from_app(self._bot._store, thread))
        me = self._bot.user.id
        after = discord.Object(discord.utils.time_snowflake(datetime.fromtimestamp(since, timezone.utc)))
        there = deque([m async for m in channel.history(limit=_MESSAGES, after=after, oldest_first=True)
                       if m.author.id == me and str(m.id) not in known])
        for debt in debts:
            for at, piece in enumerate(debt.pieces):
                if at in debt.found:
                    continue
                if not _shows(piece):
                    debt.found[at] = ""
                elif (same := next((m for m in there if _same(piece, m)), None)) is not None:
                    there.remove(same)
                    debt.found[at] = self._keep(thread, str(same.id))
            debt.looked = True

    async def _post(self, channel: Any, debt: _Debt, at: int, piece: dict) -> str:
        if not _shows(piece):
            return ""
        since = None
        if debt.thread not in self._told and time.time() - debt.at > NO_WORDS_SECS:
            since = debt.at
        embed = {"embed": discord.Embed.from_dict(piece["embed"])} if piece.get("embed") else {}
        first = ""
        for n, text in enumerate(_posts(piece, since)):
            sent = await channel.send(
                text or None, silent=True, allowed_mentions=discord.AllowedMentions.none(),
                nonce=f"late-{debt.id}-{at}-{n}"[:25], **(embed if n == 0 else {}))
            first = first or self._keep(debt.thread, str(sent.id))
        self._told.add(debt.thread)
        return first

    def _keep(self, thread: str, message_id: str) -> str:
        self._mine.setdefault(thread, set()).add(message_id)
        return message_id

    def _settle(self, debt: _Debt, *, given_up: str = "") -> None:
        """No await: what became of it is written down in one go."""
        self._debts.pop(debt.id, None)
        data: dict = {"of": debt.id, "thread": debt.thread}
        if given_up:
            data["given_up"] = given_up
            log.info("Late copies: event %d stays out of Discord: %s", debt.id, given_up)
        if ids := debt.ids:
            data["message_ids"] = ids
        # Without a thread, or an older version takes it for news in that thread.
        event_log.record(COPIED, "", data=data)
        self._fill_record(debt, ids)
        inst = self._bot._store.get_instance(debt.run) if debt.run else None
        if inst is not None and debt.kind == "result":
            known = inst.message_ids.setdefault("discord", [])
            for at, message_id in debt.found.items():
                if message_id and message_id not in known:
                    known.append(message_id)
                    if answer := debt.pieces[at].get("answer"):
                        inst.jsonl_uuid_by_msg_id[message_id] = answer
            self._bot._store.mark_dirty()
        self._tell_waiting()

    def _fill_record(self, debt: _Debt, ids: list[str]) -> None:
        store = self._bot._store
        record = store.get_app_send(debt.client_id) if debt.client_id else None
        if record and ids and record.get("message_ids") != ids:
            store.put_app_send(debt.client_id, debt.thread, ids)

    async def _rest_again(self, thread: str) -> None:
        """A message opens an archived thread. One that the owner closed is closed again."""
        if self.behind(thread):
            return
        store = self._bot._store
        closed_at = owner_marks.of(store, thread).closed_at
        lookup = self._bot._forums.thread_to_project(thread)
        if lookup is None or not owner_marks.is_closed(closed_at, lookup[1].last_turn_at, lookup[1].last_human_at):
            return
        if any(thread in closing["threads"] for closing in owner_marks.closings(store).values()):
            return  # that archives it itself
        try:
            found = await self._bot.fetch_channel(int(thread))
            if not getattr(found, "archived", True):
                await found.edit(archived=True)
        except Exception as exc:
            log.warning("Late copies: a closed session stays open in Discord (%s)", type(exc).__name__)


def _shows(piece: dict) -> bool:
    """Whether there is anything to post. Not for a line that was only a ping."""
    return bool((piece.get("content") or "").strip() or piece.get("embed") or piece.get("not_here"))


def _reworded(debt: _Debt, words: str) -> list[dict]:
    """The pieces of a message of the app with the words it got since."""
    names = [name for piece in debt.pieces for name in piece.get("not_here") or []]
    texts = mirror.copy_of(words, debt.not_here, files=bool(names))
    return [*({"content": text} for text in texts[:-1]),
            {"content": texts[-1]} | ({"not_here": names} if names else {})] if texts else []
