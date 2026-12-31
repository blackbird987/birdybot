#!/usr/bin/env python3
"""Harness for the copy of the older conversations: ``data/older.db``.

The file itself (``bot/store/older_store.py``), what is kept of a message
(``bot/discord/older_form.py``), the copier (``scripts/older_copy.py``), the app that
reads the copy, taking a message out of it (``scripts/event_log_purge.py``), and
the comparison with Discord.
Discord is an invented one on this machine (``scripts/_older_world.py``), and
nothing here opens a file of the owner's.

Every name, word, key and id is invented. Run: ``python scripts/test_older_copy.py``
Design note: ``docs/design/older-copy.md``.
"""

from __future__ import annotations

import _bootstrap  # noqa: F401

import asyncio
import contextlib
import http.client
import io
import json
import logging
import os
import re
import shutil
import signal
import sqlite3
import stat
import subprocess
import sys
import tempfile
import time
import traceback
from collections import Counter
from collections.abc import Iterator
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import _older_world as world
import discord
import event_log_purge
import older_copy
from _older_world import FRIEND, ME, OWNER, attachment, button, raw, thread_of

from bot import config, keyfiles, vault

TMP = Path(tempfile.mkdtemp(prefix="older-copy-"))
config.DATA_DIR = TMP / "data"
config.DATA_DIR.mkdir()
config.VAULT_DIR = TMP / "vault"
keyfiles.CONFIG_DIR = TMP / "config"
keyfiles.RECHECK_SECONDS = 0.0

from bot.app_server.events import EventReader, LogUnavailable  # noqa: E402
from bot.app_server.model import created_at  # noqa: E402
from bot.app_server.older import NotThere, Older, Unreachable, id_at  # noqa: E402
from bot.discord import older, older_form  # noqa: E402
from bot.discord.app_inbox import AppInbox  # noqa: E402
from bot.discord.older_form import as_discord  # noqa: E402
from bot.platform.formatting import format_inline_meta_line  # noqa: E402
from bot.store import event_log  # noqa: E402
from bot.store import older_store as store  # noqa: E402
from test_older_messages import history, run_of  # noqa: E402

API_KEY = "sk-proj-" + "a1B2c3D4e5F6g7H8" * 3
HASH, PRIVATE = "0x" + "ab12" * 16, "0x" + "cd34" * 16
KINDS = world.kinds(format_inline_meta_line(run_of(), ""))
FAILS: list[str] = []


def check(cond: object, label: str, detail: object = "") -> None:
    print(f"  {'PASS' if cond else 'FAIL'}  {label}{'' if cond else f'  -> {detail}'}")
    if not cond:
        FAILS.append(label)


def discord_time(id_: int) -> float:
    """When it was made, by Discord's clock."""
    return created_at(str(id_))


def raises(kind: type[BaseException], do, *args, **kw) -> bool:  # noqa: ANN001
    try:
        do(*args, **kw)
    except kind:
        return True
    return False


@contextlib.contextmanager
def data_folder() -> Iterator[Path]:
    """A data folder with nothing in it, for one test."""
    was, config.DATA_DIR = config.DATA_DIR, Path(tempfile.mkdtemp(prefix="data-", dir=TMP))
    store._told.clear()
    try:
        yield config.DATA_DIR
    finally:
        config.DATA_DIR = was


@contextlib.contextmanager
def patched(target: object, **values: object) -> Iterator[None]:
    saved = {k: getattr(target, k) for k in values}
    try:
        for k, v in values.items():
            setattr(target, k, v)
        yield
    finally:
        for k, v in saved.items():
            setattr(target, k, v)


class Lines(logging.Handler):
    def __init__(self) -> None:
        super().__init__()
        self.lines: list[str] = []

    def emit(self, record: logging.LogRecord) -> None:
        self.lines.append(record.getMessage())


@contextlib.contextmanager
def logged(name: str) -> Iterator[list[str]]:
    handler = Lines()
    logging.getLogger(name).addHandler(handler)
    try:
        yield handler.lines
    finally:
        logging.getLogger(name).removeHandler(handler)


def bytes_of(folder: Path) -> bytes:
    """Everything in the file and next to it."""
    return b"".join(f.read_bytes() for f in sorted(folder.glob("older.db*")))


def kept(messages: list[dict]) -> list[store.Stored]:
    return [store.Stored(int(m["id"]), json.loads(older_form.stored(m))) for m in messages]


def read(messages: list) -> list:  # noqa: ANN001
    return older.read(messages, me=ME, is_owner=lambda id_: id_ == OWNER, from_app={})


# --- What is kept ---


def test_form() -> None:
    print("\nWhat is kept of a message")
    for name, messages in KINDS.items():
        thread = thread_of(name)
        here = read([older_form.message(m) for m in kept(messages)])
        there = read(as_discord(messages, thread))
        check(here == there, f"{name}: the same is read from it as from Discord",
              next(((a, b) for a, b in zip(here, there) if a != b), (len(here), len(there))))
    mixed = [older_form.message(m) for m in kept(KINDS["mixed"])]
    for mine, theirs in zip(mixed, as_discord(KINDS["mixed"], thread_of("mixed")), strict=True):
        if (mine.type, mine.created_at) != (theirs.type, theirs.created_at):
            check(False, "its kind and time are discord.py's", (mine, theirs))
    forms = [m.body for m in kept(KINDS["mixed"])]
    whole = json.dumps(forms, ensure_ascii=False)
    for what in ("Sam", "tides and moon", "The harbour is closed.", "notice.pdf", "Wave", "page 1", "chart.png", "quay.png",
                 "https://almanac.example/tides", '"secs": 3.5', '"webhook": true', '"edited": "2026-05-01', '"color": 0'):
        check(what in whole, f"kept: {what}", whole[:300])
    check("cdn.discordapp" not in whole and "hm=2" not in whole, "and no address of a file")
    check(forms[5]["reply"]["message"] == KINDS["mixed"][0]["id"], "what it is an answer to", forms[5])
    row = kept([raw(5, ME, "x", components=button("branch:q-1", "Branch"))])[0].body
    check(row["buttons"] == [[{"id": "branch:q-1", "label": "Branch"}]], "a button, in its row", row)
    named = json.loads(older_form.stored(raw(5, OWNER, "see <#77> and <#78>"), sent="send-1", places={"77": "tides", "79": "moon"}))
    check(named["channels"] == {"77": "tides"} and named["sent"] == "send-1", "a thread that is named, and which send it was", named)
    odd = older_form.stored(raw(5, OWNER, "half a pair \ud83c here"))
    check("half a pair ? here" in odd and odd.encode(), "half a character is no trouble", odd)
    check(older_form.message(store.Stored(5, {}, True)).id == 5, "of a purged one its id")


def test_filter() -> None:
    print("\nWhat is hidden before it is kept")
    message = raw(5, ME, f"The key is {API_KEY}", attachments=[attachment(f"{API_KEY}.txt")], components=button("x", f"Use {API_KEY}"),
                  embeds=[{"type": "rich", "title": API_KEY, "description": API_KEY, "footer": {"text": API_KEY},
                           "author": {"name": API_KEY}, "url": f"https://x.example/{API_KEY}",
                           "fields": [{"name": API_KEY, "value": API_KEY, "inline": True}, {"name": API_KEY, "value": API_KEY}]}],
                  message_snapshots=[{"message": raw(6, OWNER, API_KEY)}],
                  mentions=[{"id": "7", "username": API_KEY}])
    text = older_form.stored(message)
    check(API_KEY not in text and text.count("[hidden") >= 13, "in every place of a message", text)
    form = json.loads(text)
    check(older_form.filtered(form) == form, "a second time changes nothing")
    first, second, third = (m.body["cards"][0] for m in kept(KINDS["labels"]))
    check(first["fields"][0]["value"] == HASH and PRIVATE not in json.dumps(first), "a field goes by its name: a hash stays, a key does not", first)
    check(second["text"] == HASH, "a text goes by its title", second)
    check(third["fields"][0]["value"] == HASH and PRIVATE not in json.dumps(third), "a field on its own line as well", third)
    for m in kept(KINDS["labels"]):
        check(older_form.filtered(m.body) == m.body, "and a second time as well")
    card = {"type": "rich", "title": "The private", "description": f"key {HASH}"}
    check(HASH not in older_form.stored(raw(5, ME, embeds=[card])), "a value that its title gives away")

    talk = world.Talk(world.FIRST_THREAD).answer(3)
    talk.messages[2]["content"] = f"Part 1. {API_KEY} " + "tide " * 375
    here = read([older_form.message(m) for m in kept(talk.messages)])
    check([m.who for m in here] == ["session"] * 3 and here == read(as_discord(talk.messages, world.FIRST_THREAD)),
          "a key in the middle of a long answer, and it is still one answer", [m.who for m in here])

    was, older_form.redact_secrets = older_form.redact_secrets, lambda text: 1 / 0
    try:
        check(raises(ZeroDivisionError, older_form.stored, raw(5, OWNER, "x")), "no filter, no form")
    finally:
        older_form.redact_secrets = was


# --- The file ---


def put(writer: store.Writer, thread: int, messages: list[dict], *, done: bool = True, floor: int = 0, top: int | None = None) -> int:
    ids = [int(m["id"]) for m in messages]
    return writer.keep(thread, [(int(m["id"]), older_form.stored(m)) for m in messages], floor=floor, done=done,
                       top=max(ids, default=thread) + 1 if top is None else top, at=min(ids, default=thread), title="tides", project="almanac")


def test_store() -> None:
    print("\nThe file")
    with data_folder() as folder:
        file, messages = store.path(), KINDS["250"]
        thread, mode = thread_of("250"), lambda f: stat.S_IMODE(f.stat().st_mode)
        writer = store.Writer(file)
        check({mode(f) for f in folder.glob("older.db*")} == {0o600} and len(list(folder.glob("older.db*"))) == 3,
              "private, with what lies next to it", [(f.name, oct(mode(f))) for f in folder.iterdir()])
        check(store.batch(thread, store_max(), 100) is None, "nothing in it covers nothing")
        writer.set_me(ME)
        top = int(messages[-1]["id"]) + 1
        put(writer, thread, messages[150:], done=False, top=top)
        check(store.batch(thread, store_max(), 100) is None, "a thread that is half copied is not covered")
        half = store.batch(thread, store_max(), 200, whatever=True)
        check(half and len(half.messages) == 100, "but there, for one that Discord has no more", half and len(half.messages))
        check(put(writer, thread, messages[:151], top=top) == 150, "a message that is there twice is there once")
        found = store.batch(thread, store_max(), 100)
        check(found and found.me == ME and [m.id for m in found.messages] == [int(m["id"]) for m in messages[:149:-1]],
              "a page of it, the newest first")
        check([m.id for m in store.batch(thread, int(messages[3]["id"]), 100).messages] == [int(m["id"]) for m in messages[2::-1]],
              "and the ones before a message")
        check(writer.thread(thread).messages == 250 and writer.thread(thread).covered == top, "how many, and up to where", writer.thread(thread))
        check(store.batch(thread, store_max(), 1, limit=top) and store.batch(thread, store_max(), 1, limit=top + 1) is None,
              "covered only when it goes up to where the log begins")

        # It went on afterwards. A copy made while the log was running misses nothing below that.
        copied = writer.thread(thread).changed_at
        went_on = lambda since, **kw: store.batch(thread, store_max(), 1, limit=top + 900, since=since, **kw)
        check(went_on(copied - 7200).messages[0].id == top - 1, "one that went on is covered when the log ran by then")
        check(went_on(copied - 60) is None and went_on(copied + 60) is None and went_on(None) is None, "but not when that isn't sure")
        check(len(went_on(None, whatever=True).messages) == 1, "whatever there is, when that is asked for")

        # A later stretch above it that does not get done.
        put(writer, thread, [raw(top + 500, OWNER, "Newer")], done=False, floor=top - 5, top=top + 900)
        check(writer.thread(thread).covered == top and store.batch(thread, store_max(), 1).messages[0].id == top - 1,
              "a later stretch that is not done changes nothing below, and shows no hole")
        check(went_on(copied - 7200) is None, "and then it is not sure what lies above")
        for state in (store.FAILED, store.GONE):
            writer.refused(thread, state, "http 404", title="tides", project="almanac")
            check(store.batch(thread, store_max(), 1, limit=top) is not None, f"nor does it when it is {state} now")
        check(store.batch(thread, store_max(), 1, limit=top + 900) is not None, "of one that is gone, all there is")
        writer.refused(5, store.GONE, "http 404", title="", project="")
        check(store.batch(5, store_max(), 1, whatever=True) is None, "one that is gone and was not copied is not covered")
        put(writer, 6, [])
        check(store.batch(6, store_max(), 1) == store.Batch(ME, []), "an empty one is, with nothing in it")
        writer._conn.execute("UPDATE messages SET purged = 1, body = '{}' WHERE id = ?", (int(messages[5]["id"]),))
        put(writer, thread, messages[:20], top=top)
        check(store.purged(thread) == {int(messages[5]["id"])}, "a purged one stays purged when it is copied again")
        check(raises(sqlite3.Error, writer.keep, thread, [(1, "{}"), (2, object())], top=1, floor=0, at=1, done=True, title="", project="")
              and writer.thread(thread).covered == top and store.batch(thread, 5, 5).messages == [], "a page goes in whole or not at all")
        writer.close()

        with store.only_one(store.lock_path()):
            check(raises(store.InUse, store.only_one(store.lock_path()).__enter__), "one at a time")
        with store.only_one(store.lock_path()):
            pass


def store_max() -> int:
    return 2**63 - 1


def test_bad_files() -> None:
    print("\nA file that is no good")
    good = TMP / "good.db"
    writer = store.Writer(good)
    writer.set_me(ME)
    for n in range(40):
        put(writer, 700 + n, KINDS["100"])
    writer.close()

    def damaged(file: Path) -> None:
        data = bytearray(good.read_bytes())
        data[4096 * 2:4096 * 9] = b"\x5a" * 4096 * 7
        file.write_bytes(data)

    def newer(file: Path) -> None:
        shutil.copy(good, file)
        with contextlib.closing(sqlite3.connect(file)) as db:
            db.execute("PRAGMA user_version = 9")

    def other(file: Path) -> None:
        with contextlib.closing(sqlite3.connect(file)) as db:
            db.execute("CREATE TABLE almanac (tide)")

    cases = {
        "missing": lambda file: None, "empty": lambda file: file.write_bytes(b""),
        "half": lambda file: file.write_bytes(good.read_bytes()[:6000]), "damaged": damaged, "newer": newer,
        "no database": lambda file: file.write_text("The tides of May. " * 500), "another one": other,
    }
    for name, make in cases.items():
        with data_folder() as folder, logged(store.__name__) as lines:
            file = store.path()
            make(file)
            was = {f.name: f.read_bytes() for f in folder.iterdir()}
            got = [store.batch(700, store_max(), 5, whatever=w) for w in (False, True)] + [store.purged(700)]
            check(got == [None, None, frozenset()], f"{name}: no copy", got)
            check(len(lines) == (0 if name == "missing" else 1) and not any(str(folder) in line or "700" in line for line in lines),
                  f"{name}: said {'nothing' if name == 'missing' else 'once'}, without a path or an id", lines)
            now = {f.name: f.read_bytes() for f in folder.iterdir() if not f.name.endswith(("-wal", "-shm"))}
            check(now == was, f"{name}: the file is as it was", list(now))
            if name not in ("missing", "empty"):
                check(raises(store.StoreError, store.Writer, file) and file.read_bytes() == was[file.name],
                      f"{name}: nor does the one that writes touch it")
    with data_folder(), logged(store.__name__) as lines:
        shutil.copy(good, store.path())
        store.READ_TIMEOUT_SECS, was_secs = 0.05, store.READ_TIMEOUT_SECS
        with contextlib.closing(sqlite3.connect(store.path(), isolation_level=None)) as other_one:
            other_one.execute("PRAGMA locking_mode = EXCLUSIVE")
            other_one.execute("BEGIN EXCLUSIVE")
            check(store.batch(700, store_max(), 5) is None and len(lines) == 1, "locked: no copy", lines)
        check(store.batch(700, store_max(), 5) is not None, "and a copy again after")
        store.READ_TIMEOUT_SECS = was_secs


# --- The copier ---


THREADS = {thread_of(name): messages for name, messages in KINDS.items()}
LOG_BEGAN = discord_time(world.FIRST_THREAD) + 40 * 86400


class Clock:
    """Time that only passes when somebody waits for it."""

    def __init__(self) -> None:
        self.now, self.waits = 1000.0, []

    def __call__(self) -> float:
        return self.now

    def sleep(self, secs: float) -> None:
        self.waits.append(secs)
        self.now += secs


class Scene:
    """A data folder like the bot's, an invented Discord, and the script between them."""

    def __init__(self, folder: Path, threads: dict[int, list[dict]], events: list[tuple[int, float, list[int]]] = ()) -> None:
        self.folder, self.discord, self.clock = folder, world.Discord(threads), Clock()
        (folder / "almanac").mkdir()
        self.state = {
            "repos": {"almanac": str(folder / "almanac")},
            "platform_state": {"discord": {"forum_projects": world.forum_projects(
                {id_: f"The tides {n}" for n, id_ in enumerate(threads)})}},
            "app_sends": {},
        }
        self.log([(1, LOG_BEGAN, []), *events])

    def log(self, events: list[tuple[int, float, list[int]]]) -> None:
        world.write_log(self.folder / "events.db", events)

    def __call__(self, *argv: str, token: str = world.TOKEN) -> tuple[int, str]:
        """One run of the command: its exit code and all it said."""
        (self.folder / "state.json").write_text(json.dumps(self.state), encoding="utf-8")
        said = io.StringIO()
        self.discord.asked.clear()
        self.clock.waits.clear()
        with contextlib.redirect_stdout(said), contextlib.redirect_stderr(said):
            code = older_copy.command(list(argv), self.folder, token)
        text = said.getvalue()
        SAID.append(text)
        return code, text

    def rows(self) -> dict[int, store.Thread]:
        with store.reading(store.path()) as conn:
            return store.read_threads(conn)

    def ids(self, thread: int) -> list[int]:
        with store.reading(store.path()) as conn:
            return [row[0] for row in conn.execute("SELECT id FROM messages WHERE thread_id = ? ORDER BY id", (thread,))]

    def right(self, threads: dict[int, list[dict]] | None = None) -> bool:
        """Every thread whole, with nothing double and nothing missing."""
        rows = self.rows()
        return all(self.ids(id_) == [int(m["id"]) for m in messages] and rows[id_].messages == len(messages)
                   and rows[id_].state == store.COMPLETE for id_, messages in (threads or self.discord.threads).items())


SAID: list[str] = []


@contextlib.contextmanager
def scene(threads: dict[int, list[dict]] = THREADS, events: list[tuple[int, float, list[int]]] = ()) -> Iterator[Scene]:
    with data_folder() as folder:
        s = Scene(folder, dict(threads), list(events))
        was = older_copy._connect, older_copy._now, older_copy._sleep
        older_copy._connect = lambda: http.client.HTTPConnection("127.0.0.1", s.discord.port, timeout=10)
        older_copy._now, older_copy._sleep = s.clock, s.clock.sleep
        try:
            yield s
        finally:
            older_copy._connect, older_copy._now, older_copy._sleep = was
            s.discord.stop()
            keyfiles.set_repo_roots({})


def small(count: int, first: int = 50) -> dict[int, list[dict]]:
    """So many threads with two messages each."""
    ids = [world.FIRST_THREAD + (n << 30) for n in range(first, first + count)]
    return {id_: world.Talk(id_).fill(2).messages for id_ in ids}


def test_run() -> None:
    print("\nA run")
    with scene() as s:
        code, said = s("state")
        check(code == 0 and "no copy yet" in said and f"{len(KINDS)} not done" in said and not s.discord.asked, "nothing yet, and Discord not asked", said)
        code, said = s("run")
        check(code == 0 and s.right(), "every thread, whole", said)
        # 1 for who it is; exactly 100 needs a second page to know that it was all.
        want = 1 + sum(len(m) // 100 + 1 for m in KINDS.values())
        check(len(s.discord.asked) == want and {m for m, _ in s.discord.asked} == {"GET"}, "with no request too many", (len(s.discord.asked), want))
        check(f"{len(KINDS)} complete, 0 gone, 0 failed, 0 not done" in said and "The filter knows the keys of 1 projects" in said, "and the count", said)
        gaps = s.clock.waits
        check(sum(gaps) >= 0.5 * (want - 1) - 0.01, "half a second between two requests", sum(gaps))
        for name in KINDS:
            thread = thread_of(name)
            got = store.batch(thread, store_max(), 1000)
            check(read([older_form.message(m) for m in got.messages[::-1]]) == read(as_discord(KINDS[name], thread)), f"{name}: reads the same")
        code, said = s("run")
        check(code == 0 and len(s.discord.asked) == 1, "a second run has nothing to ask", s.discord.asked)
        code, said = s("state")
        check(code == 0 and "10 complete" in said and not s.discord.asked, "the state, without Discord", said)
        rows = s.rows()
        check(all(r.title.startswith("The tides") and r.project == "almanac" for r in rows.values()), "with their titles")
        code, said = s("run", "--again")
        check(code == 0 and len(s.discord.asked) == 1 + len(KINDS) and s.right(), "looking again costs a request for each", len(s.discord.asked))
        late = world.Talk(thread_of("250"))
        late.messages = list(KINDS["250"])
        late.fill(370)
        s.discord.threads[late.thread] = late.messages
        code, said = s("run", "--again")
        check(s.right() and len([p for p in s.discord.pages() if str(late.thread) in p]) == 2, "what came after is taken in, and nothing read twice", s.discord.pages())

    with scene() as s:
        code, said = s("run", "--limit", "3")
        check(code == 0 and len(s.rows()) == 3 and "7 not done" in said, "only so many", said)
        newest = sorted(THREADS)[-3:]
        check(sorted(s.rows()) == newest, "the newest first")
        s("run", "--limit", "2")
        check(len(s.rows()) == 5, "and the next ones")


def test_borders() -> None:
    print("\nWhere the log begins")
    thread, other = thread_of("250"), thread_of("101")
    messages = KINDS["250"]
    at = [discord_time(int(m["id"])) for m in messages]
    # The log's clock is two minutes ahead of Discord's.
    events = [(thread, at[200] + 120, [int(messages[200]["id"])])]
    with scene({thread: messages, other: KINDS["101"]}, events) as s:
        code, _ = s("run")
        top = older_copy.next_stretch(None, id_at(at[200] + 120)).top
        check(code == 0 and s.rows()[thread].covered == top and s.ids(thread) == [int(m["id"]) for m in messages if int(m["id"]) < top]
              and int(messages[199]["id"]) in s.ids(thread), "up to the first event, and nothing before it skipped")
        check(s.rows()[other].covered == int(KINDS["101"][-1]["id"]) + 1, "without events up to the newest one, by Discord's clock")
        code, _ = s("run")
        check(code == 0 and len(s.discord.asked) == 1, "nothing to do again")

        # It goes on in the app, weeks after it was copied.
        talk = world.Talk(other)
        talk.messages = list(KINDS["101"])
        for n in range(150):
            talk.add(FRIEND, f"In between {n}", after=20 * 86400 + n * 10)
        first = talk.add(OWNER, "On we go", after=30 * 86400)
        s.discord.threads[other] = talk.messages
        s.log([(other, discord_time(int(first["id"])), [int(first["id"])])])
        check(store.batch(other, store_max(), 5, limit=id_at(discord_time(int(first["id"])))) is None, "one that went on is not covered any more")
        code, said = s("state")
        check("1 not done" in said, "and the state says so", said)
        code, _ = s("run")
        check(code == 0 and s.ids(other)[-1] >= int(talk.messages[-2]["id"]) and s.ids(other)[:251] == [int(m["id"]) for m in talk.messages[:251]]
              and len(s.discord.pages()) == 2, "the next run takes only what lies between", s.discord.pages())
        check(s.rows()[other].state == store.COMPLETE and s("run")[0] == 0 and not s.discord.pages(), "and then it is covered again")

    new = world.FIRST_THREAD + (41 * 86400 * 1000 << 22)
    with scene({**small(2), new: world.Talk(new).fill(3).messages}) as s:
        s("run")
        check(new not in s.rows() and len(s.rows()) == 2, "one that began after the log is none of its business")
        s.state["app_sends"] = {"send-1": {"thread_id": "1", "message_ids": [KINDS["one"][0]["id"]]}}
        s.discord.threads[thread_of("one")] = KINDS["one"]
        s.state["platform_state"]["discord"]["forum_projects"]["almanac"]["threads"][str(thread_of("one"))] = {"topic": "One"}
        s("run")
        check(store.batch(thread_of("one"), store_max(), 1).messages[0].body["sent"] == "send-1", "which one the app sent is kept with it")


def test_stops() -> None:
    print("\nStopped halfway")
    threads = {thread_of(n): KINDS[n] for n in ("250", "101", "one")}
    total = 1 + sum(len(m) // 100 + 1 for m in threads.values())
    for after in range(1, total + 1):
        with scene(threads) as s:
            was = older_copy.Discord._once

            def once(self, path: str, was=was, after=after):  # noqa: ANN001, ANN202
                found = was(self, path)
                if self.requests == after:
                    self.stop()
                return found

            older_copy.Discord._once = once
            try:
                code, said = s("run")
            finally:
                older_copy.Discord._once = was
            first = s.discord.pages()
            check(code == (1 if after < total else 0), f"after request {after}: says so", (code, said))
            code, said = s("run")
            both = first + s.discord.pages()
            check(code == 0 and s.right() and len(both) == len(set(both)), f"after request {after}: goes on, and no page twice", both)

    with scene(threads) as s:
        was, times = older_form.stored, []

        def breaks(self, *args, was=store.Writer.keep, **kw):  # noqa: ANN001, ANN002, ANN003, ANN202
            times.append(1)
            if len(times) == 2:
                self._conn.execute("CREATE TEMP TRIGGER full AFTER INSERT ON main.messages BEGIN SELECT RAISE(ABORT, 'full'); END")
            return was(self, *args, **kw)

        real, store.Writer.keep = store.Writer.keep, breaks
        try:
            code, said = s("run")
        finally:
            store.Writer.keep = real
        check(code == 1 and "could not be written" in said, "an error in the middle of a write", (code, said))
        check(s("run")[0] == 0 and s.right(), "and the next run makes it whole")

    print("\n  The event log can't be read any more")
    with scene(threads) as s:
        real, calls, good = EventReader.begin, [], 0

        def begin(self, thread: str):  # noqa: ANN001, ANN202
            calls.append(thread)
            if len(calls) > good:
                raise LogUnavailable("gone")
            return real(self, thread)

        def ends_well(*argv: str) -> tuple[bool, object]:
            calls.clear()
            with patched(EventReader, begin=begin):
                code, said = s(*argv)
            return code == 1 and said.count("can't be read any more") == 1, (code, said)

        ok, detail = ends_well("run")
        check(ok, "before the first thread: a sentence and exit 1", detail)
        check(s("run")[0] == 0 and s.right(), "and later it goes on")
        good = len(threads)    # once for each to see what is left, and then for the count
        ok, detail = ends_well("run")
        check(ok and len(calls) == good + 1, "while it counts at the end: the same", (detail, len(calls)))
        good = 0
        ok, detail = ends_well("state")
        check(ok, "and the state", detail)

    def broken(*_args: object) -> None:
        raise sqlite3.OperationalError("disk I/O error")

    with scene(threads) as s, patched(older_copy, count=broken):
        code, said = s("run")
        check(code == 1 and "could not be read" in said, "a count that fails is told", (code, said))
        s.discord.fault = lambda p, n: (429, {"retry_after": 3600})
        code, said = s("run")
        check(code == 1 and "Try later" in said and "could not be read" not in said, "but what went wrong first is the reason", (code, said))


CHILD = """
import http.client, os, sys
from pathlib import Path
sys.path[:0] = [{scripts!r}, {root!r}]
import older_copy
from bot import config, keyfiles
folder = Path({folder!r})
config.DATA_DIR, config.VAULT_DIR, keyfiles.CONFIG_DIR = folder, folder / "vault", folder / "config"
older_copy.GAP_SECS = {gap}
older_copy._connect = lambda: http.client.HTTPConnection("127.0.0.1", {port}, timeout=10)
sys.exit(older_copy.command({argv!r}, folder, {token!r}))
"""


def child(s: Scene, *argv: str, gap: float = 0.0) -> subprocess.Popen:
    """The script as a process of its own, that nothing here has told anything."""
    (s.folder / "state.json").write_text(json.dumps(s.state), encoding="utf-8")
    here = Path(__file__).resolve().parent
    code = CHILD.format(scripts=str(here), root=str(here.parent), folder=str(s.folder), port=s.discord.port, gap=gap, argv=list(argv), token=world.TOKEN)
    env = {k: v for k, v in os.environ.items() if k not in ("DATA_DIR",)} | {"BOT_SCRATCH_DATA_DIR": str(s.folder)}
    return subprocess.Popen([sys.executable, "-c", code], cwd=s.folder, env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)


def test_process() -> None:
    print("\nA process of its own")
    threads = {thread_of(n): KINDS[n] for n in ("250", "101", "100", "one")}
    for name, how, want in (("SIGTERM", signal.SIGTERM, 1), ("SIGINT", signal.SIGINT, 1), ("SIGKILL", signal.SIGKILL, -9)):
        if os.name == "nt":
            break
        with scene(threads) as s:
            s.discord.delay = 0.05
            running = child(s, "run")
            until = time.monotonic() + 60
            while len(s.discord.pages()) < 3 and time.monotonic() < until and running.poll() is None:
                time.sleep(0.01)
            running.send_signal(how)
            said = running.communicate(timeout=60)[0]
            check(running.returncode == want, f"{name}: ends with {want}", (running.returncode, said))
            first, s.discord.delay = s.discord.pages(), 0.0
            code, _ = s("run")
            again = [p for p in s.discord.pages() if p in first]
            check(code == 0 and s.right() and len(again) <= (1 if name == "SIGKILL" else 0), f"{name}: and the next run makes it whole", again)

    # A key that has no form of its own, and stands only in a project's .env.
    odd = "tidal" + "quay7" * 5
    talk = world.Talk(world.FIRST_THREAD).fill(3)
    talk.add(FRIEND, f"It is {odd} I think")
    with scene({talk.thread: talk.messages}) as s:
        (s.folder / "almanac" / ".env").write_text(f"ALMANAC_API_KEY={odd}\n", encoding="utf-8")
        s.state["platform_state"]["discord"]["forum_projects"]["almanac"]["threads"][str(talk.thread)]["topic"] = f"About {odd}"
        running = child(s, "run")
        said = running.communicate(timeout=60)[0]
        check(running.returncode == 0 and len(s.ids(talk.thread)) == 4, "it copies", said)
        check(odd.encode() not in bytes_of(s.folder) and odd not in said and b"[hidden" in bytes_of(s.folder),
              "a key that stands only in a project's .env is not in the file")


def test_answers() -> None:
    print("\nWhat Discord can answer")
    code10003, code50001 = {"message": "Unknown Channel", "code": 10003}, {"message": "Missing Access", "code": 50001}
    threads = small(4)
    a, b, c, d = sorted(threads, reverse=True)
    with scene(threads) as s:
        s.discord.gone, s.discord.closed = {b}, {d}
        code, said = s("run")
        rows = s.rows()
        check(code == 3 and (rows[b].state, rows[b].error, rows[d].state, rows[d].error) == (store.GONE, "http 404", store.FAILED, "http 403"),
              "one that is gone and one that is closed", (code, said, rows))
        check("2 complete, 1 gone, 1 failed, 0 not done" in said, "in the count", said)
        code, said = s("state", "--failed")
        check(f"{d}  http 403" in said and str(b) not in said, "which ones failed, when asked", said)
        code, _ = s("run")
        check(not any(str(b) in p for p in s.discord.pages()) and any(str(d) in p for p in s.discord.pages()), "the closed one is tried again, the gone one is not")
        s.discord.gone, s.discord.closed = set(), set()
        code, _ = s("run", "--gone-too")
        check(code == 0 and s.right(), "until it is asked for")
        s.discord.gone = {a}
        s("run", "--again")
        check(s.rows()[a].state == store.GONE and len(store.batch(a, store_max(), 5).messages) == 2, "a complete one that goes later is still read")
    with scene(threads) as s:
        s.discord.gone = {d}    # the last one: only a look at another can tell
        code, _ = s("run")
        check(code == 0 and s.rows()[d].state == store.GONE and s.discord.pages()[-1].endswith("limit=1"), "the last one of all is settled too", s.discord.pages())
    with scene(threads) as s:
        s.discord.gone = set(threads)
        code, said = s("run")
        check(code == 1 and not s.rows() and "something else is wrong" in said, "when no thread ever answers, nothing is said about any", (code, said))

    for name, token, fault, want in (
            ("401", "wrong", None, 2), ("401 later on", world.TOKEN, lambda p, n: (401, {"message": "401"}) if n > 3 else None, 2)):
        with scene(threads) as s:
            s.discord.fault = fault or s.discord.fault
            code, said = s("run", token=token)
            check(code == want and "does not accept" in said and "wrong" not in said, f"{name}: refused", (code, said))
    with scene(threads) as s:
        check(s("run", token="")[0] == 2 and not s.discord.asked, "no token: refused")

    limited = {"message": "You are being rate limited.", "retry_after": 7.5, "global": False}
    for name, body, headers in (("429", limited, {}), ("429 over everything", limited | {"global": True}, {}), ("429 without JSON", b"<html>", {"Retry-After": "7.5"})):
        with scene(threads) as s:
            s.discord.fault = lambda p, n, body=body, headers=headers: (429, body, headers) if n in (3, 4) else None
            before = s.clock.now
            code, said = s("run")
            check(code == 0 and s.right() and 195 <= s.clock.now - before <= 200, f"{name}: what it says and a minute, then two", (code, s.clock.now - before))
    with scene(threads) as s:
        s.discord.fault = lambda p, n: (429, limited) if n >= 4 else None
        code, said = s("run")
        check(code == 1 and len(s.discord.asked) == 8 and "Try later" in said and len(s.rows()) == 2, "for ever: it stops after five", (code, len(s.discord.asked), said))
        s.discord.fault = lambda p, n: (429, limited | {"retry_after": 3600}) if n >= 2 else None
        code, said = s("run")
        check(code == 1 and len(s.discord.asked) == 2, "a wait of an hour: at once", (code, said))

    for name, fault in (("500", (500, {"message": "x"})), ("a cut line", "cut"), ("no JSON", (200, b"<html>")), ("a page of a server in between", (403, b"<html>")),
                        ("a list of nothing it knows", (200, [{"tide": 1}])), ("a page that was not asked for", None)):
        with scene(threads) as s:
            waits = s.clock
            if fault is None:
                s.discord.threads[a] = world.Talk(a).fill(150).messages
                s.discord.fault = lambda p, n: (200, s.discord.threads[a][-100:]) if "before" in p else None
                code, _ = s("run")
                check(code == 3 and s.rows()[a].state == store.FAILED and len(s.ids(a)) == 100, f"{name}: failed, with what there is", code)
                continue
            begin = waits.now
            s.discord.fault = lambda p, n, fault=fault: fault if n == 3 else None
            code, said = s("run")
            if name != "a list of nothing it knows":
                check(code == 0 and s.right() and waits.now - begin >= 5, f"{name}: once is nothing", (code, said))
            s.discord.fault = lambda p, n, fault=fault: fault if f"/{b}/" in p else None
            for f in s.folder.glob("older.*"):
                f.unlink()
            code, said = s("run")
            check(code == 3 and s.rows()[b].state == store.FAILED and "3 complete" in said, f"{name}: one thread that always does it", (code, said))
            s.discord.fault = lambda p, n, fault=fault: fault if n > 2 else None
            for f in s.folder.glob("older.*"):
                f.unlink()
            code, said = s("run")
            check(code == 1 and [r.state for r in s.rows().values()] == ["complete"], f"{name}: for ever, and it stops with the rest as it was", (code, said))
            s.discord.fault = lambda p, n: None
            check(s("run")[0] == 0 and s.right(), f"{name}: and later it goes on")

    many = small(30)
    with scene(many) as s:
        s.discord.gone = set(sorted(many)[1:28])
        code, said = s("run")
        check(code == 0 and Counter(r.state for r in s.rows().values()) == {"gone": 27, "complete": 3}, "27 in a row that are really gone", said)
    for name, status, body in (("404", 404, code10003), ("403", 403, code50001)):
        with scene(many) as s:
            s.discord.fault = lambda p, n, status=status, body=body: (status, body) if n > 2 else None
            code, said = s("run")
            check(code == 1 and len(s.rows()) == 1 and len(s.discord.asked) == 2 + 25 + 1 and f"25 times http {name}" in said,
                  f"25 times {name} for another reason: it stops, and they are as they were", (code, len(s.discord.asked), said))
    with scene(threads) as s:
        s("run")
        s.discord.me += 5
        code, said = s("run")
        check(code == 2 and "another bot" in said, "another bot than the one of the copy", said)


def test_refused() -> None:
    print("\nBefore it asks anything")
    threads = small(2)
    for name, change in {
        "no projects in the state": lambda s: s.state.pop("repos"), "projects of a strange kind": lambda s: s.state.update(repos=["x"]),
        "no threads in the state": lambda s: s.state.pop("platform_state"), "no log": lambda s: (s.folder / "events.db").unlink(),
    }.items():
        with scene(threads) as s:
            change(s)
            code, said = s("run")
            check(code == 2 and not s.discord.asked and not store.path().exists() and said.count("\n") == 1, f"{name}: refused", (code, said))
    with scene(threads) as s:
        config.VAULT_DIR.mkdir(exist_ok=True)
        broken = Path(vault._path())
        broken.write_text("{ no vault", encoding="utf-8")
        with logged("bot.vault"):
            code, said = s("run")
        broken.unlink()
        check(code == 2 and not s.discord.asked and not store.path().exists() and "stored secrets" in said, "a vault that can't be read: refused", (code, said))
        with store.only_one(store.lock_path()):
            code, said = s("run")
            check(code == 2 and "Another copier" in said and not s.discord.asked, "a second one: refused", said)
        store.path().write_bytes(b"no database " * 900)
        code, said = s("run")
        check(code == 2 and store.path().read_bytes() == b"no database " * 900, "a file that is no good: refused, and left alone", said)

    with scene(threads) as s:
        was, older_form.redact_secrets = older_form.redact_secrets, lambda text: 1 / 0 if "tide of day 1" in text else text
        try:
            code, said = s("run")
        finally:
            older_form.redact_secrets = was
        check(code == 3 and {r.error for r in s.rows().values()} == {"filter"} and b"tide of day" not in bytes_of(s.folder), "a filter that fails: nothing of it is kept", said)
        check(s("run")[0] == 0 and s.right(), "and later it is")
    with scene(small(8)) as s:
        was, older_form.redact_secrets = older_form.redact_secrets, lambda text: 1 / 0 if "tide of day 1" in text else text
        try:
            code, said = s("run")
        finally:
            older_form.redact_secrets = was
        check(code == 1 and len(s.discord.asked) == 6, "and one that always fails stops it", said)


def test_only_reads() -> None:
    print("\nIt can only read")
    source = Path(older_copy.__file__).read_text(encoding="utf-8")
    check(re.findall(r'"(GET|POST|PUT|PATCH|DELETE|HEAD|OPTIONS)"', source) == ["GET"] and source.count(".request(") == 1
          and not re.search(r"\burllib\b|\brequests\.|aiohttp|websocket|import discord\b(?!_)", source), "one way to ask, and it is GET")
    form = Path(older_form.__file__).read_text(encoding="utf-8")
    check(form.count("discord.Client(") == 1 and not re.search(r"\.(run|login|start|connect|http|fetch_\w+|send)\(", form),
          "and what the comparison reads with is never logged in")
    asker = older_copy.Discord(world.TOKEN)
    for path in ("/channels/1", "/channels/1/messages", "/users/@me/guilds", "/channels/1/messages?limit=1&after=2", "//example.com/x", "/channels/1/messages/2"):
        check(raises(ValueError, asker._once, path), f"not {path}")
    connection = older_copy._connect()
    check(connection.host == "discord.com" and isinstance(connection, http.client.HTTPSConnection) and connection.timeout, "one host")
    whole = "".join(SAID)
    check(world.TOKEN not in whole and not re.search(r"tides|tide of|Sam|Robin|almanac|/tmp|older-copy-", whole), "nothing it said has a title, a text or the token",
          re.findall(r".*(?:tides|tide of|Sam|Robin|almanac|/tmp|older-copy-).*", whole)[:3])


# --- What the app gets ---


class Road:
    """The app's own way to an old conversation: ``Older`` over the real inbox, with
    discord.py's own messages behind it."""

    def __init__(self, s: Scene) -> None:
        self.s, self.asked, self.down = s, 0, False
        bot = SimpleNamespace(user=SimpleNamespace(id=ME), _is_owner=lambda id_: id_ == OWNER, get_partial_messageable=self._channel,
                              _store=SimpleNamespace(list_app_sends=lambda: s.state["app_sends"]))
        self.inbox = AppInbox(bot)

        async def run(do, *args):  # noqa: ANN001, ANN002, ANN202
            return await asyncio.to_thread(do, *args)

        self.older = Older(SimpleNamespace(run=run, events=EventReader(s.folder / "events.db")), self.inbox)

    def _channel(self, thread: int) -> SimpleNamespace:
        found = {m.id: m for m in as_discord(self.s.discord.threads.get(thread, []), thread)}

        def look() -> None:
            self.asked += 1
            if self.down:
                raise ConnectionError
            if thread in self.s.discord.gone:
                raise discord.NotFound(SimpleNamespace(status=404, reason="Not Found"), "Unknown Channel")

        async def history_of(*, limit: int, **where: object):  # noqa: ANN202
            look()
            for message in history([m for _, m in sorted(found.items())], limit, **where):
                yield message

        async def fetch_message(id_: int):  # noqa: ANN202
            look()
            return found[id_]

        return SimpleNamespace(history=history_of, fetch_message=fetch_message)

    def pages(self, thread: int) -> list[dict]:
        """Every page there is, the newest first."""
        async def all_() -> list[dict]:
            got, before = [], None
            while True:
                got.append(await self.older.page(str(thread), before))
                if (cursor := got[-1]["cursor"]) is None:
                    return got
                if before is not None and int(cursor) >= before:
                    raise AssertionError("the cursor stands still")
                before = int(cursor)
        return asyncio.run(all_())

    def around(self, thread: int, message: int) -> tuple[list[str], bool]:
        """From one message all the way up and down: the ids, and whether a hole was
        told of."""
        async def all_() -> tuple[list[str], bool]:
            piece = await self.older.around(str(thread), message)
            got, cursor, after, hole = [m["id"] for m in piece["messages"]], piece["cursor"], piece["after"], False
            if piece["around"] != str(message) or str(message) not in got:
                raise AssertionError("another place")
            while cursor is not None:
                above = await self.older.page(str(thread), int(cursor))
                got, cursor = [*(m["id"] for m in above["messages"]), *got], above["cursor"]
            while after is not None:
                below = await self.older.after(str(thread), int(after))
                got, after, hole = [*got, *(m["id"] for m in below["messages"])], below["after"], hole or below.get("hole", False)
            return got, hole
        return asyncio.run(all_())

    def has(self, thread: int, message: int) -> bool:
        return asyncio.run(self.older.has(str(thread), message))

    def picture(self, thread: int, message: int) -> bytes | None:
        self.inbox._from_file = AsyncMock(return_value=b"a picture")
        return asyncio.run(self.inbox.older_picture(str(thread), str(message), 0))


def test_place() -> None:
    print("\nAround a place")
    went_on, whole, part = thread_of("across 100"), thread_of("mixed"), thread_of("250")
    begins = int(KINDS["across 100"][110]["id"])
    with scene(events=[(went_on, discord_time(begins), [begins])]) as s:
        road = Road(s)
        want = {name: [m["id"] for m in words(road.pages(thread_of(name)))] for name in KINDS}
        spots = {name: ids[:: max(1, len(ids) // 7)] for name, ids in want.items()}
        check(all(road.around(thread_of(n), int(at)) == (want[n], False) for n, ids in spots.items() for at in ids),
              "without a copy: from any place, up and down, the same as page by page")
        s("run")
        road.asked, road.down = 0, True
        wrong = [(n, at) for n, ids in spots.items() for at in ids if road.around(thread_of(n), int(at)) != (want[n], False)]
        check(not wrong and road.asked == 0, "out of the copy the same, and Discord is not asked", (wrong[:2], road.asked))

        for label, thread, at in (("in the log", went_on, begins), ("never there", whole, int(KINDS["mixed"][0]["id"]) + 1),
                                  ("of another thread", whole, int(KINDS["250"][3]["id"])),
                                  ("a status card", thread_of("cards only"), int(KINDS["cards only"][3]["id"]))):
            check(raises(NotThere, road.around, thread, at), f"{label}: nothing there")
        gone = KINDS["250"][100]
        with contextlib.closing(sqlite3.connect(store.path(), isolation_level=None)) as conn:
            conn.execute("UPDATE messages SET body = '{}', purged = 1 WHERE id = ?", (int(gone["id"]),))
        check(raises(NotThere, road.around, part, int(gone["id"])), "taken out: nothing there, though Discord still has it")
        check(road.around(part, int(KINDS["250"][101]["id"])) == ([i for i in want["250"] if i != gone["id"]], False), "and the rest closes up around it")

    print("\n  Where the copy ends")
    talk = world.Talk(part)
    talk.messages = list(KINDS["250"])
    old = [m["id"] for m in talk.messages]

    def goes_on(s: Scene, upto: int) -> Road:
        first = talk.fill(upto).messages[-1]
        s.discord.threads[part] = talk.messages
        s.log([(part, discord_time(int(first["id"])), [int(first["id"])])])
        return Road(s)

    with scene({part: list(talk.messages)}) as s:
        s("run")
        road = goes_on(s, 251)
        check(road.around(part, int(old[200])) == (old, False) and road.asked == 0, "the log ran when it was copied: Discord is not asked", road.asked)
    with scene({part: list(KINDS["250"])}) as s:
        s("run")
        road = goes_on(s, 260)
        with contextlib.closing(sqlite3.connect(store.path(), isolation_level=None)) as conn:
            conn.execute("UPDATE threads SET changed_at = ?", (LOG_BEGAN - 5,))
        road.asked = 0
        check(road.around(part, int(old[200])) == ([m["id"] for m in talk.messages[:259]], False) and road.asked,
              "copied before the log ran: what came after it is asked of Discord")
        road.down = True

        async def below() -> list[dict]:
            got, after = [], old[200]
            while after is not None:
                got.append(await road.older.after(str(part), int(after)))
                after = got[-1]["after"]
            return got
        pages = asyncio.run(below())
        check([m["id"] for p in pages for m in p["messages"]] == old[201:] and [p.get("hole") for p in pages][-1] is True
              and not any(p.get("hole") for p in pages[:-1]), "and when that can't be: the rest of the copy, and that something is missing", pages[-1].get("hole"))


def words(pages: list[dict]) -> list[dict]:
    return [m for p in reversed(pages) for m in p["messages"]]


def drop_copy(s: Scene) -> None:
    for f in s.folder.glob("older.*"):
        f.unlink()


def test_roads() -> None:
    print("\nFrom the copy and from Discord")
    went_on = thread_of("across 100")
    messages = KINDS["across 100"]
    begins = messages[110]
    events = [(went_on, discord_time(int(begins["id"])), [int(begins["id"]), int(messages[109]["id"])])]
    app = thread_of("mixed")
    with scene(events=events) as s:
        sent = next(m for m in KINDS["mixed"] if m["content"].startswith("Sent from the app"))
        s.state["app_sends"] = {"send-1": {"thread_id": str(app), "message_ids": [int(sent["id"])]}}
        road = Road(s)
        before = {id_: road.pages(id_) for id_ in THREADS}
        check(road.asked and not store.path().exists(), "without a copy it is Discord, and no file is made")
        check(s("run")[0] == 0, "copied")
        road.asked, s.state["app_sends"] = 0, {}    # and the bot forgets a send after 90 days
        for name in KINDS:
            id_ = thread_of(name)
            check(road.pages(id_) == before[id_], f"{name}: the same messages, pages and cursors")
            whole = older.read(as_discord([m for m in KINDS[name] if id_ != went_on or int(m["id"]) < int(begins["id"])], id_), me=ME,
                               is_owner=lambda who: who == OWNER, from_app={sent["id"]: "send-1"})
            check([m["id"] for m in words(before[id_])] == [m.id for m in whole if m.id != messages[109]["id"]], f"{name}: all of it, once")
        check(road.asked == 0, "without a request to Discord", road.asked)
        check(next(m for m in words(road.pages(app)) if m["id"] == sent["id"])["from"] == "owner", "what the app sent is still the owner's")
        road.down = True
        check(road.pages(thread_of("250")) == before[thread_of("250")], "and Discord may be down")
        check(not road.has(went_on, int(begins["id"])) and road.has(went_on, int(messages[5]["id"])), "a picture is only asked for of an old one")

        # It got its first event after it was copied.
        road.down, later = False, thread_of("101")
        talk = world.Talk(later)
        talk.messages = list(KINDS["101"])
        talk.add(FRIEND, "In between", after=20 * 86400)
        first = talk.add(OWNER, "On we go", after=30 * 86400)
        s.discord.threads[later] = talk.messages
        s.log([(later, discord_time(int(first["id"])), [int(first["id"])])])
        check([m["id"] for m in words(road.pages(later))] == [m["id"] for m in words(before[later])] and road.asked == 0,
              "one that went on since: still the copy, because the log ran by then and has the rest", road.asked)
        with contextlib.closing(sqlite3.connect(store.path(), isolation_level=None)) as conn:
            conn.execute("UPDATE threads SET changed_at = ? WHERE id = ?", (discord_time(int(begins["id"])), later))
        got = road.pages(later)
        check(road.asked and "In between" in words(got)[-1]["text"], "copied in the hour the log began: Discord, until it is copied again", road.asked)
        s("run")
        road.asked = 0
        check(road.pages(later) == got and road.asked == 0, "and then the copy, the same")

    print("\n  A later try takes nothing away")
    id_ = thread_of("250")
    with scene({id_: KINDS["250"]}) as s:
        road = Road(s)
        want = road.pages(id_)
        s("run")
        extra = world.Talk(id_)
        extra.messages = list(KINDS["250"])
        s.discord.threads[id_] = extra.fill(480).messages
        for name in ("a stop", "403", "404"):
            if name == "a stop":
                s.discord.fault = lambda p, n: "cut" if n > 2 else None
            else:
                s.discord.fault = lambda p, n: None
                (s.discord.closed if name == "403" else s.discord.gone).add(id_)
            s("run", "--again")
            road.asked = 0
            got = road.pages(id_)
            check(words(got)[:250] == words(want) and road.asked == 0 and (name == "404" or got == want), f"{name}: what was copied is still read", s.rows())
            s.discord.closed.clear()
        s("run", "--gone-too")
        drop_copy(s)
        road.asked = 0
        check(words(road.pages(id_)) == [] and road.asked, "gone and not copied: no messages")
    with scene({id_: KINDS["250"]}) as s:
        road = Road(s)
        s.discord.fault = lambda p, n: "cut" if n > 2 else None
        s("run")
        check(len(s.ids(id_)) == 100 and words(road.pages(id_))[0]["id"] == KINDS["250"][0]["id"] and road.asked, "one that is copied in part comes from Discord")
        s.discord.gone = {id_}
        check([m["id"] for m in words(road.pages(id_))] == [m["id"] for m in KINDS["250"][150:]], "and when Discord lost it, what there is")

    print("\n  Taken out")
    drops = [int(m["id"]) for m in KINDS["250"][100:200]]
    with scene({id_: KINDS["250"], app: KINDS["mixed"]}) as s:
        road = Road(s)
        s("run")
        shown = next(m for m in KINDS["mixed"] if m["attachments"] and m["author"]["id"] == str(FRIEND))
        check(road.has(app, int(shown["id"])) and road.picture(app, int(shown["id"])), "a picture that is there")
        with sqlite3.connect(store.path()) as conn:
            conn.executemany("UPDATE messages SET purged = 1, body = '{}' WHERE id = ?", [(d,) for d in [*drops, int(shown["id"])]])
        conn.close()
        want = [m["id"] for m in KINDS["250"] if int(m["id"]) not in drops]
        copy = road.pages(id_)
        check([m["id"] for m in words(copy)] == want, "a whole page of them: it goes on behind it", len(copy))
        check(not road.has(app, int(shown["id"])) and road.picture(app, int(shown["id"])) is None, "and its picture is not given")
        with sqlite3.connect(store.path()) as conn:
            conn.execute("UPDATE threads SET covered = NULL, state = 'failed'")
        conn.close()
        road.asked = 0
        check(road.pages(id_) == copy and road.asked, "nor do they come from Discord")

    print("\n  Hidden")
    odd = "tidal" + "quay9" * 5
    talk = world.Talk(world.FIRST_THREAD).fill(2)
    talk.answer(3)
    talk.messages[3]["content"] = talk.messages[3]["content"][:1880] + " " + API_KEY
    talk.add(FRIEND, f"The word is {odd}.")
    with scene({talk.thread: talk.messages}) as s:
        road = Road(s)
        want = road.pages(talk.thread)
        s("run")
        check(road.pages(talk.thread) == want and [m["from"] for m in words(want)][2:5] == ["session"] * 3 and API_KEY not in str(want),
              "a key in a piece of a long answer: still one answer, on both roads", [m["from"] for m in words(want)])
        check(odd in str(want) and odd.encode() in bytes_of(s.folder), "a word that looks like nothing is kept")
        was, older.redact_secrets = older.redact_secrets, lambda text: was(text).replace(odd, "[hidden]")
        try:
            check(odd not in str(road.pages(talk.thread)), "until it is stored as a key: then it is not shown")
        finally:
            older.redact_secrets = was

    print("\n  A copy that is no good")
    small_ = thread_of("one")
    with scene({small_: KINDS["one"]}) as s:
        road = Road(s)
        want = road.pages(small_)
        s("run")
        good = store.path().read_bytes()

        def newer() -> None:
            with contextlib.closing(sqlite3.connect(store.path())) as conn:
                conn.execute("PRAGMA user_version = 99")

        def locked() -> None:
            conn = sqlite3.connect(store.path(), isolation_level=None)
            HELD.append(conn)
            conn.execute("PRAGMA locking_mode = EXCLUSIVE")
            conn.execute("BEGIN EXCLUSIVE")

        def with_(data: bytes):  # noqa: ANN202
            return lambda: store.path().write_bytes(data)

        for name, make in {"missing": lambda: None, "empty": with_(b""), "half": with_(good[:len(good) // 2]),
                           "damaged": with_(b"\0" * len(good)), "no database": with_(b"no database " * 500), "newer": newer, "locked": locked}.items():
            drop_copy(s)
            if name in ("newer", "locked"):
                store.path().write_bytes(good)
            make()
            here = store.path().read_bytes() if store.path().exists() else None
            store._told.clear()
            road.asked = 0
            with logged("bot.store.older_store") as lines:
                got = [road.pages(small_) for _ in range(3)]
            now = store.path().read_bytes() if store.path().exists() else None
            check(got == [want] * 3 and road.asked == 3 and now == here and len(lines) == (name != "missing"), f"{name}: Discord, as before", (road.asked, lines))
            while HELD:
                HELD.pop().close()
        road.down = True
        drop_copy(s)
        try:
            road.pages(small_)
            check(False, "without both it can't be read")
        except Unreachable:
            check(True, "without both it can't be read")


HELD: list[sqlite3.Connection] = []


# --- Taking something out ---


def purge_(s: Scene, **kw) -> tuple[int, str]:  # noqa: ANN003
    (s.folder / "state.json").write_text(json.dumps(s.state), encoding="utf-8")
    said = io.StringIO()
    with contextlib.redirect_stdout(said), contextlib.redirect_stderr(said):
        code = event_log_purge.run(s.folder / "events.db", s.folder, **{"yes": True, **kw})
    SAID.append(said.getvalue())
    return code, said.getvalue()


def files_of(s: Scene) -> dict[str, bytes]:
    """The two files, with what is still beside them."""
    return {f.name: f.read_bytes() for f in s.folder.iterdir() if ".db" in f.name}


def test_purge() -> None:
    print("\nTaking something out")
    word, other = "lantern-" + "Quartz7741", "harbour-" + "Basalt3308"
    vault.add(word, "LANTERN", "almanac")
    vault.forget("LANTERN")
    talk, plain = world.Talk(thread_of("one")), thread_of("101")
    talk.fill(3)
    leaks = [talk.add(OWNER, f"Use {word} for the gate."),
             talk.add(ME, embeds=[{"type": "rich", "title": "Gate", "fields": [{"name": "Word", "value": word, "inline": True}]}]),
             talk.add(FRIEND, "", attachments=[attachment(f"{word}.png", width=5, height=5)])]
    shot = talk.add(FRIEND, "See the picture", attachments=[attachment("shot.png", width=5, height=5)])
    talk.add(OWNER, f"And {other}.")
    talk.fill(12)
    threads = {talk.thread: talk.messages, plain: KINDS["101"]}
    gone = [int(m["id"]) for m in leaks]

    def with_event(s: Scene) -> None:
        with contextlib.closing(sqlite3.connect(s.folder / "events.db")) as conn:
            conn.execute(event_log._INSERT, (LOG_BEGAN + 5, "1", "message", "bot", "", None, None, f"it is {word}", "{}"))
            conn.commit()

    def title(s: Scene, text: str) -> None:
        s.state["platform_state"]["discord"]["forum_projects"]["almanac"]["threads"][str(talk.thread)]["topic"] = text

    def bodies(s: Scene) -> dict[int, tuple[str, int]]:
        with store.reading(store.path()) as conn:
            return {row[0]: tuple(row[1:]) for row in conn.execute("SELECT id, body, purged FROM messages")}

    try:
        with scene(threads) as s:
            title(s, f"The gate {word}")
            with_event(s)
            s("run", "--limit", "1")
            check(len(s.rows()) == 1 and s("run")[0] == 0, "copied")
            was = bodies(s)
            check(all(any(word.encode() in data for name, data in files_of(s).items() if name.startswith(start)) for start in ("events.db", "older.db")),
                  "a word nobody knew is in both")
            vault.add(word, "LANTERN", "almanac")
            code, said = purge_(s, secret="LANTERN", yes=False, ask=lambda _q: "no")
            check(code == 1 and bodies(s) == was and "1 event(s)" in said and "3 message(s)" in said and "1 title(s)" in said, "asked about once, with both", said)
            code, said = purge_(s, secret="LANTERN", yes=False, ask=lambda _q: "yes")
            now = bodies(s)
            check(code == 0 and not any(word.encode() in data for data in files_of(s).values()), "by name: out of both files", said)
            check({i for i, row in now.items() if row != was[i]} == set(gone) and all(now[i] == ("{}", 1) for i in gone), "only those are empty, and marked")
            check(s.rows()[talk.thread].title == "" and s.rows()[talk.thread].messages == 12, "the title too")
            check("not copied yet" not in said and "Delete the message in Discord by hand" in said, "and it says what is left to do", said)

            # Discord still has it, and nobody knows the word any more.
            vault.forget("LANTERN")
            title(s, "The gate")
            s("run", "--again")
            drop = s.rows()[talk.thread]
            check(bodies(s) == now and drop.title == "The gate" and not any(word.encode() in data for data in files_of(s).values()), "another copy does not bring it back")
            road = Road(s)
            copy = road.pages(talk.thread)
            check(word not in str(copy) and len(words(copy)) == 9 and road.asked == 0, "not in the app, from the copy", copy)
            check(not road.has(talk.thread, gone[2]) and road.picture(talk.thread, gone[2]) is None, "nor its picture")
            check(road.has(talk.thread, int(shot["id"])) and road.picture(talk.thread, int(shot["id"])), "another picture is still there")

            print("\n  One message")
            code, said = purge_(s, message=int(shot["id"]))
            check(code == 0 and bodies(s)[int(shot["id"])] == ("{}", 1) and sum(p for _, p in bodies(s).values()) == 4 and "event(s)" not in said, "the one, and nothing else", said)
            check(not road.has(talk.thread, int(shot["id"])) and road.picture(talk.thread, int(shot["id"])) is None, "its picture is not given any more")
            check(purge_(s, message=int(shot["id"]))[0] == 0, "again: nothing left to do")
            files = files_of(s)
            code, said = purge_(s, message=5)
            check(code == 2 and "no message with that id" in said and files_of(s) == files, "one it does not have", said)
            (s.folder / "events.db").rename(s.folder / "away")
            check(purge_(s, message=int(talk.messages[0]["id"]))[0] == 0, "without the event log")
            (s.folder / "away").rename(s.folder / "events.db")
            with sqlite3.connect(store.path()) as conn:
                conn.execute("UPDATE threads SET covered = NULL, state = 'failed'")
            conn.close()
            check(word not in str(road.pages(talk.thread)) and road.asked, "and from Discord neither, while Discord has it")

        print("\n  Not everything is copied")
        with scene(threads) as s:
            vault.add(other, "HARBOUR", "almanac")
            code, said = purge_(s, secret="HARBOUR")
            check(code == 0 and "no copy of the older" in said and "2 older conversation(s) are not copied yet" in said and not store.path().exists(), "no copy at all: said, and fine", said)
            s("run", "--limit", "1")
            check("1 older conversation(s) are not copied yet" in purge_(s, secret="HARBOUR")[1], "one of them")
            s("run")
            check(other.encode() not in bytes_of(s.folder) and "not copied yet" not in purge_(s, secret="HARBOUR")[1], "copied while it is stored: it never gets in")
            code, said = purge_(s, event=1)
            check(code == 0 and "older conversations to empty" not in said, "an event is only in the log")
            store.path().unlink()
            check(purge_(s, message=5)[0] == 2 and not store.path().exists(), "a message, without a copy")
            vault.forget("HARBOUR")

        print("\n  Refused, and nothing changed")
        with scene(threads) as s:
            with_event(s)
            s("run")
            vault.add(word, "LANTERN", "almanac")
            for f in ("events.db", "older.db"):     # as they lie there after a stop
                with contextlib.closing(sqlite3.connect(s.folder / f)) as conn:
                    conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")

            def refused(label: str, says: str, **kw) -> None:  # noqa: ANN003
                before = files_of(s)
                code, said = purge_(s, **{"secret": "LANTERN", **kw})
                check(code == 2 and says in said and files_of(s) == before, f"{label}: refused", (code, said))

            with store.only_one(store.lock_path()):
                refused("the copier is running", "being copied")
                refused("the copier is running, one message", "being copied", secret=None, message=gone[0])
                check(purge_(s, event=1, secret=None)[0] == 0, "an event does not mind it")
            code, said = s("run", "--again")
            check(code == 0, "and the copier can go on after a purge", said)
            pid = s.folder / "bot.pid"
            with patched(event_log_purge, is_process_alive=lambda _p: True, is_bot_process=lambda _p, _r: True):
                pid.write_text("4242")
                refused("the bot is running", "systemctl --user stop")
                refused("the bot is running, one message", "systemctl --user stop", secret=None, message=gone[0])
            pid.unlink()
            for f in ("events.db", "older.db"):
                file, good = s.folder / f, (s.folder / f).read_bytes()
                with contextlib.closing(sqlite3.connect(file)) as conn:
                    version = conn.execute("PRAGMA user_version").fetchone()[0]
                    conn.execute("PRAGMA user_version = 99")
                refused(f"{f} is newer", "has schema 99")
                with contextlib.closing(sqlite3.connect(file)) as conn:
                    conn.execute(f"PRAGMA user_version = {version}")
                with contextlib.closing(sqlite3.connect(file)) as conn:
                    conn.execute("BEGIN")
                    conn.execute("SELECT count(*) FROM sqlite_master").fetchone()
                    refused(f"{f} is being read", "to itself")
                for side in ("-wal", "-shm"):
                    Path(f"{file}{side}").unlink(missing_ok=True)
                file.write_bytes(good[:100] + b"\x07" * (len(good) - 100))
                refused(f"{f} is damaged", "Nothing was changed")
                for side in ("-wal", "-shm"):
                    Path(f"{file}{side}").unlink(missing_ok=True)
                file.write_bytes(good)

            print("\n  Between the two files")

            def fails(*_a: object) -> None:
                raise sqlite3.OperationalError("disk I/O error")

            with patched(event_log_purge, _empty_older=fails):
                refused("one message, and it can't be written", "No text was removed", secret=None, message=gone[0])
                code, said = purge_(s, secret="LANTERN")
            check(code == 3 and "the copy of the older conversations is not" in said and word in str(bodies(s)), "the second fails: it says which", (code, said))
            code, said = purge_(s, secret="LANTERN")
            check(code == 0 and "0 event(s)" in said and not any(word.encode() in data for data in files_of(s).values()), "running it again finishes it", said)
    finally:
        vault.forget("LANTERN")
        vault.forget("HARBOUR")
    check(not any(w in text for w in (word, other) for text in SAID), "neither word was ever printed")


# --- Next to Discord ---


def test_compare() -> None:
    print("\nNext to Discord")
    with scene() as s:
        code, said = s("compare")
        check(code == 2 and "no copy yet" in said and not s.discord.asked and not store.path().exists(), "without a copy: refused", said)
        s("run")
        files = files_of(s)
        code, said = s("compare", "--threads", "50")
        total = sum(map(len, KINDS.values()))
        check(code == 0 and f"{len(KINDS)} threads with {total} messages compared" in said and "In order" in said, "everything there is: in order", said)
        check("NOT" not in said and "Changed after" not in said, "with nothing to explain", said)
        want = 1 + sum(len(m) // 100 + 1 for m in KINDS.values())
        check(len(s.discord.asked) == want and {m for m, _ in s.discord.asked} == {"GET"} and sum(s.clock.waits) >= 0.5 * (want - 1) - 0.01,
              "reading only, at the same pace", len(s.discord.asked))
        check({k: v for k, v in files_of(s).items() if k == "older.db"} == {"older.db": files["older.db"]}, "and the copy is as it was")

        def chosen(*more: str) -> tuple[list[str], str]:
            said = s("compare", "--threads", "4", *more)[1]
            return list(dict.fromkeys(p.split("/")[4] for p in s.discord.pages())), said

        first, said = chosen()
        seed = said.partition("--seed ")[2].partition(".")[0]
        check(len(first) == 4 and chosen("--seed", seed)[0] == first, "the same ones with the seed it printed", (first, seed))
        check(len({tuple(chosen("--seed", str(n))[0]) for n in range(6)}) > 1, "others with another")
        with store.only_one(store.lock_path()):
            code, said = s("compare")
        check(code == 2 and "copier is running" in said, "not next to the copier", said)
        s.discord.me = FRIEND
        check(s("compare")[0] == 2, "nor with another bot")
        s.discord.me = ME
        s.discord.closed = set(s.discord.threads)
        code, said = s("compare")
        check(code == 1 and "0 threads with 0 messages compared" in said and "In order" not in said, "nothing could be read: not called in order", said)
        s.discord.closed = set()
        s.discord.gone = set(s.discord.threads)
        check(s("compare")[0] == 1, "nor when Discord knows none of them")
        s.discord.gone = {thread_of("one")}
        code, said = s("compare", "--threads", "50")
        check(code == 0 and "1 threads are no longer in Discord" in said, "one that is gone is told apart", said)

    print("\n  The ones it takes")
    few = small(60) | {thread_of(n): KINDS[n] for n in ("mixed", "250", "across 50")}
    with scene(few) as s:
        s("run")
        with store.reading(store.path()) as conn:
            picks = [[row.id for row in older_copy._pick(conn, store.read_threads(conn), 20, older_copy.random.Random(n))] for n in range(30)]
        check(all(len(set(p)) == 20 for p in picks), "as many as asked, none twice")
        check(all({thread_of("mixed"), thread_of("across 50")} <= set(p) for p in picks), "the special ones, though they are few")

    word = "lantern-" + "Quartz7741"

    def difference(label: str, says: str, change, *, code: int = 1, there: bool = True) -> None:  # noqa: ANN001
        """One thing is put wrong, in Discord (``there``) or in the file."""
        talk = world.Talk(thread_of("one"))
        talk.fill(4)
        talk.add(FRIEND, "Look", attachments=[attachment("shot.png", width=5, height=5)])
        talk.answer(2)
        talk.add(ME, embeds=[{"type": "rich", "title": "Paid", "description": "It went out."}])
        with scene({talk.thread: talk.messages}) as s:
            s("run")
            if there:
                s.discord.threads[talk.thread] = messages = json.loads(json.dumps(talk.messages))
                at = change(messages)
            else:
                with contextlib.closing(sqlite3.connect(store.path())) as conn:
                    at = change(conn, talk.messages)
                    conn.commit()
            got, said = s("compare")
            check(got == code and f"  {says}: 1 ({at})" in said and ("NOT in order" in said) == (code == 1), label, (got, said))

    def there(at: int, do):  # noqa: ANN001, ANN202
        def change(messages: list[dict]) -> str:
            id_ = messages[at]["id"]
            do(messages, messages[at])
            return id_
        return change

    def here(at: int, do):  # noqa: ANN001, ANN202
        def change(conn: sqlite3.Connection, messages: list[dict]) -> str:
            id_ = messages[at]["id"]
            form = json.loads(conn.execute("SELECT body FROM messages WHERE id = ?", (int(id_),)).fetchone()[0])
            do(form)
            conn.execute("UPDATE messages SET body = ? WHERE id = ?", (json.dumps(form), int(id_)))
            return id_
        return change

    def row(at: int, sql: str):  # noqa: ANN202
        def change(conn: sqlite3.Connection, messages: list[dict]) -> str:
            conn.execute(sql, (int(messages[at]["id"]),))
            return messages[at]["id"]
        return change

    print("\n  What it finds")
    difference("a message that is missing", "not in the copy", row(1, "DELETE FROM messages WHERE id = ?"), there=False)
    difference("another text", "text", here(1, lambda f: f.update(text="The tide comes later.")), there=False)
    difference("a text that is gone", "text", here(1, lambda f: f.pop("text")), there=False)
    difference("another author", "author", here(1, lambda f: f["author"].update(id=str(OWNER + 5))), there=False)
    difference("another kind", "kind of message", here(1, lambda f: f.update(type=4)), there=False)
    difference("a time that is not the one in its id", "time", there(1, lambda _all, m: m.update(timestamp="2026-05-01T10:00:00+00:00")))
    difference("a file less", "number of files", here(4, lambda f: f.pop("files")), there=False)
    difference("a card less", "number of cards", here(8, lambda f: f.pop("cards")), there=False)
    difference("the words in a card", "what the app shows of it", here(8, lambda f: f["cards"][0].update(text="It did not.")), there=False)
    difference("a purged one with something in it", "emptied, and there is something in it", row(1, "UPDATE messages SET purged = 1 WHERE id = ?"), there=False)
    difference("a raw key", "a key in the copy", here(8, lambda f: f["cards"][0].update(footer=API_KEY)), there=False)
    difference("a form that is no good", "could not be compared, a whole thread",
               lambda conn, _m: (conn.execute("UPDATE messages SET body = '[' WHERE id = ?", (int(_m[1]["id"]),)), thread_of("one"))[1], there=False)
    difference("a key in a title", "a key in the copy, in the title of a thread",
               lambda conn, _m: (conn.execute("UPDATE threads SET title = ?", (API_KEY,)), thread_of("one"))[1], there=False)

    print("\n  What came after")
    later = "2026-06-01T10:00:00.123000+00:00"
    difference("edited", "edited since", there(1, lambda _all, m: m.update(content="Other words", edited_timestamp=later)), code=0)
    difference("deleted", "deleted in Discord since", there(1, lambda every, m: every.remove(m)), code=0)
    difference("purged", "emptied by hand", row(1, "UPDATE messages SET purged = 1, body = '{}' WHERE id = ?"), code=0, there=False)
    difference("another name", "author has another name now", there(1, lambda _all, m: m["author"].update(global_name="Robin of the quay")), code=0)

    print("\n  A key that was stored after the copy")
    talk = world.Talk(thread_of("one"))
    talk.fill(3)
    leak = talk.add(OWNER, f"Use {word} for the gate.")
    with scene({talk.thread: talk.messages}) as s:
        s("run")
        check(s("compare")[0] == 0, "nobody knows it")
        vault.add(word, "LANTERN", "almanac")
        try:
            code, said = s("compare")
            check(code == 1 and f"a key in the copy: 1 ({leak['id']})" in said and "event_log_purge.py --secret NAME" in said, "found, with what to do", said)
            purge_(s, secret="LANTERN")
            code, said = s("compare")
            check(code == 0 and "emptied by hand: 1" in said, "and in order after the purge", said)
        finally:
            vault.forget("LANTERN")
        check(not any(word in text or API_KEY in text for text in SAID), "it never says a key")


def test_never_the_real_one() -> None:
    print("\nNo harness opens the bot's own copy")
    here = Path(__file__).resolve().parent
    reads = re.compile(r"\.older\(|older_copy\(|older_picture\(|older_store\b|\bAppInbox\(")
    loose = [f.name for f in sorted(here.glob("test_*.py")) if reads.search(text := f.read_text(encoding="utf-8"))
             and not re.search(r"config\.DATA_DIR(, [\w.]+)* = |from _app_world import|import test_app_inbox\b", text)]
    check(not loose, "each that could read it has a data folder of its own", loose)


def main() -> int:
    tests = (test_form, test_filter, test_store, test_bad_files, test_run, test_borders, test_stops, test_process,
             test_answers, test_refused, test_only_reads, test_roads, test_place, test_purge, test_compare, test_never_the_real_one)
    for test in tests:
        try:
            test()
        except Exception:
            traceback.print_exc()
            check(False, f"{test.__name__} ran to its end")
    shutil.rmtree(TMP, ignore_errors=True)
    print(f"\n{'OK' if not FAILS else 'FAILED'}: {len(FAILS)} failure(s)")
    for label in FAILS:
        print(f"  - {label}")
    return 1 if FAILS else 0


if __name__ == "__main__":
    sys.exit(main())
