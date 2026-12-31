"""Look whether the search finds what was said, with random sentences of the owner's own.

    python scripts/search_check.py              # 40 sentences, half of them from before the event log
    python scripts/search_check.py 200          # more of them
    python scripts/search_check.py --seed 7     # the same ones again

It takes sentences out of the event log and out of the copy of the older
conversations, looks each one up through the code the app uses, and checks that the
right place in the right session comes out and that the page around it has it.

It only reads, opens no port and asks Discord nothing, so the bot can go on working.
It does not bring the index up to date either: the bot does that when the search page
of the app is opened. What is not in the index yet is counted apart.

It prints counts, times and ids, and never a text, a word or a title.

Exit 0 everything was found, 1 something was not, 2 refused, with the reason,
3 nothing is wrong, but part of it is not in the index yet (open the search page of
the app, wait until it is ready, and run this again).

Design note: docs/design/search.md. Harness: scripts/test_search.py.
"""

import _bootstrap  # noqa: F401  -- relaunches under .venv if deps are missing

import argparse
import asyncio
import contextlib
import logging
import os
import random
import sqlite3
import sys
import time
from collections import Counter
from collections.abc import Callable, Iterator, Mapping
from dataclasses import dataclass
from functools import partial
from pathlib import Path
from types import SimpleNamespace
from typing import Any

_SCRIPT_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(_SCRIPT_ROOT))

# Nothing that imports bot.config up here, see older_copy.py.
from older_copy import Refused, read_state, ready_filter  # noqa: E402

from bot.procutil import install_data_dir, install_root  # noqa: E402

FINE, WRONG, REFUSED, BEHIND = 0, 1, 2, 3

SENTENCES = 40
WORDS = (4, 9)              # how many words of a text are looked up, from and up to
TRIES = 50                  # draws for each sentence: many events are no text of anybody
MOST_PAGES = 400            # of one session, for a sentence that is said there very often

NOT_OPENED = "in a session the app does not open"
NOT_INDEXED = "not in the index yet"
FROM_DISCORD = "found, but the page around it has to come from Discord"


@dataclass(frozen=True)
class Sample:
    """One sentence, and where it stands."""
    thread: int
    place: str                  # as in the address of the app
    ids: tuple[int, ...]        # the messages of an old text
    words: str


class Shelf:
    """What a question asks of the bot's sessions, out of its own file."""

    log_on = True

    def __init__(self, state: Mapping[str, Any]) -> None:
        from bot.engine.waiting import thread_index

        discord = (state.get("platform_state") or {}).get("discord") or {}
        self._threads = thread_index(discord.get("forum_projects") or {}).threads

    def has_thread(self, tid: str) -> bool:
        return tid in self._threads

    def title(self, tid: str) -> str:
        return self._threads[tid].topic or ""

    def repo_of(self, tid: str) -> str:
        return self._threads[tid].repo or ""

    def state_of(self, _tid: str) -> str:
        return "done"

    def newest(self, project: str | None) -> list[str]:
        return [tid for tid, ref in self._threads.items() if project is None or ref.repo == project]

    def projects(self) -> list[str]:
        return sorted({ref.repo for ref in self._threads.values() if ref.repo})

    def summaries(self, ids: list[str]) -> list[dict]:
        return [{"id": tid} for tid in ids]


class AsItIs:
    """The index as the bot left it, in the place of the one that writes."""

    def __init__(self) -> None:
        from bot.app_server.search_index import State

        self.state = State(percent=None)

    def wake(self, _sent: object) -> int:
        return 0

    def wait(self, _number: int, _secs: float) -> None:
        pass

    def stop(self) -> None:
        return None


class Check:
    def __init__(self, data: Path, state: Mapping[str, Any], owner: int | None, seed: int) -> None:
        from bot.app_server.events import EventReader
        from bot.app_server.older import Older
        from bot.app_server.search import Search
        from bot.app_server.search_index import Folds
        from bot.discord.app_inbox import AppInbox

        self._file, log_file = data / "search.db", data / "events.db"
        self.shelf = Shelf(state)
        store = SimpleNamespace(list_app_sends=lambda: state.get("app_sends") or {})
        # The real one, for the way it reads. It gets no way to Discord.
        self._inbox = AppInbox(SimpleNamespace(_store=store, _is_owner=lambda id_: id_ == owner))   # type: ignore[arg-type]
        self._events = EventReader(log_file)
        self._folds = Folds(self._events)
        self._search = Search(self._file, log_file, self._inbox, AsItIs())  # type: ignore[arg-type]
        self._older = Older(SimpleNamespace(events=self._events, run=asyncio.to_thread), self._inbox)    # type: ignore[arg-type]
        self._sent = self._inbox.sent_from_app()
        self._random = random.Random(seed)
        self.apart: Counter[str] = Counter()
        self.wrong: list[str] = []
        self.first_page = 0
        self.asked: list[float] = []
        self.opened: list[float] = []

    # --- What is there ---

    def look(self) -> None:
        """Refuses when there is nothing to check, and says how far the index is."""
        from bot.app_server.events import LogUnavailable
        from bot.store import older_store, search_store

        try:
            with search_store.reading(self._file) as conn:
                meta = search_store.read_meta(conn)
                there = search_store.read_old_threads(conn)
                rows = conn.execute("SELECT count(*), count(DISTINCT thread) FROM said").fetchone()
        except (search_store.Unfit, sqlite3.Error, OSError) as exc:
            raise Refused(f"There is no index to look in ({type(exc).__name__}). Open the search page of the app,"
                          " and run this again a minute later.") from None
        try:
            with self._events.connection() as conn:
                latest = conn.execute("SELECT COALESCE(MAX(id), 0) FROM events").fetchone()[0]
                first = conn.execute("SELECT ts FROM events ORDER BY id LIMIT 1").fetchone()
        except LogUnavailable as exc:
            raise Refused(f"The event log can't be read ({exc}).") from None
        self._reached = meta.get("reached", 0)
        if first is None:
            raise Refused("The event log is empty.")
        if self._reached and (meta.get("log_start") != int(first[0] * 1000) or latest < self._reached):
            raise Refused("The index is of another event log. Open the search page of the app, and run this again.")
        kept = older_store.threads()
        self._there = there
        self._old = {id_: t for id_, t in (kept or {}).items() if t.messages and (
            t.covered is not None or t.state == older_store.GONE)}
        ready = sum(self._has_old(id_) for id_ in self._old)
        size = sum(f.stat().st_size for f in search_store.files(self._file) if f.exists())
        _say(f"The index has {rows[0]} texts of {rows[1]} sessions, in {size / 1e6:.0f} MB.")
        _say(f"It is at event {self._reached} of {latest}, and has {ready} of {len(self._old)} older conversations."
             + ("" if kept is not None else " There is no copy of them."))
        if "built" not in meta:
            _say("The first time it is made is not over yet.")

    def _has_old(self, thread: int) -> bool:
        from bot.app_server.search_index import as_kept

        return self._there.get(thread) == as_kept(self._old[thread])

    # --- Sentences ---

    def from_log(self) -> Iterator[Sample | None]:
        """Without end. None for a draw that is no text of anybody."""
        from bot.app_server.search_index import text_of

        with self._events.connection() as conn:
            ids = conn.execute("SELECT id, thread_id FROM events WHERE kind IN"
                               " ('inbound', 'result', 'message', 'list', 'card', 'file') AND thread_id != ''").fetchall()
        while ids:
            event, thread = self._random.choice(ids)
            fold = self._folds.get(int(thread), seen_to=self._reached) if str(thread).isdigit() else None
            item = fold.said(event) if fold else None
            sentence = self._sentence(text_of(item)) if item is not None else None
            if sentence is None or not self._opens(int(thread)):
                yield None
            elif fold is not None and event in fold.changed:     # since the index was brought up to date
                self.apart[NOT_INDEXED] += 1
                yield None
            else:
                yield Sample(int(thread), str(event), (), sentence)

    def from_old(self) -> Iterator[Sample | None]:
        from bot.app_server.older import MAX_ID, log_begins
        from bot.app_server.search_words import visible
        from bot.app_server.thread_fold import join_pieces
        from bot.store import older_store

        threads = list(self._old.values())
        sizes = [t.messages for t in threads]
        while threads:
            thread = self._random.choices(threads, sizes)[0]
            batch = older_store.batch(thread.id, MAX_ID, thread.messages + 1, whatever=True)
            if batch is None:
                yield None
                continue
            said = self._inbox.old_said([m for m in reversed(batch.messages) if not m.purged], batch.me,
                                        self._sent.get(thread.id, {}), lambda: None)
            begin = self._events.begin(str(thread.id))
            whole = [t for t in join_pieces(said) if not any(
                id_ >= log_begins(begin) or str(id_) in begin.message_ids for id_ in t.ids)]
            text = self._random.choice(whole) if whole else None
            sentence = self._sentence(visible(text.text)) if text else None
            if text is None or sentence is None or not self._opens(thread.id):
                yield None
            elif not self._has_old(thread.id):
                self.apart[NOT_INDEXED] += 1
                yield None
            else:
                yield Sample(thread.id, f"old-{text.ids[0]}", text.ids, sentence)

    def _opens(self, thread: int) -> bool:
        there = self.shelf.has_thread(str(thread))
        if not there:
            self.apart[NOT_OPENED] += 1
        return there

    def _sentence(self, text: str) -> str | None:
        """Some words in a row that a search can look for."""
        from bot.app_server.search_words import MAX_QUESTION, match, words
        from bot.platform.redact import redact_secrets

        parts = text.split()
        for _ in range(8 if parts else 0):
            size = self._random.randrange(*WORDS)
            start = self._random.randrange(max(1, len(parts) - size + 1))
            found = " ".join(parts[start:start + size])
            if len(found) <= MAX_QUESTION and match(words(found)) is not None and redact_secrets(found) == found:
                return found
        return None

    # --- Looking one up ---

    async def one(self, sample: Sample) -> None:
        trouble = await self._find(sample) or await self._open(sample)
        if trouble:
            self.wrong.append(f"session {sample.thread}, place {sample.place}: {trouble}")

    async def _find(self, sample: Sample) -> str | None:
        from bot.app_server.search import Question

        def has(answer: dict) -> bool:
            return any(group["thread"] == str(sample.thread) and any(
                hit["place"] == sample.place and any(piece.get("marked") for piece in hit["line"])
                for hit in group["hits"]) for group in answer["found"])

        began = time.perf_counter()
        answer = await self._search.ask("check", Question(sample.words), self.shelf)     # type: ignore[arg-type]
        self.asked.append(time.perf_counter() - began)
        if has(answer):
            self.first_page += 1
            return None
        # Something newer has the same words. It has to be found in its own session.
        cursor = None
        for _ in range(MOST_PAGES):
            answer = await self._search.ask("check", Question(sample.words, thread=str(sample.thread), cursor=cursor),
                                            self.shelf)   # type: ignore[arg-type]
            if has(answer):
                return None
            if answer["state"]["trouble"]:
                return "the index could not be asked"
            if (cursor := answer["cursor"]) is None:
                break
        return "not found"

    async def _open(self, sample: Sample) -> str | None:
        """As the app does with an address that has a place in it."""
        from bot.app_server.older import NotThere, Unreachable
        from bot.app_server.search_words import fold, holds, visible, words
        from bot.app_server.thread_fold import stands

        thread, began = str(sample.thread), time.perf_counter()
        if not sample.ids:
            event = int(sample.place)
            with self._events.connection() as conn:
                if not stands(conn, thread, event):
                    return "found, but its page would not open"
            page = await asyncio.to_thread(partial(self._events.page, thread, around=event, apart=True))
            there = any(e["id"] == event for e in page.events)
        else:
            try:
                answer = await self._older.around(thread, sample.ids[0])
            except Unreachable:
                self.apart[FROM_DISCORD] += 1
                return None
            except NotThere:
                return "found, but its page would not open"
            parts = [m["text"] for m in answer["messages"] if int(m["id"]) in sample.ids]
            there = len(parts) == len(sample.ids) and holds(fold(visible("\n".join(parts))), words(sample.words))
        self.opened.append(time.perf_counter() - began)
        return None if there else "found, but not on the page around it"

    async def run(self, count: int) -> int:
        """How many sentences were looked up."""
        done = 0
        for draw, wanted, where in ((self.from_log(), count - count // 2, "from the event log"),
                                    (self.from_old(), count // 2, "from before it")):
            got = 0
            for sample, _ in zip(draw, range(wanted * TRIES)):
                if got == wanted:
                    break
                if sample is not None:
                    await self.one(sample)
                    got += 1
            done += got
            _say(f"{got} of {wanted} sentences {where} looked up.")
        await self._search.stop()
        return done


def _say(text: str) -> None:
    print(text, flush=True)


def _times(what: str, secs: list[float]) -> None:
    if secs:
        ordered = sorted(secs)
        _say(f"{what}: half of them within {ordered[len(ordered) // 2] * 1000:.0f} ms, the slowest {ordered[-1] * 1000:.0f} ms.")


def command(argv: list[str] | None, data: Path, *, owner: int | None, get_ready: Callable[[Mapping[str, Any]], Any] = ready_filter) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("count", nargs="?", type=int, default=SENTENCES, help="how many sentences")
    parser.add_argument("--seed", type=int, help="take the same sentences as a run before")
    asked = parser.parse_args(argv)
    if asked.count < 1:
        parser.error("at least one sentence")
    seed = asked.seed if asked.seed is not None else random.SystemRandom().randrange(1_000_000)
    logging.disable(logging.CRITICAL)       # what the readers log is for the bot's own log
    try:
        state = read_state(data)
        get_ready(state)
        _say(f"Seed {seed}.")
        check = Check(data, state, owner, seed)
        check.look()
        done = asyncio.run(check.run(asked.count))
    except Refused as exc:
        print(f"Refused: {exc}", file=sys.stderr)
        return REFUSED
    except Exception as exc:
        # Never its words: they can be somebody's.
        print(f"Stopped: {type(exc).__name__}.", file=sys.stderr)
        return WRONG
    finally:
        logging.disable(logging.NOTSET)
    _say(f"{done - len(check.wrong)} found and opened, {check.first_page} of them on the first page.")
    _times("A question", check.asked)
    _times("The page around it", check.opened)
    for what, number in check.apart.items():
        _say(f"{number} apart: {what}.")
    for line in check.wrong:
        _say(f"WRONG  {line}")
    if check.wrong:
        return WRONG
    return BEHIND if check.apart[NOT_INDEXED] or not done else FINE


def main(argv: list[str] | None = None) -> int:
    root = install_root(_SCRIPT_ROOT)
    data = install_data_dir(root)
    os.chdir(root)
    with contextlib.suppress(OSError):
        os.nice(10)
    from bot import config
    config.DATA_DIR = data    # the installed bot's, also from a build worktree
    return command(argv, data, owner=config.DISCORD_USER_ID)


if __name__ == "__main__":
    sys.exit(main())
