"""Copy what was said before the event log was there from Discord into ``older.db``.

    python scripts/older_copy.py run                # copy what is not there yet, or go on after a stop
    python scripts/older_copy.py run --limit 20     # only so many threads
    python scripts/older_copy.py run --again        # look for newer messages in copied threads too
    python scripts/older_copy.py run --gone-too     # ask once more for threads Discord did not know
    python scripts/older_copy.py state              # how far it is, without asking Discord anything
    python scripts/older_copy.py state --failed     # and the ids of the threads that failed
    python scripts/older_copy.py compare            # read 20 random threads again and look what differs

It only reads from Discord, at most two requests a second, while the bot goes on
working. Stop it with Ctrl+C or ``kill`` whenever you want: it ends after the
page it is on, and the next run goes on there. Being killed for real costs that
one page.

It prints numbers. No title and no text, and ids only for ``state --failed`` and
for the messages that ``compare`` finds different.

Exit 0 done, 1 stopped halfway (run it again), 2 refused, with the reason,
3 done, but some threads failed. For ``compare`` 0 means that everything is in
order, and 1 that something is not or that it could not finish.

Design note: docs/design/older-copy.md. Harness: scripts/test_older_copy.py.
"""

import _bootstrap  # noqa: F401  -- relaunches under .venv if deps are missing

import argparse
import contextlib
import http.client
import json
import os
import random
import re
import signal
import sqlite3
import sys
import time
from collections import Counter
from collections.abc import Callable, Iterator, Mapping
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any

_SCRIPT_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(_SCRIPT_ROOT))

# Nothing that imports bot.config up here: it resolves DATA_DIR against the
# working directory and creates it. main() goes to the install root first.
from bot.procutil import install_data_dir, install_root, read_dotenv  # noqa: E402

DONE, HALFWAY, REFUSED, SOME_FAILED = 0, 1, 2, 3

HOST = "discord.com"
BASE = "/api/v10"
_PATHS = re.compile(r"/users/@me|/channels/\d+/messages\?limit=\d+(&before=\d+)?")
PAGE = 100
TIMEOUT_SECS = 30

GAP_SECS = 0.5                      # between the starts of two requests
TRY_AGAIN_SECS = (5, 20, 60)        # after a fault of Discord's or of the line
LIMIT_EXTRA_SECS = 60               # on top of what Discord says, doubled each time in a row
LIMITS_IN_A_ROW = 5
LONGEST_WAIT_SECS = 15 * 60
REFUSALS_IN_A_ROW = 25
FILTER_FAULTS_IN_A_ROW = 5
SAY_EVERY_SECS = 30
# How far below what is copied already a later stretch goes. A message that is
# there twice is ignored.
OVERLAP = 5 * 60 * 1000 << 22


class Refused(Exception):
    """Exit 2 with this sentence."""


class Stopped(Exception):
    """Exit 1 with this sentence. What is copied stays."""


class Trouble(Exception):
    """This could not be read, and the reason may be the thread or everything."""


class NotAllowed(Exception):
    """Discord's own answer that this thread is not there (404) or closed (403)."""

    def __init__(self, status: int) -> None:
        super().__init__(f"http {status}")
        self.status = status


# --- Asking Discord -----------------------------------------------------------


def _connect() -> http.client.HTTPConnection:
    return http.client.HTTPSConnection(HOST, timeout=TIMEOUT_SECS)


_now = time.monotonic
_sleep = time.sleep


class Discord:
    """Reads, one at a time and slowly. There is no way to do anything else."""

    def __init__(self, token: str) -> None:
        self._headers = {"Authorization": f"Bot {token}", "User-Agent": "DiscordBot (older-copy, 1.0)"}
        self._conn: http.client.HTTPConnection | None = None
        self._last = float("-inf")
        self.requests = 0
        self.stopping = False

    def stop(self, *_signal: object) -> None:
        self.stopping = True

    def close(self) -> None:
        if self._conn is not None:
            self._conn.close()
            self._conn = None

    def _wait(self, secs: float) -> None:
        """In small pieces, so that a stop does not have to wait for it."""
        until = _now() + secs
        while not self.stopping and (left := until - _now()) > 0:
            _sleep(min(left, 0.25))
        if self.stopping:
            raise Stopped("Stopped on request.")

    def _once(self, path: str) -> tuple[int, float, Any]:
        """The status, how long Discord says to wait, and the JSON or None."""
        if not _PATHS.fullmatch(path):
            raise ValueError("not something this script reads")
        self._wait(self._last + GAP_SECS - _now())
        self._last = _now()
        self.requests += 1
        try:
            if self._conn is None:
                self._conn = _connect()
            self._conn.request("GET", BASE + path, headers=self._headers)
            answer = self._conn.getresponse()
            text = answer.read()
        except (OSError, http.client.HTTPException):
            self.close()
            raise Trouble("no connection") from None
        try:
            body = json.loads(text)
        except ValueError:
            body = None
        said = [body.get("retry_after") if isinstance(body, dict) else None, answer.getheader("Retry-After")]
        wait = 0.0
        for value in said:
            with contextlib.suppress(TypeError, ValueError):
                wait = max(wait, float(value))
        return answer.status, wait, body

    def get(self, path: str, *, tries: bool = True) -> Any:
        limits = 0
        again = list(TRY_AGAIN_SECS) if tries else []
        while True:
            try:
                status, wait, body = self._once(path)
                if status == 429:
                    limits += 1
                    wait += LIMIT_EXTRA_SECS * 2 ** (limits - 1)
                    if limits >= LIMITS_IN_A_ROW or wait > LONGEST_WAIT_SECS:
                        raise Stopped("Discord says that this is too much, again and again. Try later.")
                    self._wait(wait)
                    continue
                limits = 0
                if status == 401:
                    raise Refused("Discord does not accept the bot's token.")
                if status == 200 and body is not None:
                    return body
                # With a code it is Discord that answers, and about this thread. A page
                # of something in between is not.
                if status in (403, 404) and isinstance(body, dict) and body.get("code"):
                    raise NotAllowed(status)
                raise Trouble("no json" if status == 200 else f"http {status}")
            except Trouble:
                if not again:
                    raise
                self._wait(again.pop(0))

    def messages(self, thread: int, before: int | None, count: int = PAGE, *, tries: bool = True) -> list[dict]:
        """The ones right before an id, the newest first."""
        found = self.get(f"/channels/{thread}/messages?limit={count}" + (f"&before={before}" if before else ""), tries=tries)
        try:
            if before and any(int(m["id"]) >= before for m in found):
                raise Trouble("other messages than asked for")
            return sorted(found, key=lambda m: int(m["id"]), reverse=True)
        except (TypeError, KeyError, ValueError):
            raise Trouble("no messages") from None


# --- What the bot knows -------------------------------------------------------


def read_state(data: Path) -> dict:
    """The bot's own file, only read. Never through its store: that one writes."""
    try:
        state = json.loads((data / "state.json").read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise Refused(f"state.json can't be read ({type(exc).__name__}).") from None
    if not isinstance(state, dict):
        raise Refused("state.json can't be read.")
    return state


def ready_filter(state: Mapping[str, Any]) -> int:
    """Tell the filter what it knows inside the bot, or refuse. Without this it does
    not look for the keys in the projects' own .env files, and says nothing."""
    from bot import keyfiles, paths, vault

    repos = state.get("repos")
    # The other machine may have written them last, as in the bot's own store.
    known = {n: paths.translate(p) for n, p in repos.items() if isinstance(p, str) and p} if isinstance(repos, dict) else {}
    if not known:
        raise Refused("state.json has no projects in it, so the filter can't look for their keys.")
    if not vault.is_available():
        raise Refused("The stored secrets can't be read, so the filter can't look for them.")
    keyfiles.set_repo_roots(known)
    return len(known)


@dataclass(frozen=True)
class Talk:
    """A thread that was there before the log."""
    id: int
    title: str
    project: str


@dataclass(frozen=True)
class Known:
    """What to copy, and what goes with it."""
    talks: list[Talk]
    places: dict[str, str]          # names of threads and forums by id
    sends: dict[str, str]           # message id to the app's id of the send
    limit: Callable[[int], int | None]


def known(state: Mapping[str, Any], data: Path) -> Known:
    from bot.app_server.events import EventReader, LogUnavailable
    from bot.app_server.model import created_at
    from bot.app_server.older import log_begins
    from bot.discord.older_form import hide
    from bot.engine.waiting import thread_index

    discord = (state.get("platform_state") or {}).get("discord") or {}
    forums = discord.get("forum_projects") or {}
    index = thread_index(forums)
    log = EventReader(data / "events.db")
    try:
        began = log.index().started_at
    except LogUnavailable as exc:
        raise Refused(f"The event log can't be read ({exc}).") from None
    if began is None:
        raise Refused("The event log is empty, so there is no telling what was before it.")
    if not index.threads:
        raise Refused("state.json has no threads in it.")
    # The newest first: they are what somebody looks for.
    talks = [Talk(int(tid), hide(ref.topic), hide(ref.repo or ""))
             for tid, ref in sorted(index.threads.items(), key=lambda item: -int(item[0]) if item[0].isdigit() else 0)
             if tid.isdigit() and created_at(tid) < began]
    places = {tid: ref.topic for tid, ref in index.threads.items()}
    places |= {str(p["forum_channel_id"]): str(p.get("repo_name") or name) for name, p in forums.items() if p.get("forum_channel_id")}
    sends = {str(message): client for client, record in (state.get("app_sends") or {}).items()
             for message in record.get("message_ids") or ()}

    def limit(thread: int) -> int | None:
        """Where the log begins for it. None: it has nothing in there."""
        try:
            begin = log.begin(str(thread))
        except LogUnavailable as exc:
            raise Stopped(f"The event log can't be read any more ({exc}).") from None
        return None if begin.ts is None else log_begins(begin)

    return Known(talks, places, sends, limit)


# --- What is left to do -------------------------------------------------------


@dataclass(frozen=True)
class Stretch:
    """From ``top`` down to ``floor``, going on before ``at``. ``top`` is None for a
    thread without events: up to the newest message Discord has, by Discord's own
    clock and not by ours."""
    top: int | None
    floor: int
    at: int | None


def next_stretch(row: Any, limit: int | None, *, again: bool = False, gone_too: bool = False) -> Stretch | None:
    """What is not copied yet of a thread. ``row``: what the store has of it."""
    from bot.store import older_store as store

    if row is None:
        return Stretch(limit, 0, limit)
    if row.state == store.GONE and not gone_too:
        return None
    if row.at is not None and (row.covered is None or row.covered < row.top):
        return Stretch(row.top, row.floor, row.at)
    if row.state == store.COMPLETE:
        if limit is not None and row.covered >= limit or limit is None and not again:
            return None
    # It went on after it was copied, or its first try failed: only what lies between.
    return Stretch(limit, max(0, (row.covered or 0) - OVERLAP), limit)


def count(threads: Mapping[int, Any], what: Known) -> Counter:
    """How many are in which state, going by what still has to be done."""
    from bot.store import older_store as store

    found: Counter = Counter()
    for talk in what.talks:
        row = threads.get(talk.id)
        if row is None or row.state not in (store.GONE, store.FAILED) and next_stretch(row, what.limit(talk.id)):
            found["not done"] += 1
        else:
            found[row.state] += 1
    found["messages"] = sum(row.messages for row in threads.values())
    return found


def _say(text: str) -> None:
    print(text, flush=True)


def _say_count(found: Mapping[str, int], total: int) -> None:
    _say(f"{found['complete']} complete, {found['gone']} gone, {found['failed']} failed, {found['not done']} not done, "
         f"of {total} threads. {found['messages']} messages in the copy.")


# --- Copying ------------------------------------------------------------------


class Copier:
    def __init__(self, discord: Discord, writer: Any, what: Known, *, again: bool, gone_too: bool) -> None:
        self.discord, self.writer, self.what = discord, writer, what
        self._again, self._gone_too = again, gone_too
        # Refused since the last answer. Only another answer says that it was about
        # the thread and not about everything, so until then nothing is written.
        self._held: list[tuple[Talk, str, str]] = []
        self._answered: int | None = None
        self._troubles = self._filter_faults = 0
        self.new = 0

    def thread(self, talk: Talk) -> None:
        """All there is to do for one."""
        from bot.store import older_store as store

        again = self._again
        try:
            while stretch := next_stretch(self.writer.thread(talk.id), self.what.limit(talk.id),
                                          again=again, gone_too=self._gone_too):
                again = again and stretch.at != stretch.top    # looked above it now
                self._copy(talk, stretch)
        except NotAllowed as exc:
            self._held.append((talk, store.GONE if exc.status == 404 else store.FAILED, str(exc)))
            self._troubles = 0
            if len(self._held) >= REFUSALS_IN_A_ROW:
                self.settle()
        except Trouble as exc:
            self._held.append((talk, store.FAILED, str(exc)))
            self._troubles += 1
            if self._troubles == 2:
                self.settle()

    def _copy(self, talk: Talk, stretch: Stretch) -> None:
        from bot.discord import older_form
        from bot.store import older_store as store

        top, at = stretch.top, stretch.at
        while True:
            page = self.discord.messages(talk.id, at)
            self._answer(talk.id)
            ids = [int(m["id"]) for m in page]
            if top is None:
                top = ids[0] + 1 if ids else talk.id
            try:
                kept = [(id_, older_form.stored(m, sent=self.what.sends.get(str(id_)), places=self.what.places))
                        for id_, m in zip(ids, page)]
            except Exception:
                # Never raw. What went wrong is not said: it can hold the text.
                self.writer.refused(talk.id, store.FAILED, "filter", title=talk.title, project=talk.project)
                self._filter_faults += 1
                if self._filter_faults >= FILTER_FAULTS_IN_A_ROW:
                    raise Stopped(f"The filter failed in {FILTER_FAULTS_IN_A_ROW} threads in a row.") from None
                raise _Next from None
            at = min(ids, default=at if at is not None else top)
            done = len(page) < PAGE or at <= stretch.floor
            self.new += self.writer.keep(talk.id, kept, top=top, floor=stretch.floor, at=at, done=done,
                                         title=talk.title, project=talk.project)
            if done:
                self._filter_faults = 0
                return

    def _answer(self, thread: int) -> None:
        self._answered = thread
        self._troubles = 0
        for talk, state, error in self._held:
            self.writer.refused(talk.id, state, error, title=talk.title, project=talk.project)
        self._held.clear()

    def settle(self) -> None:
        """Was it about those threads? Ask for one that did answer before."""
        from bot.store import older_store as store

        if not self._held:
            return
        before = [self._answered] if self._answered else [
            row.id for row in self.writer.threads().values() if row.state == store.COMPLETE and row.messages][-3:]
        for thread in before:
            with contextlib.suppress(NotAllowed, Trouble):
                self.discord.messages(thread, None, 1, tries=False)
                return self._answer(thread)
        kinds = Counter(error for _, _, error in self._held)
        raise Stopped("Discord gives no thread any more (" + ", ".join(f"{n} times {kind}" for kind, n in kinds.items())
                      + "), so something else is wrong. Those threads are as they were.")


class _Next(Exception):
    """Go on with the next thread."""


@contextlib.contextmanager
def _ends_after_a_page(discord: Discord) -> Iterator[None]:
    was = {s: signal.signal(s, discord.stop) for s in (signal.SIGINT, signal.SIGTERM)}
    try:
        yield
    finally:
        for s, handler in was.items():
            signal.signal(s, handler)


def _who(discord: Discord) -> int:
    """The bot's own id. The app can only tell an answer from a guest's words by it."""
    try:
        return int(discord.get("/users/@me")["id"])
    except NotAllowed as exc:
        raise Refused(f"Discord does not say who the bot is ({exc}).") from None
    except Trouble as exc:
        raise Stopped(f"Discord does not answer ({exc}). Try later.") from None
    except (KeyError, TypeError, ValueError):
        raise Refused("Discord does not say who the bot is.") from None


def _check_me(discord: Discord, writer: Any) -> None:
    me = _who(discord)
    if writer.me() not in (None, me):
        raise Refused("The copy was made with another bot.")
    writer.set_me(me)


def _left(secs: float) -> str:
    return f"{secs / 60:.0f} min left" if secs >= 60 else "under a minute left"


def run(data: Path, token: str | None, *, limit: int | None = None, again: bool = False, gone_too: bool = False) -> int:
    from bot.store import older_store as store

    if not token:
        raise Refused("DISCORD_BOT_TOKEN is not set in the bot's .env.")
    state = read_state(data)
    projects = ready_filter(state)
    what = known(state, data)
    _say(f"The filter knows the keys of {projects} projects. {len(what.talks)} threads are from before the event log.")
    discord = Discord(token)
    ended = None
    with contextlib.ExitStack() as stack:
        try:
            stack.enter_context(store.only_one(store.lock_path()))
        except store.InUse:
            raise Refused("Another copier is running, or the purge is.") from None
        try:
            writer = store.Writer(store.path())
        except store.StoreError as exc:
            raise Refused(f"{exc}. It was left as it is.") from None
        stack.callback(writer.close)
        stack.callback(discord.close)
        stack.enter_context(_ends_after_a_page(discord))
        try:
            _check_me(discord, writer)
            _work(Copier(discord, writer, what, again=again, gone_too=gone_too), what, limit, again, gone_too)
        except Stopped as exc:
            ended = str(exc)
        except sqlite3.Error as exc:
            ended = f"The copy could not be written ({type(exc).__name__})."
        found = None
        try:
            found = count(writer.threads(), what)
        except Stopped as exc:
            ended = ended or str(exc)    # what went wrong first is the reason
        except sqlite3.Error as exc:
            ended = ended or f"The copy could not be read ({type(exc).__name__})."
    if ended:
        _say(f"{ended} What was copied is kept, and the next run goes on from there.")
    if found is not None:
        _say_count(found, len(what.talks))
    if ended:
        return HALFWAY
    return SOME_FAILED if found["failed"] else DONE


def _work(copier: Copier, what: Known, limit: int | None, again: bool, gone_too: bool) -> None:
    rows = copier.writer.threads()
    todo = [talk for talk in what.talks
            if next_stretch(rows.get(talk.id), what.limit(talk.id), again=again, gone_too=gone_too)]
    ready, had = len(what.talks) - len(todo), sum(row.messages for row in rows.values())
    todo = todo[:limit]
    began = said = _now()
    for at, talk in enumerate(todo, 1):
        with contextlib.suppress(_Next):
            copier.thread(talk)
        if (now := _now()) - said >= SAY_EVERY_SECS:
            said = now
            _say(f"{ready + at} of {len(what.talks)} threads, {had + copier.new} messages, "
                 f"{_left((now - began) / at * (len(todo) - at))}")
    copier.settle()


# --- The state ----------------------------------------------------------------


def say_state(data: Path, *, failed: bool = False) -> int:
    from bot.store import older_store as store

    what = known(read_state(data), data)
    rows: dict[int, Any] = {}
    try:
        with store.reading(store.path()) as conn:
            rows = store.read_threads(conn)
    except FileNotFoundError:
        _say("There is no copy yet.")
    except (store.StoreError, sqlite3.Error) as exc:
        raise Refused(f"The copy can't be read ({type(exc).__name__}).") from None
    _say_count(count(rows, what), len(what.talks))
    if failed:
        for row in rows.values():
            if row.state == store.FAILED:
                _say(f"{row.id}  {row.error}")
    return DONE


# --- The comparison -----------------------------------------------------------

LARGEST = 10
IDS_SHOWN = 10
# What can happen to a message after it was copied, and needs nothing done.
_LATER = ("edited since", "deleted in Discord since", "emptied by hand", "author has another name now")
_KEY = "a key in the copy"
# Threads where more can go wrong: files, cards somebody made, and texts in pieces.
_SPECIAL = ("""body LIKE '%"files":[%'""", """body LIKE '%"fields":[%'""", "CASE WHEN json_valid(body) THEN length(json_extract(body, '$.text')) >= 1900 END")


def _pick(conn: sqlite3.Connection, threads: Mapping[int, Any], wanted: int, chance: random.Random) -> list[Any]:
    """A third of the special ones, one of the largest, and the rest from all."""
    from bot.store import older_store as store

    whole = {id_: row for id_, row in sorted(threads.items()) if row.state == store.COMPLETE}
    found = [chance.choice(sorted(whole, key=lambda id_: -whole[id_].messages)[:LARGEST])] if whole else []
    pools = [[id_ for (id_,) in conn.execute(f"SELECT DISTINCT thread_id FROM messages WHERE {where} ORDER BY thread_id")
              if id_ in whole] for where in _SPECIAL]
    for at in range(wanted // 3):
        if left := [id_ for id_ in pools[at % len(pools)] if id_ not in found]:
            found.append(chance.choice(left))
    rest = [id_ for id_ in whole if id_ not in found]
    found += chance.sample(rest, min(len(rest), max(0, wanted - len(found))))
    return [whole[id_] for id_ in found[:wanted]]


def _moment(text: Any) -> float:
    return datetime.fromisoformat(text).timestamp() if text else 0.0


def _plain_differences(raw: Mapping[str, Any], id_: int, form: Mapping[str, Any]) -> Iterator[str]:
    """Discord's JSON next to what is kept. On purpose without ``older_form``: a
    mistake in there should not be made here again."""
    from bot.app_server.model import created_at
    from bot.platform.redact import redact_secrets

    author, kept = raw.get("author") or {}, form.get("author") or {}
    if abs(_moment(raw["timestamp"]) - created_at(str(id_))) > 0.002:
        yield "time"
    if str(author.get("id")) != kept.get("id") or bool(author.get("bot")) != kept.get("bot", False):
        yield "author"
    elif redact_secrets(str(author.get("global_name") or author.get("username") or "")) != kept.get("name", ""):
        yield "author has another name now"
    if raw.get("type", 0) != form.get("type"):
        yield "kind of message"
    text = str(raw.get("content") or "").encode("utf-8", "replace").decode("utf-8")
    if redact_secrets(text) != form.get("text", ""):
        yield "text"
    if len(raw.get("attachments") or ()) != len(form.get("files") or ()):
        yield "number of files"
    if len(raw.get("embeds") or ()) != len(form.get("cards") or ()):
        yield "number of cards"


def _differences(thread: int, there: list[dict], here: list[Any], what: Known, me: int) -> Iterator[tuple[str, int]]:
    """What differs, and in which message. ``there``: from Discord. ``here``: from the copy."""
    from bot.discord import older, older_form

    raws = {int(m["id"]): m for m in there}
    kept = {m.id: m for m in here}
    yield from (("not in the copy", id_) for id_ in raws.keys() - kept.keys())
    same = []    # what has to read the same on both roads
    for id_, mine in sorted(kept.items()):
        if mine.purged:
            yield "emptied by hand", id_
            if mine.body:
                yield "emptied, and there is something in it", id_
            continue
        if older_form.filtered(mine.body) != mine.body:
            yield _KEY, id_
        raw = raws.get(id_)
        if raw is None:
            yield "deleted in Discord since", id_
        elif _moment(raw.get("edited_timestamp")) > _moment(mine.body.get("edited")):
            yield "edited since", id_
        else:
            yield from ((kind, id_) for kind in _plain_differences(raw, id_, mine.body))
            same.append(id_)

    from_app = what.sends | {str(id_): kept[id_].body["sent"] for id_ in same if kept[id_].body.get("sent")}
    # Who the owner is makes no difference, as long as both sides are told the same.
    owner = next((int(raws[id_]["author"]["id"]) for id_ in same if not raws[id_]["author"].get("bot")), 0)

    def shown(messages: list[Any]) -> dict[str, Any]:
        return {m.id: m for m in older.read(messages, me=me, is_owner=lambda id_: id_ == owner, from_app=from_app)}

    left = shown(older_form.as_discord([raws[id_] for id_ in same], thread))
    right = shown([older_form.message(kept[id_]) for id_ in same])
    yield from (("what the app shows of it", int(id_)) for id_ in left.keys() | right.keys() if left.get(id_) != right.get(id_))


def _whole_thread(discord: Discord, thread: int, before: int) -> list[dict]:
    found: list[dict] = []
    while True:
        page = discord.messages(thread, before)
        found += page
        if len(page) < PAGE:
            return found
        before = int(page[-1]["id"])


def compare(data: Path, token: str | None, *, wanted: int = 20, seed: int | None = None) -> int:
    from bot.discord.older_form import hide
    from bot.store import older_store as store

    if not token:
        raise Refused("DISCORD_BOT_TOKEN is not set in the bot's .env.")
    state = read_state(data)
    ready_filter(state)
    what = known(state, data)
    seed = random.randrange(1_000_000) if seed is None else seed
    discord = Discord(token)
    found: dict[str, list[int]] = {}
    messages = done = gone = 0
    ended = None
    with contextlib.ExitStack() as stack:
        try:
            stack.enter_context(store.only_one(store.lock_path()))
        except store.InUse:
            raise Refused("The copier is running, or the purge is. Wait for that one.") from None
        try:
            with store.reading(store.path()) as conn:
                me = store.read_me(conn)
                rows = _pick(conn, store.read_threads(conn), wanted, random.Random(seed))
        except FileNotFoundError:
            raise Refused("There is no copy yet.") from None
        except (store.StoreError, sqlite3.Error) as exc:
            raise Refused(f"The copy can't be read ({type(exc).__name__}).") from None
        if not rows:
            raise Refused("No thread is copied completely yet.")
        _say(f"{len(rows)} threads with {sum(row.messages for row in rows)} messages, chosen with --seed {seed}.")
        stack.callback(discord.close)
        stack.enter_context(_ends_after_a_page(discord))
        said = _now()
        try:
            if _who(discord) != me:
                raise Refused("The copy was made with another bot.")
            for row in rows:
                try:
                    there = _whole_thread(discord, row.id, row.covered)
                except NotAllowed as exc:
                    if exc.status != 404:
                        raise Stopped(f"Discord does not give a thread any more ({exc}).") from None
                    gone += 1
                    continue
                except Trouble as exc:
                    raise Stopped(f"Discord does not answer ({exc}). Try later.") from None
                try:
                    with store.reading(store.path()) as conn:
                        here = [store.Stored(id_, json.loads(body), bool(purged)) for id_, body, purged in conn.execute(
                            "SELECT id, body, purged FROM messages WHERE thread_id = ? AND id < ?", (row.id, row.covered))]
                    differs = list(_differences(row.id, there, here, what, me))
                except Exception:
                    # Not what went wrong: it can hold the text.
                    differs = [("could not be compared, a whole thread", row.id)]
                if any(hide(text) != text for text in (row.title, row.project)):
                    differs.append((_KEY + ", in the title of a thread", row.id))
                for kind, id_ in differs:
                    found.setdefault(kind, []).append(id_)
                done += 1
                messages += len(there)
                if _now() - said >= SAY_EVERY_SECS:
                    said = _now()
                    _say(f"{done + gone} of {len(rows)} threads, {messages} messages")
        except Stopped as exc:
            ended = str(exc)
    return _say_compared(found, done, messages, gone, ended)


def _say_compared(found: Mapping[str, list[int]], done: int, messages: int, gone: int, ended: str | None) -> int:
    def line(kind: str) -> str:
        ids = sorted(set(found[kind]))
        more = f" and {len(ids) - IDS_SHOWN} more" if len(ids) > IDS_SHOWN else ""
        return f"  {kind}: {len(ids)} ({', '.join(map(str, ids[:IDS_SHOWN]))}{more})"

    if ended:
        _say(f"{ended} What follows is only about what was compared before that.")
    _say(f"{done} threads with {messages} messages compared.")
    if gone:
        _say(f"{gone} threads are no longer in Discord, so there was nothing to compare them with.")
    if later := [kind for kind in _LATER if kind in found]:
        _say("Changed after it was copied, nothing to do:")
        for kind in later:
            _say(line(kind))
    if wrong := sorted(found.keys() - set(_LATER)):
        _say("NOT in order:")
        for kind in wrong:
            _say(line(kind))
        if any(kind.startswith(_KEY) for kind in wrong):
            _say("A key may have been stored after the copy was made. The app hides it, but it stands in the file. "
                 "Take it out with the bot stopped: python scripts/event_log_purge.py --secret NAME")
    elif done and not ended:
        _say("In order: nothing else is different.")
        return DONE
    return HALFWAY


# --- The command --------------------------------------------------------------


def _whole(text: str) -> int:
    number = int(text)
    if number < 1:
        raise ValueError
    return number


def command(argv: list[str] | None, data: Path, token: str | None) -> int:
    """``main`` for a data folder and a token that are known."""
    parser = argparse.ArgumentParser(description="Copy the older conversations out of Discord.", allow_abbrev=False)
    does = parser.add_subparsers(dest="does", required=True)
    one = does.add_parser("run", help="copy what is not there yet, or go on after a stop")
    one.add_argument("--limit", type=_whole, metavar="N", help="stop after so many threads")
    one.add_argument("--again", action="store_true", help="look for newer messages in copied threads without events too")
    one.add_argument("--gone-too", action="store_true", help="ask once more for the threads Discord did not know")
    one = does.add_parser("state", help="how far it is, without asking Discord")
    one.add_argument("--failed", action="store_true", help="the ids of the threads that failed, and why")
    one = does.add_parser("compare", help="read some threads again from Discord and look what differs from the copy")
    one.add_argument("--threads", type=_whole, default=20, metavar="N", help="how many (20)")
    one.add_argument("--seed", type=int, metavar="N", help="choose the same ones as a run that printed this")
    args = parser.parse_args(argv)
    try:
        if args.does == "compare":
            return compare(data, token, wanted=args.threads, seed=args.seed)
        if args.does == "state":
            return say_state(data, failed=args.failed)
        return run(data, token, limit=args.limit, again=args.again, gone_too=args.gone_too)
    except Refused as exc:
        print(exc, file=sys.stderr, flush=True)
        return REFUSED
    except Stopped as exc:
        print(exc, file=sys.stderr, flush=True)
        return HALFWAY


def main(argv: list[str] | None = None) -> int:
    root = install_root(_SCRIPT_ROOT)
    data = install_data_dir(root)
    os.chdir(root)
    from bot import config
    config.DATA_DIR = data    # the installed bot's, also from a build worktree
    return command(argv, data, read_dotenv(root).get("DISCORD_BOT_TOKEN"))


if __name__ == "__main__":
    sys.exit(main())
