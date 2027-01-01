"""Finds back what was said.

The index (``search_index.py``) says where words may be. What it points at is read
again from where it came from, as it stands now, and only that is ever shown.

What somebody searches for is private: it is in no log line, no error and no file.

Design note: ``docs/design/search.md``.
"""

from __future__ import annotations

import asyncio
import logging
import re
import sqlite3
import time
from collections.abc import Iterable, Iterator
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from pathlib import Path

from bot.app_server.events import Begin, EventReader, LogUnavailable
from bot.app_server.inbox import Inbox
from bot.app_server.model import World
from bot.app_server.older import log_begins
from bot.app_server.search_index import STOP_SECS, Folds, Index, Sent, text_of
from bot.app_server.search_words import fold, holds, line, match, visible, words
from bot.app_server.thread_fold import ThreadFold, join_pieces
from bot.platform.redact import redact_secrets
from bot.store import older_store, search_store

log = logging.getLogger(__name__)

PAGE = 20
PER_SESSION = 3
SESSIONS = 30
PROJECTS = 5
# How long a question waits for what was said just now, and how long it looks.
WAIT_SECS = 0.15
LOOK_SECS = 1.0
# How many messages on each side of an old one are read along to know what it is. Only
# a very long answer takes more than the first, and the last has to do.
ALONG = (3, 12, 100)
# The conversations it keeps worked out, in characters. One question goes through most
# of them, and working one out takes milliseconds.
ROOM_CHARS = 10_000_000
# The sessions a later page leaves out, because their first lines are there already.
MAX_LEFT_OUT = 100
_CURSOR = re.compile(r"\d{1,19}(?:~\d{1,20}){0,%d}" % MAX_LEFT_OUT)
_STEPS = 4000       # of SQLite, between two looks at the clock


class Superseded(Exception):
    """The same device asked something newer, or the server stops."""


class BadPlace(ValueError):
    """Not a cursor of this server."""


class _TimeIsUp(Exception):
    pass


@dataclass(frozen=True)
class Question:
    words: str
    project: str | None = None
    mine: bool = False
    thread: str | None = None
    cursor: str | None = None


@dataclass
class _Turn:
    """One question on its way. ``over`` is set on the loop and read by the worker."""
    over: bool = False
    until: float = 0.0

    def go_on(self) -> None:
        if self.over:
            raise Superseded

    def has_time(self) -> bool:
        return time.monotonic() < self.until


@dataclass
class _Group:
    thread: int
    hits: list[dict] = field(default_factory=list)
    more: bool = False


@dataclass
class _Page:
    groups: dict[int, _Group] = field(default_factory=dict)
    cursor: str | None = None
    stopped: bool = False
    # Nothing could be asked of the log, or of the index.
    no_log: bool = False
    trouble: bool = False


class Search:
    """Made and used on the event loop. A question is answered in a thread of its
    own: a slow one holds up no page."""

    def __init__(self, file: Path, events_file: Path, inbox: Inbox, index: Index | None = None) -> None:
        self._inbox = inbox
        self._file = file
        self._index = index or Index(file, EventReader(events_file), inbox)
        self._events = EventReader(events_file)
        self._folds = Folds(self._events, ROOM_CHARS)
        self._pool = ThreadPoolExecutor(1, thread_name_prefix="app-search")
        self._turns: dict[str, _Turn] = {}
        self._names: dict[str, str] = {}

    def look(self) -> int:
        """Take in what is new. Holds nothing up, and may be called at any time."""
        return self._index.wake(self._inbox.sent_from_app())

    async def ask(self, device: str, asked: Question, world: World) -> dict:
        """``SearchResponse`` in app/contract/api.ts. Raises ``Superseded`` when this
        device asks something else before it is done, and ``BadPlace``."""
        turn = _Turn()
        if (was := self._turns.get(device)) is not None:
            was.over = True
        self._turns[device] = turn
        try:
            sent = self._inbox.sent_from_app()
            number = self._index.wake(sent)
            return await asyncio.get_running_loop().run_in_executor(
                self._pool, self._answer, turn, asked, world, sent, number)
        finally:
            turn.over = True
            if self._turns.get(device) is turn:
                del self._turns[device]

    async def stop(self) -> None:
        """Before the inbox and the source stop. Within a second, and never raises."""
        for turn in self._turns.values():
            turn.over = True
        self._pool.shutdown(wait=False, cancel_futures=True)
        thread = self._index.stop()
        until = time.monotonic() + STOP_SECS
        while thread is not None and thread.is_alive() and time.monotonic() < until:
            await asyncio.sleep(0.01)
        if thread is not None and thread.is_alive():
            log.warning("App: the index of the search did not stop in time")

    # --- In the worker ---

    def _answer(self, turn: _Turn, asked: Question, world: World, sent: Sent, number: int) -> dict:
        turn.go_on()
        typed = words(asked.words)
        # A key somebody pasted is not looked for, and the answer does not say so.
        wanted = [] if redact_secrets(asked.words) != asked.words else typed
        wanted_match = match(wanted) if wanted else None
        page = _Page()
        sessions: list[str] = []
        projects: list[str] = []
        before, left_out = _place(asked.cursor)
        if wanted and asked.cursor is None and asked.thread is None and not asked.mine:
            sessions, projects = self._by_name(world, asked.project, wanted, turn)
        if wanted_match is not None and world.log_on:
            self._index.wait(number, WAIT_SECS)
            turn.until = time.monotonic() + LOOK_SECS
            page = self._look_up(turn, asked, world, sent, wanted, wanted_match, before, left_out)
        state = self._index.state
        return {
            "sessions": world.summaries(sessions[:SESSIONS]), "more_sessions": len(sessions) > SESSIONS,
            "projects": projects[:PROJECTS],
            "found": [{
                "thread": str(g.thread), "title": world.title(str(g.thread)), "repo": world.repo_of(str(g.thread)),
                "state": world.state_of(str(g.thread)), "hits": g.hits, "more": g.more,
            } for g in page.groups.values()],
            "cursor": page.cursor,
            "state": {
                "names_only": match(typed) is None,
                "reading": state.percent, "older": state.old, "stopped": page.stopped,
                "log": world.log_on and state.log and not page.no_log, "trouble": state.broken or page.trouble,
            },
        }

    def _by_name(self, world: World, project: str | None, wanted: list[str], turn: _Turn) -> tuple[list[str], list[str]]:
        """Sessions with all the words in their name, or in that and their project's.
        The newest first. And the projects themselves."""
        found = []
        for tid in world.newest(project):
            turn.go_on()
            title = self._folded(world.title(tid))
            in_title = [word in title for word in wanted]
            if any(in_title) and (all(in_title) or holds(f"{title}\n{self._folded(world.repo_of(tid))}", wanted)):
                found.append(tid)
        projects = [] if project is not None else [name for name in world.projects() if holds(self._folded(name), wanted)]
        return found, projects

    def _folded(self, name: str) -> str:
        if name not in self._names:
            if len(self._names) > 20_000:
                self._names.clear()
            self._names[name] = fold(name)
        return self._names[name]

    def _look_up(self, turn: _Turn, asked: Question, world: World, sent: Sent, wanted: list[str], wanted_match: str,
                 before: int, left_out: list[int]) -> _Page:
        page = _Page()
        if asked.thread is not None:
            only: list[int] | None = [int(asked.thread)]
        else:
            only = None if asked.project is None else [int(t) for t in world.newest(asked.project)]
        reader = _Reader(self._events, self._folds, self._inbox, sent, turn)
        count, place = 0, before
        full, not_here = list(left_out), []      # the sessions that are left out from here on
        try:
            with search_store.reading(self._file) as conn:
                conn.set_progress_handler(lambda: turn.over or not turn.has_time(), _STEPS)

                def rows_from(before: int) -> Iterator[search_store.Found]:
                    return search_store.candidates(conn, wanted_match, before=before, threads=only,
                                                   who="owner" if asked.mine else None, without=full + not_here)

                rows = rows_from(before)
                while (row := next(rows, None)) is not None:
                    turn.go_on()
                    if not turn.has_time():
                        raise _TimeIsUp
                    group = page.groups.get(row.thread)
                    leave = not world.has_thread(str(row.thread))
                    if not leave and (hit := reader.hit(row, wanted)) is not None:
                        if group is not None and len(group.hits) == PER_SESSION and asked.thread is None:
                            group.more = leave = True
                        elif count == PAGE:
                            page.cursor = _cursor(row.row + 1, full)
                            return page
                        else:
                            page.groups.setdefault(row.thread, _Group(row.thread)).hits.append(hit)
                            count += 1
                    place = row.row
                    if leave:
                        # One long session must cost nothing and hide nothing.
                        (not_here if group is None else full).append(row.thread)
                        rows = rows_from(place)
        except LogUnavailable:
            page.no_log = True
        except (_TimeIsUp, search_store.Unfit, sqlite3.Error, OSError) as exc:
            turn.go_on()
            if isinstance(exc, _TimeIsUp) or not turn.has_time():
                page.stopped, page.cursor = True, _cursor(place, full)
            elif not isinstance(exc, search_store.Unfit):
                page.trouble = True
                log.warning("App: the index of the search could not be asked (%s)", type(exc).__name__)
        return page


class _Reader:
    """Reads what the index points at from where it came from, for one question."""

    def __init__(self, events: EventReader, folds: Folds, inbox: Inbox, sent: Sent, turn: _Turn) -> None:
        self._events = events
        self._folds = folds
        self._inbox = inbox
        self._sent = sent
        self._turn = turn
        self._begins: dict[int, Begin] = {}
        self._now: dict[int, ThreadFold] = {}

    def hit(self, row: search_store.Found, wanted: list[str]) -> dict | None:
        """``SearchHit``, or None when the words are not there, or not any more. The
        index is no more than a hint: it can be behind, and it says "maybe"."""
        found = self._said(row, wanted) if row.store == search_store.LOG else self._said_before(row, wanted)
        if found is None:
            return None
        at, who, text = found
        if not holds(fold(text), wanted):
            return None
        place = str(row.place) if row.store == search_store.LOG else f"old-{row.place}"
        return {"at": at, "from": who, "place": place, "line": line(text, wanted)}

    def _said(self, row: search_store.Found, wanted: list[str]) -> tuple[float, str, str] | None:
        # Looked at once in a question, which is a second at most.
        now = self._now.get(row.thread)
        if now is None:
            now = self._now[row.thread] = self._folds.get(row.thread, go_on=self._turn.go_on)
        item = now.said(row.place)
        # Most of what the index says "maybe" about does not have the words, and the
        # filter costs far more than looking. What passes here is filtered and looked at.
        if item is None or not holds(fold(text_of(item, as_logged=True)), wanted):
            return None
        return item.ts, item.who, text_of(item)

    def _said_before(self, row: search_store.Found, wanted: list[str]) -> tuple[float, str, str] | None:
        sent = self._sent.get(row.thread, {})
        part = None
        for side in ALONG:
            kept = older_store.along(row.thread, row.ids, side)
            if kept is None:
                return None
            self._turn.go_on()
            part = self._inbox.old_whole(kept, row.ids[0], row.ids[-1], sent)
            if part is not None:
                break
        for as_kept in (True, False):       # as in ``_said``
            said = self._inbox.old_said(kept.messages if part is None else part, kept.me, sent, self._turn.go_on, as_kept=as_kept)
            whole = next((text for text in join_pieces(said) if text.ids == row.ids), None)
            # Something of it is gone or shows as something else now: the index is behind.
            if whole is None:
                return None
            text = visible(whole.text)
            if as_kept and not holds(fold(text), wanted):
                return None
        # As ``Older.page``: from where the log begins it is the log that counts.
        begin = self._begins.get(row.thread)
        if begin is None:
            begin = self._begins[row.thread] = self._events.begin(str(row.thread))
        limit = log_begins(begin)
        if any(id_ >= limit or str(id_) in begin.message_ids for id_ in row.ids):
            return None
        return whole.at, whole.who, text


def _cursor(before: int, full: Iterable[int]) -> str:
    return "~".join(map(str, (before, *list(full)[-MAX_LEFT_OUT:])))


def _place(cursor: str | None) -> tuple[int, list[int]]:
    if cursor is None:
        return search_store.MAX_ROW, []
    if not (cursor.isascii() and _CURSOR.fullmatch(cursor)):
        raise BadPlace
    before, *full = map(int, cursor.split("~"))
    return min(before, search_store.MAX_ROW), full
