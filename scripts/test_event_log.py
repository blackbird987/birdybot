"""Regression test for the per-thread event log (docs/design/event-log.md).

The log runs in shadow: the bot writes it and nothing reads it. So what is
pinned here is that it can do no harm (inert until started, never raises, never
blocks, never holds a key or text the door is still asking about) and that what
it holds is right: one event per answer with the whole text, a person's event
holding only that person's words, and a failed edit logged as failed. The table
refuses UPDATE and DELETE, so an event written wrong stays wrong. The one way
around that, the purge script for a leaked key, is run here on copies only.

Every database is a temp file and every key is fake. Nothing here touches the
running bot, its data folder or Discord.

Run: python scripts/test_event_log.py
Exit 0 = all pass, exit 1 = failures.
"""

from __future__ import annotations

import _bootstrap  # noqa: F401

import ast
import asyncio
import contextlib
import functools
import inspect
import io
import json
import logging
import os
import re
import shutil
import sqlite3
import stat
import subprocess
import sys
import tempfile
import threading
import time
import traceback
from collections import Counter
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import discord  # noqa: E402

from bot import config, vault  # noqa: E402

TMP = Path(tempfile.mkdtemp(prefix="event_log_"))
config.VAULT_DIR = TMP / "vault"
config.PENDING_IMAGES_DIR = TMP / "pending_images"
config.PENDING_IMAGES_DIR.mkdir()
config.PICTURES_DIR = TMP / "pictures"

import event_log as reader  # noqa: E402  -- scripts/event_log.py, the read-only script
import event_log_purge as purge  # noqa: E402
from _app_world import png  # noqa: E402

from bot import app  # noqa: E402
from bot.claude.types import (  # noqa: E402
    Instance,
    InstanceOrigin,
    InstanceStatus,
    InstanceType,
    KillOutcome,
    RunResult,
)
from bot.discord import bot as bot_mod  # noqa: E402
from bot.discord import inbound  # noqa: E402
from bot.discord import forums, interactions, modals, peer_turns, secret_door  # noqa: E402
from bot.discord.access import AccessResult  # noqa: E402
from bot.discord.adapter import DiscordMessenger  # noqa: E402
from bot.discord.attachments import _append_attachment_text  # noqa: E402
from bot.discord.bot import ClaudeBot, _AutoDeleteMessenger  # noqa: E402
from bot.discord.forums import ThreadInfo  # noqa: E402
from bot.engine import callbacks, instance_cmds, lifecycle, query, recap  # noqa: E402
from bot.engine.directives import choices  # noqa: E402
from bot.platform import recording, redact  # noqa: E402
from bot.platform.base import ButtonSpec, CardSpec, MessageHandle, PageSpec, RequestContext  # noqa: E402
from bot.platform.recording import RecordingMessenger  # noqa: E402
from bot.secret_detect import REMOVED  # noqa: E402
from bot.services import audio  # noqa: E402
from bot.store import event_copies, event_log, file_store, picture_store  # noqa: E402
from bot.store.state import StateStore  # noqa: E402

FAILS: list[str] = []
OWNER = AccessResult(allowed=True, is_owner=True)
GUEST = AccessResult(allowed=True, is_owner=False, mode_ceiling="explore", bash_policy="none")

# Fake, and assembled here so no scanner reads this file as holding a key.
KEY = "sk-proj-" + "a1B2c3D4e5F6g7H8" * 3     # taken by the door without asking
UNSURE = "xQ7mK2pL9vR4tY8wN3bF6hJ1sD5gZ0cA"  # the door asks the owner about it

THREAD = 100
T = str(THREAD)


def check(cond: object, label: str, detail: object = "") -> None:
    print(f"  {'PASS' if cond else 'FAIL'}  {label}")
    if not cond:
        if detail != "":
            print(f"        {detail!r}"[:1500])
        FAILS.append(label)


# --- Helpers ---------------------------------------------------------------


def new_path() -> Path:
    return Path(tempfile.mkdtemp(dir=TMP)) / "events.db"


def read(path: Path) -> list[dict]:
    with contextlib.closing(reader.open_log(path)) as conn:
        return [reader.as_event(r) for r in conn.execute("SELECT * FROM events ORDER BY id")]


def wait_for(path: Path, n: int, timeout: float = 5.0) -> list[dict]:
    """The events once there are ``n``, or whatever is there at the timeout."""
    end = time.monotonic() + timeout
    while len(events := read(path)) < n and time.monotonic() < end:
        time.sleep(0.01)
    return events


@contextlib.contextmanager
def running(path: Path | None = None):
    """The log, running on a temp file. ``.events`` is filled in at the end."""
    out = SimpleNamespace(path=path or new_path(), events=[])
    event_log._warned.clear()
    event_log.start(out.path)
    try:
        yield out
    finally:
        event_log.stop(10)
        out.events = read(out.path)


@contextlib.contextmanager
def patched(target: object, **values: object):
    saved = {k: getattr(target, k) for k in values}
    for k, v in values.items():
        setattr(target, k, v)
    try:
        yield
    finally:
        for k, v in saved.items():
            setattr(target, k, v)


@contextlib.contextmanager
def log_lines(name: str):
    """Messages the logger ``name`` writes inside the block."""
    lines: list[str] = []
    handler = logging.Handler()
    handler.emit = lambda r: lines.append(r.getMessage())
    logger = logging.getLogger(name)
    logger.addHandler(handler)
    try:
        yield lines
    finally:
        logger.removeHandler(handler)


def raw_bytes(path: Path) -> bytes:
    files = [path, Path(f"{path}-wal"), Path(f"{path}-shm")]
    return b"".join(p.read_bytes() for p in files if p.exists())


def kinds(events: list[dict]) -> list[str]:
    return [e["kind"] for e in events]


def ids_of(event: dict) -> list[str]:
    return event["data"].get("message_ids") or [event["message_id"]]


def reset_vault() -> None:
    shutil.rmtree(config.VAULT_DIR, ignore_errors=True)
    vault._literal_cache = None
    redact._literal_cache = None
    secret_door._holds.clear()
    secret_door._held_message_ids.clear()
    secret_door._not_secret.clear()


async def drain() -> None:
    """Let every task the code under test started run to its end."""
    for _ in range(20):
        tasks = [t for t in asyncio.all_tasks() if t is not asyncio.current_task()
                 and not t.get_coro().__name__.startswith("_expire")]
        if not tasks:
            return
        await asyncio.wait(tasks, timeout=2)


class FakeMessenger:
    """A Messenger that posts nowhere. ``refuse`` names the sends that raise."""

    platform_name = "discord"

    def __init__(self, *refuse: str, limit: int = 2000) -> None:
        self.refuse = set(refuse)
        self.limit = limit
        self.calls: list[tuple[str, tuple, dict]] = []
        self.n = 0

    async def _send(self, name: str, *args, **kwargs):
        self.calls.append((name, args, kwargs))
        if name in self.refuse:
            raise RuntimeError(f"{name} refused")
        self.n += 1
        return str(5000 + self.n)

    async def send_text(self, channel_id, text, buttons=None, silent=False):
        return await self._send("send_text", channel_id, text, buttons, silent)

    async def send_result(self, channel_id, text, metadata=None, buttons=None,
                          silent=False, mention_user_id=None):
        return await self._send("send_result", channel_id, text)

    async def send_card(self, channel_id, card, buttons=None, silent=False, mention_user_id=None):
        return await self._send("send_card", channel_id, card)

    async def send_thinking(self, channel_id, text, buttons=None):
        msg_id = await self._send("send_thinking", channel_id, text)
        return MessageHandle(platform="discord", _data={"message_id": msg_id, "channel_id": channel_id})

    async def edit_thinking(self, handle, text, buttons=None, *, footer=None, severity=None):
        await self._send("edit_thinking", handle, text)

    async def edit_text(self, channel_id, msg_id, text, buttons=None):
        await self._send("edit_text", channel_id, msg_id, text)

    async def delete_message(self, channel_id, msg_id):
        await self._send("delete_message", channel_id, msg_id)

    async def strip_button_rows(self, channel_id, msg_id, prefix):
        await self._send("strip_button_rows", channel_id, msg_id, prefix)

    async def send_file(self, channel_id, file_path, filename, caption=None):
        return await self._send("send_file", channel_id, file_path)

    async def send_files(self, channel_id, file_paths, caption=None):
        return [await self._send("send_files", channel_id, p) for p in file_paths]

    async def send_page(self, channel_id, page):
        return await self._send("send_page", channel_id, page)

    async def close_conversation(self, channel_id, *, skip_mention=False):
        await self._send("close_conversation", channel_id)

    async def is_conversation_closed(self, channel_id):
        return False

    def markdown_to_markup(self, md):
        return md

    def escape(self, text):
        return text

    def chunk_message(self, text):
        return [text[i:i + self.limit] for i in range(0, len(text), self.limit)]

    def format_mention(self, user_id):
        return f"<@{user_id}>"

    def shows_buttons(self, channel_id):
        return True

    def names(self) -> list[str]:
        return [name for name, _, _ in self.calls]


def new_store() -> StateStore:
    folder = Path(tempfile.mkdtemp(dir=TMP))
    return StateStore(folder / "state.json", folder / "results")


def new_ctx(inner: FakeMessenger | None = None, *, source: str = "user_message", **kw) -> RequestContext:
    return RequestContext(
        messenger=RecordingMessenger(inner or FakeMessenger()), channel_id=T,
        platform="discord", store=new_store(), runner=MagicMock(), source=source, **kw)


def new_inst(**kw) -> Instance:
    return Instance(**{
        "id": "q-1", "name": None, "instance_type": InstanceType.QUERY, "prompt": "p",
        "repo_name": "bot", "repo_path": str(TMP), "status": InstanceStatus.COMPLETED,
        "session_id": "sess-1", **kw})


# --- 1. Inert until started ------------------------------------------------


def test_inert() -> None:
    print("inert until started")
    check(not event_log.active(), "importing the bot starts nothing")
    event_log.record("message", T, "nobody hears this")
    event_log.stop()
    check(not event_log.active(), "record and stop do nothing before start")

    # A fresh process with its own data folder, so this one's patches do not count.
    home = Path(tempfile.mkdtemp(dir=TMP))
    code = (
        "import sys; sys.path.insert(0, sys.argv[1]); from pathlib import Path\n"
        "from bot import config\n"
        "config.EVENT_LOG_FILE = Path(sys.argv[2]) / 'events.db'\n"
        "import bot.app, bot.discord.bot, bot.engine.commands\n"
        "from bot.store import event_log\n"
        "event_log.record('message', '1', 'x')\n"
        "assert not event_log.active()\n"
    )
    done = subprocess.run([sys.executable, "-c", code, str(ROOT), str(home)], cwd=home,
                          env={**os.environ, "DATA_DIR": str(home)},
                          capture_output=True, text=True, timeout=120)
    check(done.returncode == 0, "importing everything works without the log", done.stderr[-800:])
    check(not list(home.rglob("events.db*")), "and creates no database")

    starters = []
    for path in [*(ROOT / "bot").rglob("*.py"), *(ROOT / "scripts").glob("*.py")]:
        # The harnesses that start it, each on a temp file.
        if path.name in ("test_event_log.py", "test_drain_queue.py", "test_app_inbox.py", "_app_world.py",
                         "test_first_post.py", "test_nothing_new.py", "test_account_login.py", "test_page_directive.py"):
            continue
        text = path.read_text(encoding="utf-8")
        if "event_log" not in text:
            continue
        for node in ast.walk(ast.parse(text)):
            if (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
                    and node.func.attr == "start"
                    and getattr(node.func.value, "id", "") == "event_log"):
                starters.append(str(path.relative_to(ROOT)))
    check(starters == ["bot/app.py"], "only bot/app.py starts it", starters)

    source = (ROOT / "bot/app.py").read_text(encoding="utf-8")
    order = [source.index(s) for s in (
        "\n    _start_event_log()", "discord_bot.close()", "event_log.stop, 5.0", "\n    _release_pid_lock()")]
    check(order == sorted(order), "stopped after Discord closes and before the lock is released", order)


# --- 2. The file -----------------------------------------------------------


def test_store() -> None:
    print("order, cursor and append-only")
    with running() as log:
        for i in range(500):
            event_log.record("message", str(i % 3), f"m{i}", message_id=str(i))
    check([e["body"] for e in log.events] == [f"m{i}" for i in range(500)], "written in the order given")
    check([e["id"] for e in log.events] == list(range(1, 501)), "one cursor over every thread")

    with contextlib.closing(reader.open_log(log.path)) as conn:
        first = reader.read_thread(conn, "1", after=0, limit=10)
        rest = reader.read_thread(conn, "1", after=first[-1]["id"], limit=1000)
        everything = [e["id"] for e in log.events if e["thread_id"] == "1"]
        check([e["id"] for e in first + rest] == everything, "a reader resumes from its cursor")
        last = reader.read_thread(conn, "1", limit=5)
        check([e["id"] for e in last] == everything[-5:], "without a cursor it gets the last ones, oldest first")
        try:
            conn.execute("INSERT INTO events (ts, thread_id, kind, actor, source, body, data)"
                         " VALUES (0, '', '', '', '', '', '{}')")
            check(False, "the script's connection cannot write")
        except sqlite3.OperationalError:
            check(True, "the script's connection cannot write")

    with contextlib.closing(sqlite3.connect(log.path)) as conn:
        for statement in ("UPDATE events SET body = 'x' WHERE id = 1", "DELETE FROM events WHERE id = 1",
                          "DELETE FROM events"):
            try:
                conn.execute(statement)
                check(False, f"refused: {statement}")
            except sqlite3.IntegrityError as e:
                check("append-only" in str(e), f"refused: {statement}")
        check(conn.execute("PRAGMA user_version").fetchone()[0] == event_log.SCHEMA_VERSION,
              "the schema version is stamped")
        check(conn.execute("PRAGMA journal_mode").fetchone()[0] == "wal", "write-ahead logging is on")

    with running(log.path) as log:
        event_log.record("message", T, "after a restart")
    check(log.events[-1]["id"] == 501 and len(log.events) == 501, "ids go on after a restart")

    # Only the bot's own user may read it, also when an older file was looser.
    path = new_path()
    path.touch(mode=0o644)
    path.chmod(0o644)
    with running(path) as log:
        event_log.record("message", T, "x")
        wait_for(path, 1)
        modes = {p.name: stat.S_IMODE(p.stat().st_mode) for p in path.parent.iterdir()}
    check(modes == {"events.db": 0o600, "events.db-wal": 0o600, "events.db-shm": 0o600},
          "all three files are private", modes)

    with contextlib.closing(sqlite3.connect(newer := new_path())) as conn:
        conn.execute("PRAGMA user_version = 99")
    try:
        event_log.start(newer)
        check(False, "a file from a newer bot is refused")
    except event_log.EventLogError:
        check(not event_log.active(), "a file from a newer bot is refused")

    print("flush on stop")
    path = new_path()
    event_log.start(path)
    event_log.start(second := new_path())
    check(event_log.active() and not second.exists(), "a second start is a no-op")
    for i in range(3000):
        event_log.record("message", T, f"m{i}")
    event_log.stop(20)
    check(len(read(path)) == 3000, "everything queued is written before stop returns")
    event_log.record("message", T, "too late")
    check(len(read(path)) == 3000 and not event_log.active(), "nothing is taken after it")


# --- 3. Trouble ------------------------------------------------------------


def test_trouble() -> None:
    print("a broken file")
    broken = new_path()
    broken.write_bytes(b"this is not a database, it is a sentence" * 50)
    missing = new_path().parent / "no" / "such" / "events.db"
    for path, label in ((broken, "a corrupt file"), (missing, "a missing folder")):
        with patched(config, EVENT_LOG_FILE=path, EVENT_LOG_ENABLED=True), log_lines("bot.app") as lines:
            app._start_event_log()
        check(not event_log.active() and len(lines) == 1, f"{label}: one error, and the bot goes on", lines)
    check(broken.read_bytes().startswith(b"this is not"), "the corrupt file is left as it was")
    with patched(config, EVENT_LOG_FILE=(off := new_path()), EVENT_LOG_ENABLED=False):
        app._start_event_log()
    check(not event_log.active() and not off.exists(), "switched off: no file")
    with patched(config, EVENT_LOG_FILE=(on := new_path()), EVENT_LOG_ENABLED=True):
        app._start_event_log()
    check(event_log.active() and on.exists() and picture_store.current(), "switched on: running, and pictures are kept")
    event_log.stop()
    picture_store.stop()

    print("a locked file")
    path = new_path()
    with patched(event_log, BUSY_TIMEOUT_MS=20, RETRY_FIRST_SECS=0.02, RETRY_MAX_SECS=0.05):
        with log_lines("bot.store.event_log") as lines, running(path) as log:
            event_log.record("message", T, "before")
            wait_for(path, 1)
            with contextlib.closing(sqlite3.connect(path, isolation_level=None)) as other:
                other.execute("BEGIN IMMEDIATE")
                messenger = RecordingMessenger(FakeMessenger())
                started = time.monotonic()
                for i in range(200):
                    asyncio.run(messenger.send_text(T, f"during {i}"))
                took = time.monotonic() - started
                time.sleep(0.3)
                check(len(read(path)) == 1, "nothing gets in while another process holds the lock")
                other.execute("ROLLBACK")
            wait_for(path, 201)
    check(took < 2, "sends do not wait for the lock", took)
    check([e["body"] for e in log.events] == ["before", *(f"during {i}" for i in range(200))],
          "and all of it is written, in order, once the lock is gone")
    check(len(lines) == 1, "many failed writes give one warning", lines)

    with patched(event_log, BUSY_TIMEOUT_MS=20, RETRY_FIRST_SECS=5.0):
        event_log.start(path := new_path())
        with contextlib.closing(sqlite3.connect(path, isolation_level=None)) as other:
            other.execute("BEGIN IMMEDIATE")
            event_log.record("message", T, "stuck")
            started = time.monotonic()
            event_log.stop(2)
            check(time.monotonic() - started < 1.9, "stop gives up on a lock instead of waiting out a retry")
            other.execute("ROLLBACK")

    print("a full disk")
    path = new_path()
    with patched(event_log, RETRY_FIRST_SECS=0.02, RETRY_MAX_SECS=0.05):
        with log_lines("bot.store.event_log") as lines, running(path) as log:
            conn = event_log._writer._conn
            pages = conn.execute("PRAGMA page_count").fetchone()[0]
            conn.execute(f"PRAGMA max_page_count = {pages}")
            inner = FakeMessenger()
            sent = asyncio.run(RecordingMessenger(inner).send_text(T, "x" * 100_000))
            deadline = time.monotonic() + 10
            while not lines and time.monotonic() < deadline:
                time.sleep(0.01)
            time.sleep(0.3)    # room for a second warning, which must not come
            check(sent == "5001" and inner.names() == ["send_text"], "a send works on a full disk")
            check(read(path) == [], "the event is not in the file")
            check(len(lines) == 1 and "full" in lines[0], "one warning, not one per retry", lines)
            conn.execute("PRAGMA max_page_count = 1000000")
            wait_for(path, 1)
    check(len(log.events) == 1 and len(log.events[0]["body"]) == 100_000, "it is written once there is room")

    print("a full queue")
    for limits, body in (({"MAX_EVENTS": 10}, "x"), ({"MAX_CHARS": 1000}, "x" * 100)):
        name = next(iter(limits))
        path = new_path()
        with patched(event_log, BUSY_TIMEOUT_MS=20, RETRY_FIRST_SECS=0.02, RETRY_MAX_SECS=0.05, **limits):
            with running(path) as log, contextlib.closing(
                    sqlite3.connect(path, isolation_level=None)) as other:
                other.execute("BEGIN IMMEDIATE")
                held = event_log._writer
                event_log.record("message", T, body)
                end = time.monotonic() + 5
                while held._queue and time.monotonic() < end:
                    time.sleep(0.001)  # until the writer has taken it and is stuck on the lock
                for _ in range(99):
                    event_log.record("message", T, body)
                check(len(held._queue) <= 11 and held._chars <= event_log.MAX_CHARS, f"{name}: bounded")
                other.execute("ROLLBACK")
                end = time.monotonic() + 5
                while (held._queue or held._dropped) and time.monotonic() < end:
                    time.sleep(0.01)
                event_log.record("message", T, "later")
        gaps = [e for e in log.events if e["kind"] == "gap"]
        written = sum(e["kind"] == "message" and e["body"] != "later" for e in log.events)
        dropped = sum(e["data"]["dropped"] for e in gaps)
        check(len(gaps) == 1 and gaps[0]["actor"] == "system", f"{name}: one gap event", gaps)
        check(written + dropped == 100 and dropped > 0, f"{name}: written and dropped add up",
              (written, dropped))
        check(log.events[-1]["body"] == "later", f"{name}: and it goes on after")

    print("odd values")
    with running() as log:
        event_log.record("message", T, "ok")
        event_log.record("message", T, "\ud800 lone surrogate", data={"\ud800": "\ud800"})
        event_log.record("message", 100, 12345, data={"x": object(), "y": {1, 2}, 3: Path("/a")})
        event_log.record("message", None, None)
        with log_lines("bot.store.event_log") as lines:
            event_log.record("message", T, "who", actor="somebody")
        check(len(lines) == 1, "an unknown actor is refused with a warning", lines)
        event_log.record("message", T, "ok too")
    check([e["body"] for e in log.events] == ["ok", "? lone surrogate", "12345", "", "ok too"],
          "none of it raises or costs a neighbour", [e["body"] for e in log.events])

    def failing(text):
        if "poison" in text:
            raise RuntimeError("filter broke")
        return text

    with patched(event_log, redact_secrets=failing), running() as log:
        event_log.record("message", T, "before")
        event_log.record("message", T, "poison")
        event_log.record("message", T, "after")
    check([e["body"] for e in log.events if e["kind"] == "message"] == ["before", "after"],
          "text the filter chokes on is dropped, not stored raw")
    check(sum(e["data"]["dropped"] for e in log.events if e["kind"] == "gap") == 1, "and counted")
    check(b"poison" not in raw_bytes(log.path), "it is nowhere in the file")


# --- 4. The wrapper --------------------------------------------------------


async def test_wrapper() -> None:
    print("the messenger wrapper")
    inner = FakeMessenger()
    messenger = RecordingMessenger(inner)
    handle = MessageHandle(platform="discord", _data={"message_id": "77", "channel_id": T})
    photo = TMP / "photo.png"
    photo.write_bytes(b"12345")
    buttons = [[ButtonSpec("Merge", "merge:t-1")]]
    card = CardSpec(title="Done", description="what changed", fields=[("Open", "nothing", False)],
                    footer="3m", image_path=str(photo))
    calls = {
        "send_text": ((T, "hello", buttons, True), {}),
        "send_result": ((T, "answer"), {
            "metadata": {"Cost": "$1", "_status": "completed"}, "mention_user_id": "42"}),
        "send_card": ((T, card), {"buttons": buttons}),
        "send_thinking": ((T, "working"), {}),
        "edit_text": ((T, "77", None, buttons), {}),
        "edit_thinking": ((handle, "still working"), {"footer": "50%"}),
        "strip_button_rows": ((T, "77", "choice:"), {}),
        "delete_message": ((T, "77"), {}),
        "send_file": ((T, str(photo), "photo.png"), {"caption": "look"}),
        "send_files": ((T, [str(photo), str(photo)]), {}),
        "send_page": ((T, PageSpec("Low tide", "tides.html", 9, file_store.Kept("c" * 32, "page"), scripts=True,
                                   picture_path=str(photo))), {}),
        "close_conversation": ((T,), {"skip_mention": True}),
    }
    check(set(calls) == set(recording._DESCRIBE), "every recorded call is tested here")
    results = {}
    with running() as log:
        for name, (args, kwargs) in calls.items():
            results[name] = await getattr(messenger, name)(*args, **kwargs)
    by_name = dict(zip(calls, log.events))
    check(kinds(log.events) == ["message", "result", "card", "progress", "edit", "progress",
                                "buttons_removed", "delete", "file", "file", "file", "closed"],
          "one event per call", kinds(log.events))
    check(inner.names() == [n for n in calls for _ in range(2 if n == "send_files" else 1)],
          "every call reaches the messenger once")
    check(results["send_text"] == "5001" and isinstance(results["send_thinking"], MessageHandle)
          and len(results["send_files"]) == 2 and results["delete_message"] is None,
          "return values pass through", results)
    check(all(e["thread_id"] == T and e["actor"] == "bot" for e in log.events), "all in the thread, all by the bot")
    e = by_name["send_text"]
    check(e["body"] == "hello" and e["message_id"] == "5001" and e["data"] == {
        "buttons": [[{"label": "Merge", "data": "merge:t-1"}]], "silent": True}, "a text, its buttons and flags", e)
    e = by_name["send_result"]
    check(e["data"] == {"meta": {"Cost": "$1"}, "mention": True}, "a result, without the rendering keys", e)
    e = by_name["send_card"]
    check(e["body"] == "what changed" and e["data"]["title"] == "Done" and e["data"]["footer"] == "3m"
          and e["data"]["fields"][0][:2] == ["Open", "nothing"] and e["data"]["image"] == "photo.png",
          "a card, field by field", e)
    check(by_name["send_thinking"]["data"]["state"] == "started"
          and by_name["send_thinking"]["message_id"] == results["send_thinking"].get("message_id"),
          "the first progress card")
    e = by_name["edit_text"]
    check(e["message_id"] == "77" and e["data"]["text_unchanged"] is True, "a buttons-only edit says so", e)
    check(by_name["delete_message"]["message_id"] == "77", "a deletion points at its message")
    e = by_name["send_file"]
    check(e["body"] == "look" and e["data"]["files"] == [{"name": "photo.png", "size": 5}],
          "a file by name and size", e)
    check(str(TMP) not in json.dumps(log.events), "and never by its local path")
    check(ids_of(by_name["send_files"]) == results["send_files"], "several files keep all their ids")
    e = by_name["send_page"]
    check(e["body"] == "" and e["data"]["files"] == [
        {"name": "photo.png", "size": 5}, {"name": "tides.html", "size": 9, "title": "Low tide", "scripts": True}]
        and e["data"]["copies"][-1] == {"at": 1, "id": "c" * 32, "kind": "page"},
        "a page behind its picture, with its own copy", e)

    print("a send that fails")
    boom = RuntimeError("Discord is down")

    async def fail(*_a, **_kw):
        raise boom

    async def cancelled(*_a, **_kw):
        raise asyncio.CancelledError

    with running() as log:
        for name, (args, kwargs) in calls.items():
            with patched(inner, **{name: fail}):
                try:
                    await getattr(messenger, name)(*args, **kwargs)
                    check(False, f"{name}: the error comes through")
                except RuntimeError as e:
                    check(e is boom, f"{name}: the same error comes through")
        with patched(inner, send_text=cancelled):
            with contextlib.suppress(asyncio.CancelledError):
                await messenger.send_text(T, "cut off")
        with patched(inner, send_text=AsyncMock(return_value="")):
            check(await messenger.send_text(T, "lost") == "", "an empty id is handed back as it came")
        with patched(inner, send_files=AsyncMock(return_value=[])):
            await messenger.send_files(T, [str(photo)])
    check(len(log.events) == len(calls) + 3 and all(e["data"]["delivered"] is False for e in log.events),
          "each one is logged as not delivered", log.events)
    check(log.events[0]["data"]["error"] == "RuntimeError" and log.events[0]["body"] == "hello",
          "with its text and the kind of error")

    print("what it must not get in the way of")
    check(messenger.chunk_message("abc") == ["abc"] and messenger.platform_name == "discord"
          and messenger.format_mention("1") == "<@1>", "other calls and attributes pass through")
    bare = RecordingMessenger(SimpleNamespace(send_text=inner.send_text))
    for name in ("send_card", "delete_message", "strip_button_rows", "shows_buttons",
                 "find_channel_for_session", "owner_messages"):
        check(not hasattr(bare, name) and getattr(bare, name, None) is None, f"no {name} inside: none outside")
    real = DiscordMessenger(bot=MagicMock())
    outside = RecordingMessenger(real)
    for name, wanted in recording._SIGNATURES.items():
        has = inspect.signature(getattr(DiscordMessenger, name))
        check(list(has.parameters) == list(wanted.parameters), f"{name}: takes what the protocol says",
              (str(has), str(wanted)))
    names = {n for n in dir(real) if not n.startswith("__")}
    check(all(hasattr(outside, n) for n in names), "everything the Discord messenger has is there")
    check(isinstance(object.__new__(RecordingMessenger), RecordingMessenger)
          and not hasattr(object.__new__(RecordingMessenger), "anything"), "half-built, it does not recurse")

    inner = FakeMessenger()
    messenger = RecordingMessenger(inner)
    await messenger.send_text(T, "not running")
    check(inner.names() == ["send_text"], "with the log off it only passes through")
    with running() as log:
        lobby = _AutoDeleteMessenger(messenger, T, ttl=0)
        await lobby.send_text(T, "short lived")
        await lobby.send_result(T, "answer")
        await drain()
        with patched(recording, _DESCRIBE={**recording._DESCRIBE, "send_text": lambda a: 1 / 0}):
            check(await messenger.send_text(T, "unreadable") is not None, "a call it cannot describe is still sent")
    check(kinds(log.events) == ["message", "result", "delete"], "the auto-deleting messenger works on top",
          kinds(log.events))

    print("covered")
    with running() as log:
        gate = asyncio.Event()

        async def later():
            await gate.wait()
            await messenger.send_text(T, "from a task that outlived the block")

        with event_log.covered():
            await messenger.send_text(T, "a piece")
            task = asyncio.create_task(later())
            with event_log.covered():
                await messenger.send_text(T, "a piece of a piece")
            await messenger.send_text(T, "another piece")
            event_log.record("result", T, "the whole")
        gate.set()
        await task
        await messenger.send_text(T, "after")
        with contextlib.suppress(ValueError), event_log.covered():
            raise ValueError
        await messenger.send_text(T, "after an error")
    check([e["body"] for e in log.events] == ["the whole", "from a task that outlived the block", "after",
                                              "after an error"],
          "pieces are left out, everything else is not", [e["body"] for e in log.events])


# --- 5. Whole results ------------------------------------------------------

FINALIZE = "All done.\n\n```summary\nCOMMIT: abc1234 add a thing\nCHANGELOG:\n- a thing\nVERSION: none\n```"


async def test_results() -> None:
    print("a result is one event")
    long = "".join(f"line {i} of a long answer\n" for i in range(220))   # inline, several messages
    huge = "".join(f"line {i} of a huge answer\n" for i in range(4000))  # a preview card
    check(2000 < len(long) <= config.RESULT_INLINE_MAX < len(huge), "the texts reach the branches meant")
    cases = [
        ("failed", dict(status=InstanceStatus.FAILED, error="it broke"), "", "summary", "it broke", 1),
        ("failed with text", dict(status=InstanceStatus.FAILED, error="it broke"), "partial answer", "summary",
         "partial answer", 1),
        ("empty", dict(summary="nothing to say"), "", "summary", "nothing to say", 1),
        ("short", {}, "a short answer", "inline", "a short answer", 1),
        ("long", {}, long, "inline", long, 3),
        ("collapsed", {}, huge, "preview", huge, 1),
        ("finalize", dict(origin=InstanceOrigin.COMMIT), FINALIZE, "finalize", FINALIZE, 1),
    ]
    for name, fields, text, shape, body, pieces in cases:
        inner = FakeMessenger()
        ctx = new_ctx(inner, user_id="42")
        inst = new_inst(**fields)
        with running() as log:
            await lifecycle.send_result(ctx, inst, text)
        e = log.events[0] if log.events else {"data": {}, "body": "", "message_id": None}
        check(kinds(log.events) == ["result"], f"{name}: one event", kinds(log.events))
        check(e["body"].strip() == body.strip() and e["data"].get("shape") == shape, f"{name}: the whole text", e)
        check(len(inner.calls) >= pieces and ids_of(e) == inst.message_ids["discord"], f"{name}: every message id",
              (ids_of(e), inst.message_ids))
        check(e["instance_id"] == "q-1" and e["source"] == "user_message"
              and e["data"].get("status") == inst.status.value and e["data"].get("origin") == inst.origin.value
              and e["data"].get("buttons") and "delivered" not in e["data"], f"{name}: whose it is", e)

    print("a result that could not be posted")
    ctx = new_ctx(FakeMessenger("send_result"))
    with running() as log, log_lines("bot.engine.lifecycle"):
        await lifecycle.send_result(ctx, new_inst(), huge)
    check(kinds(log.events) == ["result"] and log.events[0]["body"].strip() == huge.strip(), "still one event, whole")
    check(log.events[0]["data"]["delivered"] is False and log.events[0]["data"]["fallback"] is True
          and log.events[0]["message_id"] == "5001", "marked as replaced by the short notice")
    ctx = new_ctx(FakeMessenger("send_result", "send_text"))
    with running() as log:
        await lifecycle.send_result(ctx, new_inst(), huge)
    check(kinds(log.events) == ["result"] and log.events[0]["data"]["delivered"] is False
          and log.events[0]["message_id"] is None, "nothing got out: one event, no message")

    print("what is never posted is never logged")
    ctx = new_ctx(source="wake")
    with running() as log:
        await lifecycle.send_result(ctx, new_inst(), "", result=RunResult(
            session_id="s", result_text="[TURN_COMPLETE]", is_error=False))
        with patched(lifecycle, _end_card_follows=lambda _i: True):
            await lifecycle.send_result(ctx, new_inst(origin=InstanceOrigin.COMMIT), FINALIZE)
    check(log.events == [], "a silent wake and a card left to the end card", kinds(log.events))

    print("expand, collapse, list, end card, peer answer")
    inner = FakeMessenger()
    ctx = new_ctx(inner)
    inst = new_inst(expand_msg_ids=["4001"], result_file=str(TMP / "result.md"))
    Path(inst.result_file).write_text(huge, encoding="utf-8")
    ctx.store.update_instance(inst)
    with running() as log:
        await callbacks._on_expand(ctx, inst, "4000")
        more = list(inst.expand_msg_ids)
        await callbacks._on_collapse(ctx, inst, "4000")
    check(kinds(log.events) == ["expand", "collapse"], "one event each", kinds(log.events))
    up, down = log.events
    check(up["body"] == down["body"] == "" and up["instance_id"] == down["instance_id"] == "q-1",
          "pointing at the result, not repeating it")
    check(ids_of(up) == ["4000", *more] and len(more) > 1 and up["data"]["removed"] == ["4001"]
          and down["data"]["removed"] == more, "with the messages that came and went", up)
    known, gone = reader.logged_ids(log.events)
    check(known == set(more) == gone - {"4001"}, "and neither one vouches for the answer's own message", (known, gone))
    check(reader.logged_ids([{**up, "data": {**up["data"], "in_place": False}}])[0] == {"4000", *more},
          "one posted afresh does")

    ctx = new_ctx(FakeMessenger(limit=200))
    for i in range(8):
        ctx.store.update_instance(new_inst(id=f"q-{i}", prompt="a listed prompt " * 5))
    with running() as log:
        await instance_cmds.on_list(ctx, "")
    lists = [e for e in log.events if e["kind"] == "list"]
    check(len(lists) == 1 and len(ids_of(lists[0])) > 1 and "q-7" in lists[0]["body"],
          "a long list is one event", kinds(log.events))

    card = recap.Card(spec=CardSpec(title="Done", description="shipped"), open_items=[], next_items=[], held=False)
    for refuse in ((), ("send_card",), ("send_card", "send_result")):
        ctx = new_ctx(FakeMessenger(*refuse))
        with running() as log:
            await recap._send(ctx, card, [], None)
        arrived = [e for e in log.events if e["data"].get("delivered") is not False]
        check(len(arrived) == 1 and len(log.events) == len(refuse) + 1,
              f"end card with {len(refuse)} refusal(s): one that arrived", kinds(log.events))

    await _loaded_history()
    await _peer_answer()


async def _loaded_history() -> None:
    old = [{"role": "user", "text": "an old question"}, {"role": "assistant", "text": "an old answer"}] * 2
    manager = SimpleNamespace(thread_to_project=lambda _t: None)
    fake = SimpleNamespace(find_session_file=lambda _s: TMP / "old.jsonl",
                           read_session_messages=lambda _f, _n: old)
    for fails_at, arrived in ((None, 4), (3, 2)):
        inner = FakeMessenger()
        send = inner.send_text

        async def send_text(*args, **kw):
            if fails_at and inner.n + 1 >= fails_at:
                raise RuntimeError("Discord is down")
            return await send(*args, **kw)

        inner.send_text = send_text
        with patched(forums, sessions_mod=fake), running() as log:
            await forums.ForumManager.populate_thread_history(
                manager, SimpleNamespace(id=THREAD), "sess-1", T, messenger=RecordingMessenger(inner))
        e = log.events[0]
        check(kinds(log.events) == ["history_loaded"] and e["body"] == "" and e["data"]["count"] == 4
              and len(ids_of(e)) == arrived, f"old turns loaded, {arrived} of 4: one event, no text", e)
        check((e["data"].get("delivered") is False) == bool(fails_at), "and it says whether all of them arrived", e)


async def _peer_answer() -> None:
    from bot import peer_confine, peer_record
    from bot.engine import peer_questions as pq

    store = new_store()
    store.add_repo("bot", str(ROOT))
    ctx = new_ctx(FakeMessenger(limit=100))
    ctx.store = store
    ctx.runner.check_spawn_allowed.return_value = None
    ctx.runner.active_instance_for_channel.return_value = None
    fake = SimpleNamespace(
        _store=store, _runner=ctx.runner, _forums=MagicMock(), messenger=ctx.messenger,
        _ctx=lambda *_a, **_kw: ctx, _family_has_guest=lambda _i: False, _cancel_sleep=MagicMock(),
        _after_turn=AsyncMock(), _is_owner=lambda _u: True)
    fake._forums.wake_repo_if_dormant = AsyncMock()
    fake._forums.thread_to_project.return_value = (
        SimpleNamespace(repo_name="bot"), SimpleNamespace(session_id="sess-1"))
    reply = "what the other machine said. " * 12

    async def fake_run(_ctx, inst, handle=None, silent=False):
        inst.status = InstanceStatus.COMPLETED
        inst.result_file = str(TMP / "peer.md")
        Path(inst.result_file).write_text(reply, encoding="utf-8")

    now = time.time()
    qid = pq.new_id()
    with (patched(lifecycle, run_instance=fake_run),
          patched(peer_confine, answer_file=lambda q: TMP / "answers" / f"{q}.txt"), running() as log):
        pq.record_asked(store, qid, T, "bot", "laptop", now)
        pq.on_answer_part(store, peer_record.parse_link(
            peer_record.encode_answer(qid, peer_record.ANSWERED, "an answer")[0]), now)
        await peer_turns.deliver_one(fake, store.peer_asked(qid))
    answers = [e for e in log.events if e["kind"] == "result"]
    check(len(answers) == 1 and answers[0]["body"].strip() == reply.strip() and len(ids_of(answers[0])) > 1,
          "a peer answer is one event", log.events)
    check(answers and answers[0]["actor"] == "peer" and answers[0]["data"]["untrusted"] is True,
          "by the peer, and marked untrusted", answers)


# --- 6. Progress -----------------------------------------------------------


class _Clock:
    """Stands in for asyncio inside lifecycle: an hour of heartbeats in no time."""

    class Stop(Exception):
        pass

    now = 0.0
    stop_at = 0.0

    def get_event_loop(self):
        return self

    def time(self):
        return self.now

    async def sleep(self, secs):
        self.now += secs
        if self.now > self.stop_at:
            raise self.Stop

    def create_task(self, coro):
        return asyncio.get_running_loop().create_task(coro)


async def test_progress() -> None:
    print("progress")
    inner = FakeMessenger()
    ctx = new_ctx(inner)
    inst = new_inst(status=InstanceStatus.RUNNING)
    clock = _Clock()
    with running() as log, patched(lifecycle, asyncio=clock):
        handle = await ctx.messenger.send_thinking(T, "starting")
        on_progress, on_stall, heartbeat, *_ = lifecycle.make_progress_callbacks(ctx, inst, handle, 1)
        clock.stop_at = 600
        with contextlib.suppress(_Clock.Stop):
            await heartbeat()
        for i in range(20):
            clock.now += 10
            await on_progress(f"step {i}")
        beats = inner.names().count("edit_thinking")
        await on_stall(inst.id)
        clock.now += 10
        await on_stall(inst.id)
        clock.now += 10
        await on_progress("moving again")
        await lifecycle.edit_progress(ctx.messenger, handle, "done (12m)", "finished", inst.id)
        await lifecycle.edit_interrupted_card(ctx, handle, inst.id)
    states = [e["data"]["state"] for e in log.events]
    check(beats > 25, "the card was edited many times", beats)
    check(states == ["started", "stalled", "recovered", "finished", "interrupted"],
          "only changes of state are logged", states)
    check({e["message_id"] for e in log.events} == {handle.get("message_id")}, "all on the same card")
    check([e["instance_id"] for e in log.events[1:]] == ["q-1"] * 4 and log.events[3]["body"] == "done (12m)",
          "with the run and the final text")

    with running() as log:
        await lifecycle.edit_interrupted_card(new_ctx(FakeMessenger("edit_thinking")), handle, "q-1")
    check(len(log.events) == 1 and log.events[0]["data"]["delivered"] is False,
          "an edit that fails is logged as such", log.events)


# --- 6b. Edits that fail ---------------------------------------------------


class FakeHTTP(SimpleNamespace):
    status = 500
    reason = "x"


def discord_messenger(*, message=None, channel="there", fetch_error=None) -> DiscordMessenger:
    """The real adapter on a stand-in for Discord."""
    if channel == "there":
        channel = SimpleNamespace(
            id=THREAD, fetch_message=AsyncMock(return_value=message, side_effect=fetch_error))
    bot = MagicMock()
    bot.get_channel = lambda _id: channel
    bot.fetch_channel = AsyncMock(side_effect=discord.NotFound(FakeHTTP(), "gone"))
    return DiscordMessenger(bot=bot)


def posted_message(error=None, custom_id="choice:1") -> SimpleNamespace:
    button = discord.ui.Button(label="x", custom_id=custom_id)
    row = discord.ui.View(timeout=None).add_item(button).to_components()[0]
    return SimpleNamespace(
        embeds=[], components=[discord.components._component_factory(row)],
        edit=AsyncMock(side_effect=error), delete=AsyncMock(side_effect=error))


async def test_edit_results() -> None:
    print("an edit says whether it worked")
    refused = discord.HTTPException(FakeHTTP(), "refused")
    gone = discord.NotFound(FakeHTTP(), "gone")
    handle = MessageHandle(platform="discord", _data={"message_id": "77", "channel_id": T})
    calls = {
        "edit_text": (T, "77", "x"),
        "edit_thinking": (handle, "x"),
        "strip_button_rows": (T, "77", "choice:"),
        "delete_message": (T, "77"),
    }
    for name, args in calls.items():
        async def go(**kw):
            return await getattr(discord_messenger(**kw), name)(*args)

        check(await go(message=posted_message()) is True, f"{name}: True when Discord took it")
        check(await go(message=posted_message(refused)) is False, f"{name}: False when Discord refused")
        check(await go(channel=None) is False, f"{name}: False with no channel")
        check(await go(fetch_error=refused) is False, f"{name}: False when the message cannot be fetched")
        check(await go(fetch_error=gone) is (name == "delete_message"),
              f"{name}: a message that is already gone")
    check(await discord_messenger().edit_text(T, None, "x") is False, "no message id: not edited")
    check(await discord_messenger().edit_thinking(MessageHandle(platform="discord", _data={}), "x") is False,
          "an empty handle: not edited")
    other = posted_message(custom_id="merge:1")
    check(await discord_messenger(message=other).strip_button_rows(T, "77", "choice:") is True
          and not other.edit.called, "no such row: nothing to do is not a failure")

    async def close(thread):
        messenger = discord_messenger(channel=thread)
        messenger._bot._forums.post_archive_entry = AsyncMock()
        return await messenger.close_conversation(T, skip_mention=True)

    for archived, error, wanted, label in (
            (False, None, True, "closed"), (True, None, True, "already closed"),
            (False, refused, False, "refused")):
        thread = FakeThread()
        thread.archived = archived
        with patched(FakeThread, edit=AsyncMock(side_effect=error)):
            check(await close(thread) is wanted, f"close_conversation: {label}")
    check(await close(None) is False and await close(SimpleNamespace(id=THREAD)) is False,
          "close_conversation: no thread to close")

    print("and the log records it")
    calls["close_conversation"] = (T,)
    for result, failed in ((False, True), (None, False), (True, False)):
        inner = FakeMessenger()
        with patched(inner, **{n: AsyncMock(return_value=result) for n in calls}), running() as log:
            for name, args in calls.items():
                back = await getattr(RecordingMessenger(inner), name)(*args)
                check(back is result, f"{name}: {result} is handed back as it came")
        said = [e["data"].get("delivered", "absent") for e in log.events]
        check(said == [False if failed else "absent"] * 5,
              f"{result}: {'every one logged as failed' if failed else 'nothing said about delivery'}", log.events)

    print("so do the places that log an edit themselves")
    for result in (False, True):
        inner = FakeMessenger()
        inner.edit_text = AsyncMock(return_value=result)
        inner.edit_thinking = AsyncMock(return_value=result)
        ctx = new_ctx(inner)
        inst = new_inst()
        ctx.store.get_instance = lambda _id: inst
        ctx.runner.kill_and_wait = AsyncMock(return_value=KillOutcome.FINALIZED)
        folder = Path(tempfile.mkdtemp(dir=TMP))
        inst.result_file = str(folder / "r.md")
        Path(inst.result_file).write_text("the whole answer")
        with running() as log:
            await callbacks._on_expand(ctx, inst, "77")
            await callbacks._on_collapse(ctx, inst, "77")
            await lifecycle.edit_progress(ctx.messenger, handle, "done", "finished", "q-1")
            await instance_cmds.perform_kill(ctx, inst, "77")
        said = [(e["kind"], e["data"].get("delivered", "absent")) for e in log.events]
        want = "absent" if result else False
        check([s for _, s in said] == [want] * 4 and inner.edit_text.await_count == 3,
              f"Expand, Collapse, the progress card and Kill, edit {'worked' if result else 'failed'}", said)
        check(all(("unchanged" in e["data"]) is not result for e in log.events),
              "and it says whether that was the edit", log.events)

    print("Expand is several messages, and each can fail")
    inner = FakeMessenger()
    inner.edit_text = AsyncMock(return_value=True)
    inner.send_text = AsyncMock(return_value="")
    inner.delete_message = AsyncMock(side_effect=[True, False, refused])
    ctx, inst = new_ctx(inner), new_inst(expand_msg_ids=["1", "2", "3"])
    inst.result_file = str(TMP / "long.md")
    Path(inst.result_file).write_text("a line of the answer\n" * 1000)
    with running() as log:
        await callbacks._on_expand(ctx, inst, "77")
    data = log.events[0]["data"]
    check(inner.send_text.await_count > 0 and data["delivered"] is False and "unchanged" not in data,
          "an extra message that did not arrive is not a failed edit", data)
    check(data["removed"] == ["1"] and inst.expand_msg_ids == [],
          "only what was really deleted counts as removed, and the instance forgets all three as before", data)


# --- 7. Secrets ------------------------------------------------------------


async def test_secrets() -> None:
    print("a key never reaches the file")
    reset_vault()
    marker = "plain words that must be there"
    messenger = RecordingMessenger(FakeMessenger())
    path = TMP / f"{KEY}.txt"
    path.write_text("x")
    with running() as log:
        await messenger.send_text(T, f"{marker} {KEY}", [[ButtonSpec(f"Use {KEY}", f"use:{KEY}")]])
        await messenger.send_card(T, CardSpec(
            title=f"t {KEY}", description=f"d {KEY}", fields=[(f"n {KEY}", f"v {KEY}", False)], footer=f"f {KEY}"))
        await messenger.send_result(T, "x", metadata={f"k {KEY}": f"v {KEY}"})
        await messenger.send_file(T, str(path), path.name, caption=f"c {KEY}")
        await lifecycle.send_result(new_ctx(), new_inst(status=InstanceStatus.FAILED, error=f"e {KEY}"), "")
        interactions._record_tap(SimpleNamespace(
            data={"custom_id": f"x:{KEY}"}, message=None, channel_id=THREAD), OWNER, label=f"l {KEY}")
        ctx = new_ctx()
        recording.record_inbound(ctx, f"typed {KEY}", actor="owner", data={"attachments": [f"{KEY}.txt"]})
        vault.add("a stored value of no known shape", "STORED", "bot")
        event_log.record("message", T, "it is a stored value of no known shape")
        wait_for(log.path, 8)
        live = raw_bytes(log.path)
    check(len(log.events) == 8, "all of it is logged", kinds(log.events))
    check(marker.encode() in live, "the search sees what is in the files")
    for raw, label in ((live, "running"), (raw_bytes(log.path), "stopped")):
        check(KEY.encode() not in raw and KEY[8:40].encode() not in raw, f"no key in any of the files, {label}")
        check(b"stored value of no known shape" not in raw, f"no value from the vault, {label}")
    reset_vault()


# --- 8. What people send ---------------------------------------------------


class FakeThread(discord.Thread):
    def __init__(self, id=THREAD, parent=None):  # noqa: A002
        self.id = id
        self.name = "a thread"
        self.parent_id = 50
        self._parent = parent

    @property
    def parent(self):
        return self._parent

    async def send(self, *_a, **_kw):
        return None

    async def edit(self, **_kw):
        return None


class FakeAtt:
    content_type = ""

    def __init__(self, id, filename, body=b"x"):  # noqa: A002
        self.id, self.filename, self.body, self.size = id, filename, body, len(body)

    async def read(self):
        return self.body


def new_message(content="", *files, mapped=True, webhook_id=None):
    forum = discord.ForumChannel.__new__(discord.ForumChannel)
    forum.id = 50
    channel = FakeThread(parent=forum) if mapped else SimpleNamespace(
        id=THREAD, name="somewhere", send=AsyncMock())
    return SimpleNamespace(
        id=7, content=content, channel=channel, attachments=list(files), delete=AsyncMock(),
        author=SimpleNamespace(id=1, display_name="owner", bot=False), webhook_id=webhook_id, guild=None,
        flags=SimpleNamespace(value=0), type=None, embeds=[])


class FakeForums:
    def __init__(self) -> None:
        self.info = ThreadInfo(thread_id=T, session_id="sess-1", _title_generated=True)
        self.project = SimpleNamespace(repo_name="myrepo", control_thread_id=None, threads={T: self.info})
        self.forum_projects = {"myrepo": self.project}
        self.archive_channel_ids: set[int] = set()
        self.user_control_thread_ids: set[str] = set()
        self.current_message_gone: set[str] = set()
        self.wake_repo_if_dormant = AsyncMock()
        self.get_or_create_session_thread = AsyncMock(
            return_value=SimpleNamespace(id=THREAD, name="t", add_user=AsyncMock(), jump_url="u", mention="m"))

    def thread_to_project(self, tid):
        return (self.project, self.info) if str(tid) == T else None

    def attach_session_callbacks(self, *_a):
        pass

    def persist_ctx_settings(self, _ctx):
        pass

    def save_forum_map(self, *, persist=True):
        pass

    def get_latest_summary(self, _tid):
        return None


def new_bot() -> ClaudeBot:
    """The real bot's routing on stand-ins for Discord, the store and the runner."""
    bot = ClaudeBot.__new__(ClaudeBot)
    bot._connection = SimpleNamespace(user=SimpleNamespace(id=999))
    bot._store = new_store()
    bot._runner = MagicMock()
    bot._forums = FakeForums()
    bot._messenger = RecordingMessenger(FakeMessenger())
    bot._discord_user_id = 1
    bot._voice_enabled = True
    bot._lobby_channel_id = 9
    bot._pending_refs = {}
    bot._save_pending_refs = lambda: None
    bot._schedule_pending_image_sweep = lambda: None
    bot._name_editing = set()
    for name in ("_cancel_sleep",):
        setattr(bot, name, lambda *_a, **_kw: None)
    for name in ("_clear_thread_sleeping", "_set_thread_active_tag", "_refresh_dashboard",
                 "_after_turn", "_generate_smart_title", "_send_redirect"):
        setattr(bot, name, AsyncMock())
    bot._check_access = lambda *_a, **_kw: OWNER
    bot._in_scope = lambda *_a: True
    return bot


@contextlib.contextmanager
def sessions():
    """What reaches a session, instead of running one."""
    prompts: list[str] = []

    async def fake_run(_ctx, text, **_kw):
        prompts.append(text)

    async def no_tweets(text):
        return text

    with (patched(query, _run_query=fake_run), patched(inbound, enrich_with_tweets=no_tweets),
          patched(bot_mod.memes, handle=AsyncMock(return_value=False))):
        yield prompts


async def route(bot, message, access=OWNER, door=None, **patches) -> tuple[list[dict], list[str]]:
    """Send one screened message through the bot: (inbound events, prompts)."""
    with sessions() as prompts, running() as log, patched(inbound, **patches):
        await bot._route_screened(message, access, door or secret_door.DoorResult(text=None))
        await drain()
    return [e for e in log.events if e["kind"] == "inbound"], prompts


async def test_inbound() -> None:
    print("the owner's event holds only their words")
    typed = "please look at this"

    def is_theirs(events, body, label, **data):
        check(len(events) == 1, f"{label}: one event", events)
        e = events[0] if events else {}
        check(e.get("actor") == "owner" and e.get("source") == "user_message" and e.get("message_id") == "7"
              and e.get("thread_id") == T, f"{label}: by the owner, on their message", e)
        check(e.get("body") == body, f"{label}: their words and nothing else", e.get("body"))
        check(e.get("data") == data, f"{label}: the rest is in the data", e.get("data"))
        check(str(TMP) not in json.dumps(e), f"{label}: no local path")

    for mapped in (True, False):
        events, prompts = await route(new_bot(), new_message(f"  {typed}  ", mapped=mapped))
        is_theirs(events, typed, "typed" if mapped else "typed in an unmapped channel")
        check(prompts == [typed], "the session gets it", prompts)

    ref = "[Context from another thread]\nsomeone else's words"
    bot = new_bot()
    bot._pending_refs[T] = (ref, time.time())
    events, prompts = await route(bot, new_message(typed))
    is_theirs(events, typed, "with a /ref", ref=True)
    check(prompts == [f"{ref}\n\n{typed}"], "the session still gets the /ref block", prompts)
    bot._pending_refs[T] = (ref, time.time() - 10 * 86400)
    events, prompts = await route(bot, new_message(typed))
    is_theirs(events, typed, "with a /ref that expired")

    contents = "line one of the file\nline two"
    fence = re.compile(r"ATTACHED-[0-9a-f]+")  # random for every file
    events, prompts = await route(new_bot(), new_message(typed, FakeAtt(1, "notes.txt", contents.encode())))
    is_theirs(events, typed, "with a text file", attachments=["notes.txt"])
    check(len(prompts) == 1 and fence.sub("", prompts[0]) == fence.sub(
        "", _append_attachment_text(typed, "notes.txt", contents)), "the session still gets the file", prompts)

    def saved() -> str:
        return str(max(config.PENDING_IMAGES_DIR.iterdir(), key=lambda p: p.stat().st_mtime_ns))

    events, prompts = await route(new_bot(), new_message(typed, FakeAtt(1, "shot.png")))
    is_theirs(events, typed, "with a screenshot", attachments=["shot.png"])
    check(prompts == [f"{typed}\n\n[Image: shot.png saved at `{saved()}`]"], "the session still gets its path", prompts)
    events, prompts = await route(new_bot(), new_message("", FakeAtt(1, "shot.png")))
    is_theirs(events, "", "a screenshot alone", attachments=["shot.png"])
    check(prompts == [f"Analyze this screenshot at `{saved()}`. Describe what you see."],
          "the session still gets the bot's line", prompts)

    link = "what do you think of https://x.com/a/status/1"

    async def tweets(text):
        return f"{text}\n\n[Tweet by @a] the tweet's own words"

    events, prompts = await route_with_tweets(new_bot(), new_message(link), tweets)
    is_theirs(events, link, "with a tweet link")
    check(prompts == [f"{link}\n\n[Tweet by @a] the tweet's own words"], "the session still gets the tweet", prompts)

    async def heard(_bytes, filename=None):
        return " what I said out loud "

    with patched(audio, transcribe=heard):
        events, prompts = await route(new_bot(), new_message(typed, FakeAtt(1, "note.ogg")))
        is_theirs(events, f"{typed}\n\nwhat I said out loud", "a voice note with a caption",
                  attachments=["note.ogg"], voice=True)
        check(prompts == [f"{typed}\n\n[Voice message] what I said out loud"], "the session gets both", prompts)
        events, _ = await route(new_bot(), new_message("", FakeAtt(1, "note.ogg")))
        is_theirs(events, "what I said out loud", "a voice note alone", attachments=["note.ogg"], voice=True)

    async def heard_key(_bytes, filename=None):
        return f"the key is {KEY}"

    raw: list[str] = []
    with patched(audio, transcribe=heard_key), captured(raw):
        events, prompts = await route(new_bot(), new_message("", FakeAtt(1, "note.ogg")))
    check(len(events) == 1 and events[0]["body"] == REMOVED, "a voice note the door removed is logged as removed", events)
    check(raw and not any(KEY in r for r in raw), "and its words were never queued")

    # The real door on a real .env: its account of the file is not their words.
    for words in (typed, ""):
        reset_vault()
        message = new_message(words, FakeAtt(1, ".env", f"STRIPE_KEY={KEY}\nPORT=80\n".encode()))
        with sessions() as prompts, running() as log, captured(raw := []):
            await new_bot().on_message(message)
            await drain()
        events = [e for e in log.events if e["kind"] == "inbound"]
        label = "a .env with a line" if words else "a .env alone"
        summary = events[0]["data"].get("env_summary", "") if events else ""
        is_theirs(events, words, label, attachments=[".env"], env_summary=summary)
        check("STRIPE_KEY" in summary and prompts == ["\n\n".join(filter(None, [words, summary]))],
              f"{label}: the session still gets the door's account of it", (summary, prompts))
        check(raw and not any(KEY in r for r in raw), f"{label}: and no value was queued")
    reset_vault()

    events, _ = await route(new_bot(), new_message(typed, FakeAtt(1, "gone.txt")),
                            door=secret_door.DoorResult(text=typed, consumed={1}))
    is_theirs(events, typed, "a file the door could not read", attachments=["gone.txt"])

    events, _ = await route(new_bot(), new_message(typed), access=GUEST)
    check(len(events) == 1 and events[0]["actor"] == "guest", "a guest is a guest", events)
    events, _ = await route(new_bot(), new_message(typed, webhook_id=5))
    is_theirs(events, typed, "the armed test webhook", test_webhook=True)

    def broken(*_a, **_kw):
        raise RuntimeError("the recorder broke")

    events, prompts = await route(new_bot(), new_message(typed), record_inbound=broken)
    check(prompts == [typed], "a recorder that breaks does not cost the message", prompts)
    check(len(events) == 1 and events[0]["actor"] == "system" and events[0]["data"]["unattributed"] is True,
          "and the prompt is still logged, not as the owner's words", events)
    events, prompts = await route(new_bot(), new_message(""))
    check(events == [] and prompts == [], "an empty message starts nothing and logs nothing")


async def route_with_tweets(bot, message, tweets):
    with sessions() as prompts, running() as log, patched(inbound, enrich_with_tweets=tweets):
        await bot._route_screened(message, OWNER, secret_door.DoorResult(text=None))
        await drain()
    return [e for e in log.events if e["kind"] == "inbound"], prompts


@contextlib.contextmanager
def captured(into: list[str]):
    """Everything handed to the queue, as it was before any redaction."""
    put = event_log._Writer.put

    def spy(self, event):
        into.append(repr(event))
        put(self, event)

    with patched(event_log._Writer, put=spy):
        yield


async def test_door() -> None:
    print("text the door holds is never queued")
    reset_vault()
    bot = new_bot()
    raw: list[str] = []
    with sessions() as prompts, running() as log, captured(raw):
        await bot.on_message(new_message(f"what is {UNSURE} for"))
        await drain()
        check(len(secret_door._holds) == 1 and prompts == [], "the door asks first")
        check(raw and not any(UNSURE in r for r in raw), "only the question was queued", raw)
        check(not any("inbound" in r for r in raw), "and nothing as the owner's words yet")
        await secret_door.resolve_hold(bot, next(iter(secret_door._holds)), "yes")
        await drain()
        check(not any(UNSURE in r for r in raw), "nor is it after the answer")
    events = [e for e in log.events if e["kind"] == "inbound"]
    check(len(prompts) == 1 and len(events) == 1 and events[0]["body"] == prompts[0]
          and events[0]["actor"] == "owner", "what the session got is what was logged", (events, prompts))

    raw.clear()
    with sessions() as prompts, running() as log, captured(raw):
        await bot.on_message(new_message(f"use {KEY} for this"))
        await drain()
    check(len(prompts) == 1 and raw and not any(KEY in r for r in raw), "a certain key is gone before the queue")
    reset_vault()


async def test_held_voice() -> None:
    print("a voice note the door asks about")
    typed, heard = "for the login page", "my password is Hunter42 exclamation mark"
    transcribe = AsyncMock(return_value=heard)
    for answer, spoken in (("no", heard), ("yes", REMOVED)):
        reset_vault()
        bot = new_bot()
        raw: list[str] = []
        transcribe.reset_mock()
        with sessions() as prompts, running() as log, captured(raw), patched(audio, transcribe=transcribe):
            await bot.on_message(new_message(typed, FakeAtt(1, "note.ogg")))
            await drain()
            check(len(secret_door._holds) == 1 and prompts == [], f"{answer}: the door asks first")
            check(raw and not any("Hunter" in r or "inbound" in r for r in raw),
                  f"{answer}: only the question was queued, and nothing as the owner's words yet", raw)
            await secret_door.resolve_hold(bot, next(iter(secret_door._holds)), answer)
            await drain()
        events = [e for e in log.events if e["kind"] == "inbound"]
        check(len(events) == 1 and events[0]["body"] == f"{typed}\n\n{spoken}" and events[0]["actor"] == "owner"
              and events[0]["data"].get("voice") is True, f"{answer}: then one event, marked as voice", events)
        check(prompts == [f"{typed}\n\n[Voice message] {spoken}"] and transcribe.await_count == 1,
              f"{answer}: one turn, transcribed once", prompts)
        if answer == "yes":
            check(not any("Hunter" in r for r in raw), "yes: the words were never queued", raw)
    reset_vault()


async def test_sources() -> None:
    print("who started a turn")
    typed = "please do this"

    bot = new_bot()
    held: list[dict] = []

    async def gate(_ctx, entry_extras=None, label=""):
        held.append(entry_extras)
        return True

    bot._offer_gate = gate
    with sessions() as prompts, running() as log, patched(inbound, enrich_with_tweets=add_tweet):
        await bot.on_message(new_message(typed))
        await drain()
        check(prompts == [] and len(held) == 1, "the usage gate holds the prompt")
        await bot._replay_to_thread(T, held[0]["prompt"])
    first, second = [e for e in log.events if e["kind"] == "inbound"]
    check((first["actor"], first["body"]) == ("owner", typed), "gated: the owner's words, once", first)
    check((second["actor"], second["source"]) == ("system", "replay") and second["data"] == {"prompt": True}
          and second["body"] == prompts[0] == f"{typed}{TWEET}", "replayed: the composed prompt, by the system", second)

    for source in ("wake", "callback_resume", "secret_allow", "parent_reply"):
        with sessions() as prompts, running() as log:
            await new_bot()._replay_to_thread(T, "carry on", source=source)
        check(len(log.events) == 1 and log.events[0]["actor"] == "system" and log.events[0]["source"] == source
              and prompts == ["carry on"], f"{source}: one event, by the system", log.events)

    with sessions(), running() as log:
        await query.on_text(new_ctx(source="peer"), "from over there")
        await query.on_text(new_ctx(source="user_message"), "a caller that forgot")
        await query.on_text(new_ctx(), "   ")
    peer, forgot = log.events
    check(peer["actor"] == "peer" and peer["data"]["untrusted"] is True, "text from the other machine is untrusted")
    check(forgot["actor"] == "system" and forgot["data"]["unattributed"] is True,
          "a caller that forgot: logged, and not as the owner", forgot)

    for access, actor in ((OWNER, "owner"), (GUEST, "guest")):
        bot = new_bot()
        with sessions() as prompts, running() as log:
            modal = modals.QuickTaskModal(bot, "myrepo", access)
            modal.prompt_input._value = typed
            await modal.on_submit(new_tap(custom_id="quick"))
            await drain()
        events = [e for e in log.events if e["kind"] == "inbound"]
        check(len(events) == 1 and (events[0]["actor"], events[0]["source"], events[0]["body"])
              == (actor, "quick_task", typed) and prompts == [typed], f"Quick Task: typed by the {actor}", events)

    print("taps")
    bot = new_bot()
    ctx = bot._ctx(T)
    with patched(interactions, _strip_choice_row=AsyncMock()), sessions() as prompts, running() as log:
        choices.open_offer(ctx, new_inst(), ["Keep it", "Rename it"], "900")
        await interactions.handle(bot, new_tap(custom_id="choice:q-1:1"))
        await interactions.handle(bot, new_tap(custom_id="choice:q-1:1"))
        await drain()
    taps = [e for e in log.events if e["kind"] in ("tap", "inbound")]
    check(kinds(taps) == ["tap", "tap"] and len(prompts) == 1, "a choice tap is one event and one turn", taps)
    check(taps[0]["actor"] == "owner" and taps[0]["body"] == "" and taps[0]["message_id"] == "900"
          and taps[0]["data"] == {"callback": "choice:q-1:1", "label": "Rename it"}, "with the label it carried", taps[0])
    check(taps[1]["data"].get("stale") is True, "a second tap is marked stale")

    row = SimpleNamespace(children=[SimpleNamespace(custom_id="nothing:1", label="Do nothing")])
    with sessions(), running() as log:
        await interactions.handle(bot, new_tap(custom_id="nothing:1", rows=[row]))
        bot._check_access = lambda *_a, **_kw: AccessResult(allowed=False, is_owner=False)
        await interactions.handle(bot, new_tap(custom_id="nothing:1", rows=[row]))
        await drain()
    taps = [e for e in log.events if e["kind"] == "tap"]
    check(len(taps) == 1 and taps[0]["data"] == {"callback": "nothing:1", "label": "Do nothing"},
          "any other button with its label, and nobody without access", taps)


TWEET = "\n\n[Tweet by @a] not the owner's words"


async def add_tweet(text):
    return text + TWEET


def new_tap(*, custom_id: str, rows=()) -> SimpleNamespace:
    return SimpleNamespace(
        type=discord.InteractionType.component, data={"custom_id": custom_id}, channel_id=THREAD,
        guild=None, user=SimpleNamespace(id=1, display_name="owner"),
        message=SimpleNamespace(id=900, components=list(rows), edit=AsyncMock(), content="", embeds=[]),
        response=SimpleNamespace(defer=AsyncMock(), send_message=AsyncMock(), is_done=lambda: True),
        followup=SimpleNamespace(send=AsyncMock()), channel=SimpleNamespace(id=THREAD, name="t", send=AsyncMock()))


async def test_direct_lines() -> None:
    """Lines posted on the channel itself, past the messenger."""
    print("lines that skip the messenger")

    def new_thread(send) -> FakeThread:
        thread = FakeThread()
        thread.send = send
        return thread

    async def picked(send):
        bot = new_bot()
        tap = new_tap(custom_id="choice:q-1:1")
        tap.channel.send = send
        with patched(interactions, _strip_choice_row=AsyncMock()), sessions() as prompts:
            choices.open_offer(bot._ctx(T), new_inst(), ["Keep it", "Rename it"], "900")
            await interactions.handle(bot, tap)
            await drain()
        return len(prompts) == 1

    async def attachment_notice(send):
        message = new_message("look", FakeAtt(1, "tool.exe", b"x"))
        message.channel.send = send
        with sessions() as prompts:
            await new_bot()._route_screened(message, OWNER, secret_door.DoorResult(text="look"))
            await drain()
        return prompts == ["look"]

    async def unscreened(send):
        message = new_message("hello")
        message.channel.send = send
        with sessions() as prompts, patched(secret_door, screen_message=AsyncMock(side_effect=RuntimeError("bug"))):
            await new_bot().on_message(message)
        return prompts == []

    async def dropped_retry(send):
        inst = new_inst(cooldown_channel_id=T, cooldown_retry_at="soon")
        client = SimpleNamespace(get_channel=lambda _cid: new_thread(send))
        await app._drop_cooldown_retry(new_store(), inst, client)
        return inst.cooldown_retry_at is None

    async def unhidden(send):
        manager = forums.ForumManager.__new__(forums.ForumManager)
        manager._store = MagicMock()
        manager._client = SimpleNamespace(get_channel=lambda _cid: new_thread(send))
        manager.unhide_repo_forum = AsyncMock()
        return await manager.wake_repo_if_dormant("myrepo", T)

    async def archived(send):
        # As the bot calls it, inside the recorded close.
        thread = new_thread(send)
        thread.archived, thread.edit = False, AsyncMock()
        adapter = DiscordMessenger.__new__(DiscordMessenger)
        info = SimpleNamespace(user_ids={"1"})
        adapter._bot = SimpleNamespace(user=None, _forums=SimpleNamespace(
            thread_to_project=lambda _cid: (None, info), post_archive_entry=AsyncMock()))
        adapter._resolve_channel = AsyncMock(return_value=thread)
        with patched(asyncio, sleep=AsyncMock()):
            return await RecordingMessenger(adapter).close_conversation(T)

    cases = [
        (picked, "owner picked: **Rename it**", {"silent": True, "repeats": "tap"}),
        (attachment_notice, "tool.exe", {}),
        (unscreened, "couldn't screen that message", {}),
        (dropped_retry, "I skipped it to save usage", {"silent": True}),
        (unhidden, "`myrepo` was hidden", {}),
        (archived, "Thread archived. <@1>", {}),
    ]
    for case, words, data in cases:
        name = case.__name__
        send = AsyncMock(return_value=SimpleNamespace(id=4242))
        with running() as log:
            ok = await case(send)
        lines = [e for e in log.events if e["kind"] == "message"]
        check(ok and send.await_count == 1 and len(lines) == 1, f"{name}: one line sent, one event", log.events)
        line = lines[0] if lines else {}
        check(line.get("message_id") == "4242" and line.get("thread_id") == T and line.get("actor") == "bot"
              and words in line.get("body", "") and line.get("body") == send.await_args.args[0]
              and line.get("data") == data, f"{name}: the text as sent, with its message id", line)
        if case is picked:
            check([k for k in kinds(log.events) if k in ("tap", "message")] == ["tap", "message"],
                  "picked: after the tap that caused it", kinds(log.events))
        for label, send in (("a send that fails", AsyncMock(side_effect=RuntimeError("discord down"))),
                            ("a send that returns nothing", AsyncMock(return_value=None))):
            with running() as log:
                ok = await case(send)
            lines = [e for e in log.events if e["kind"] == "message"]
            check(len(lines) == 1 and lines[0]["data"].get("delivered") is False and lines[0]["message_id"] is None,
                  f"{name}: {label} is logged as not delivered", lines)
            # A thread that could not be told still stays open, as before.
            check(ok or (case is archived and send.side_effect), f"{name}: {label} breaks nothing", ok)


async def test_warnings() -> None:
    print("a hook that keeps failing")

    def broken(*_a, **_kw):
        raise RuntimeError("the recorder broke")

    bot = new_bot()
    inner = FakeMessenger()
    messenger = RecordingMessenger(inner)
    with sessions() as prompts, running(), log_lines("bot.store.event_log") as lines:
        with patched(inbound, record_inbound=broken), patched(interactions, person=broken):
            for _ in range(5):
                await bot.on_message(new_message("hello"))
                await interactions.handle(bot, new_tap(custom_id="nothing:1"))
            await drain()
        check(len(prompts) == 5, "every message still starts its turn", prompts)
        check(sorted(lines) == ["Event log: could not record a message", "Event log: could not record a tap"],
              "messages and taps: one warning each, not one per try", lines)
        lines.clear()
        with patched(recording, _DESCRIBE={**recording._DESCRIBE, "send_text": broken}):
            for _ in range(5):
                await messenger.send_text(T, "x")
        with patched(recording, record_sent=broken):
            for _ in range(5):
                await messenger.send_text(T, "x")
        check(inner.names() == ["send_text"] * 10 and len(lines) == 2, "sends: the same", lines)


# --- 9. The read-only script -----------------------------------------------


async def test_script() -> None:
    print("the read-only script")
    now = time.time()
    messenger = RecordingMessenger(FakeMessenger("send_file"))
    with running() as log:
        recording.record_inbound(new_ctx(), "hi", actor="owner", message_id="4000")
        for i in range(3):
            await messenger.send_text(T, f"text {i}")
        with recording.one_event("result", T, "whole") as event:
            event.ids += ["6001", "6002"]
        await messenger.delete_message(T, "5002")
        await messenger.edit_text(T, "9999", "an edit of a message nobody logged")
        with contextlib.suppress(RuntimeError):
            await messenger.send_file(T, "/none", "none.txt")
        event_log.record("gap", "", actor="system", data={"dropped": 7})
        event_log.record("message", "200", "another thread")
    conn = reader.open_log(log.path)
    stats = reader.read_stats(conn, log.path, now + 5)
    check(stats["events"] == 10 and stats["threads"] == 2 and stats["last_24h"] == 10
          and stats["kinds"]["message"] == 4 and stats["actors"]["owner"] == 1, "stats count", stats)
    check(stats["gaps"] == 1 and stats["dropped"] == 7 and stats["undelivered"] == 1
          and stats["unattributed"] == 0 and stats["size_bytes"] > 0, "stats show what went wrong", stats)
    check(stats["bytes_per_day"] is None, "no growth rate from a few seconds")

    def posted(mid, text="", *, bot=True, **kw):
        return {"id": str(mid), "content": text, "author": {"bot": bot}, "type": 0, **kw}

    in_discord = [
        posted(4000, "hi", bot=False), posted(5001, "text 0"), posted(5003, "text 2"),
        posted(6001), posted(6002), posted(9999, "nobody logged this"),
        posted(9998, embeds=[{"title": "a card"}]), posted(9997, "typed", bot=False), posted(9996, type=4),
    ]
    out = reader.compare(in_discord, reader.read_thread(conn, T, limit=100))
    check(out["found"] == 5 and out["messages"] == 9, "check finds what is logged", out)
    check({k: [m["id"] for m in v] for k, v in out["missing"].items()} == {
        "bot text": ["9999"], "bot embed": ["9998"], "message from a person": ["9997"],
        "Discord system line": ["9996"]}, "and lists the rest by kind", out["missing"])
    check(out["logged_but_not_in_discord"] == [], "a deleted message is not a hole", out)
    out = reader.compare(in_discord[1:], reader.read_thread(conn, T, limit=100))
    check(out["logged_but_not_in_discord"] == ["4000"], "one that vanished is named")

    everything = [posted(i) for i in range(1, 251)]
    asked: list[str] = []

    def get(path):
        asked.append(path)
        after = int(path.rsplit("after=", 1)[1])
        return [m for m in everything if int(m["id"]) > after][:100][::-1]

    check([m["id"] for m in reader.fetch_since(T, 0, get)] == [str(i) for i in range(1, 251)] and len(asked) == 3,
          "it pages through a long thread in order", asked)
    base = reader.snowflake(now)
    with patched(reader.time, sleep=lambda _s: None):
        got = reader.check_thread(conn, T, lambda p: [posted(base + 1, "new")] if "after=" in p else [])
        check(got["messages"] == 1 and got["events"] == 8, "check runs from the log's first event", got)
        try:
            reader.check_thread(conn, "404", get)
            check(False, "a thread the log does not know is an error")
        except reader.ReadError:
            check(True, "a thread the log does not know is an error")
    check(abs(((reader.snowflake(now) >> 22) + reader.DISCORD_EPOCH_MS) / 1000 - now) < 0.01,
          "a time becomes the matching message id")
    known, gone = reader.logged_ids([
        {"kind": "delete", "message_id": "1", "data": {"delivered": False}},
        {"kind": "delete", "message_id": "2", "data": {}},
        {"kind": "removed", "message_id": None, "data": {"count": 1, "events": [3]}}])
    check(gone == {"2"} and not known, "a delete that failed took nothing away", (known, gone))
    # The rate is over the log's own span: these rows are from 1970 and from now.
    old = leaky_log(("x", {}))
    with contextlib.closing(reader.open_log(old)) as old_conn:
        slow = reader.read_stats(old_conn, old, now)
    check(slow["bytes_per_day"] and abs(slow["bytes_per_year"] - 365 * slow["bytes_per_day"]) <= 365
          and "per year" in reader.render_stats(slow), "after a day there is a per-year figure", slow)
    check(stats["bytes_per_year"] is None, "and none from a few seconds")
    text = "\n".join([reader.render_stats(stats), reader.render_check({**out, "since": now}),
                      *(reader.render_event(e) for e in log.events)])
    check("NOT DELIVERED" in text and "7 events dropped" in text, "the plain output shows the trouble")
    conn.close()
    try:
        reader.open_log(new_path())
        check(False, "no file is a clear error")
    except reader.ReadError:
        check(True, "no file is a clear error")
    source = (ROOT / "scripts/event_log.py").read_text(encoding="utf-8")
    check("mode=ro" in source and "method=" not in source and "data=" not in source.split("def get_json")[1].split("\ndef ")[0],
          "opened read-only, and Discord only ever gets GET")


# --- Copies of pictures ----------------------------------------------------


@contextlib.contextmanager
def keeping():
    """The bot's own copies, in a folder of their own."""
    folder = Path(tempfile.mkdtemp(prefix="pictures_", dir=TMP)) / "pictures"
    picture_store.start(folder)
    try:
        yield folder
    finally:
        picture_store.stop()


@contextlib.contextmanager
def keeping_files():
    """The same for the files."""
    folder = Path(tempfile.mkdtemp(prefix="files_", dir=TMP)) / "files"
    file_store.start(folder)
    try:
        yield folder
    finally:
        file_store.stop()


def names_in(folder: Path) -> set[str]:
    return {f.name for f in folder.iterdir()} if folder.is_dir() else set()


async def test_pictures() -> None:
    print("copies of what the bot sends")
    one, two = png(40, 30), png(30, 40, (200, 60, 60))
    files = {"one.png": one, "two.png": two, "notes.txt": b"only words", "drawing.png": b"<svg xmlns='x'/>",
             "photo.txt": one}
    where = {name: TMP / f"sent-{name}" for name in files}
    for name, data in files.items():
        where[name].write_bytes(data)
    messenger = RecordingMessenger(FakeMessenger())
    with keeping() as folder:
        with running() as log:
            await messenger.send_file(T, str(where["one.png"]), "one.png", caption="look")
            await messenger.send_files(T, [str(where[n]) for n in files])
            await messenger.send_card(T, CardSpec(title="Done", description="x", image_path=str(where["two.png"])))
            await messenger.send_file(T, str(where["notes.txt"]), "notes.txt")
            await messenger.send_file(T, str(TMP / "is-not-there.png"), "is-not-there.png")
            await messenger.send_text(T, "hello")
        kept = names_in(folder)
        single, several, card, *others = log.events
        shown = [e["data"].get("pictures") for e in log.events]
        check([{k: v for k, v in p.items() if k != "id"} for p in shown[0]] == [{"at": 0, "width": 40, "height": 30}],
              "a picture that is sent: its place and its size", single)
        check([(p["at"], p.get("width")) for p in shown[1]] == [(0, 40), (1, 30), (4, 40)],
              "of several files only the pictures, by their bytes and not by their names", several)
        check([p["at"] for p in shown[2]] == [0] and card["data"]["image"], "and the one on a card", card)
        check(not any(shown[3:]) and [e["kind"] for e in others] == ["file", "file", "message"], "nothing for the rest", others)
        ids = [p["id"] for pictures in shown[:3] for p in pictures]
        check(kept == {f"{id_}.png" for id_ in ids} and len(set(ids)) == 5, "one file for each, named after its id", kept)
        check((folder / f"{ids[2]}.png").read_bytes() == two, "and it is the picture")
        check(str(TMP) not in json.dumps(log.events) and len(log.events) == 6, "never a path, and one event for each send")
        if os.name == "posix":
            check(stat.S_IMODE(folder.stat().st_mode) == 0o700 and all(stat.S_IMODE(f.stat().st_mode) == 0o600 for f in folder.iterdir()),
                  "for this user only")

    print("copies of files the bot sends")
    vault_word = "sk-ant-" + "api03-" + "Zq8" * 12
    files = {"run.log": f"line one\nkey {vault_word}\n".encode(), "change.diff": b"-old\n+new\n",
             "table.xlsx": b"PK\x03\x04\x00\xff", "page.html": b"<script>1</script>", "one.png": one}
    for name, data in files.items():
        where[name] = TMP / f"out-{name}"
        where[name].write_bytes(data)
    with keeping() as pictures_here, keeping_files() as folder:
        with running() as log:
            await messenger.send_files(T, [str(where[n]) for n in files])
            await messenger.send_file(T, str(where["one.png"]), "one.png")
        both, picture_only = log.events
        copies = both["data"]["copies"]
        check([(c["at"], c["kind"]) for c in copies] == [(0, "txt"), (1, "txt"), (2, "bin"), (3, "txt")],
              "every file that is no picture, by its place", both)
        check([p["at"] for p in both["data"]["pictures"]] == [4] and "copies" not in picture_only["data"] and len(names_in(pictures_here)) == 2,
              "a picture goes to the pictures and not here", picture_only)
        check(names_in(folder) == {f"{c['id']}.{c['kind']}" for c in copies}, "named after its id, never after its name", names_in(folder))
        kept_log = (folder / f"{copies[0]['id']}.txt").read_text()
        check("line one" in kept_log and vault_word not in kept_log, "a key in a text is taken out before it is kept", kept_log)
        check((folder / f"{copies[2]['id']}.bin").read_bytes() == files["table.xlsx"], "anything else as it is")
        check(str(TMP) not in json.dumps(log.events), "never a path")
        if os.name == "posix":
            check(stat.S_IMODE(folder.stat().st_mode) == 0o700 and all(stat.S_IMODE(f.stat().st_mode) == 0o600 for f in folder.iterdir()),
                  "for this user only")
    with running() as log:
        await messenger.send_file(T, str(where["run.log"]), "run.log")
    check("copies" not in log.events[0]["data"], "not started: the event as it was", log.events)
    with keeping_files(), running() as log, patched(file_store.FileStore, _write=lambda *_a, **_k: 1 / 0):
        sent = await messenger.send_file(T, str(where["run.log"]), "run.log")
    check(sent and "copies" not in log.events[0]["data"], "a copy that fails: sent all the same", log.events)
    big = TMP / "big.bin"
    big.write_bytes(b"\x00" * 2000)
    with keeping_files() as folder, running() as log, patched(file_store, MAX_BYTES=1000):
        sent = await messenger.send_file(T, str(big), "big.bin")
    check(sent and names_in(folder) == set() and "copies" not in log.events[0]["data"], "one that is too large is not kept", log.events)

    print("a copy never gets in the way")
    with running() as log:
        await messenger.send_file(T, str(where["one.png"]), "one.png")
    check(log.events[0]["data"] == {"files": [{"name": "one.png", "size": len(one)}]}, "not started: the event as it was", log.events)
    slow = threading.Event()
    with keeping() as folder, running() as log:
        real = picture_store.PictureStore.keep

        def waits(self, data, **kw):
            slow.wait(5)
            return real(self, data, **kw)

        with patched(picture_store.PictureStore, keep=waits), patched(event_copies, COPY_SECS=0.05):
            began = time.monotonic()
            sent = await messenger.send_file(T, str(where["one.png"]), "one.png")
            took = time.monotonic() - began
            slow.set()
            for _ in range(100):
                await asyncio.sleep(0.02)
                if not names_in(folder):
                    break
        check(names_in(folder) == set(), "the copy nobody will find is not kept", names_in(folder))
    check(sent and took < 2 and "pictures" not in log.events[0]["data"], "and a slow disk holds up no message", (sent, took))
    for label, broken in (("a full disk", OSError(28, "full")), ("anything else", ValueError("?"))):
        def fails(*_a, broken=broken, **_kw):
            raise broken

        with keeping(), running() as log, patched(picture_store.PictureStore, _write=fails):
            sent = await messenger.send_file(T, str(where["one.png"]), "one.png")
        check(sent and "pictures" not in log.events[0]["data"], f"{label}: sent all the same", log.events)
    with keeping() as folder, running() as log:
        if hasattr(os, "mkfifo"):
            pipe = TMP / "a-pipe.png"
            os.mkfifo(pipe)
            await asyncio.wait_for(messenger.send_file(T, str(pipe), "a-pipe.png"), 3)
            check(names_in(folder) == set(), "a pipe is no picture, and nothing waits for it")
        with contextlib.suppress(RuntimeError):
            await RecordingMessenger(FakeMessenger("send_file")).send_file(T, str(where["one.png"]), "one.png")
    last = log.events[-1]
    check(last["data"].get("error") and len(last["data"]["pictures"]) == 1, "a send that failed still has what it was about", last)

    print("copies of what somebody sends")
    with keeping() as folder:
        bot = new_bot()
        events, prompts = await route(bot, new_message("What is this?", FakeAtt(1, "notes.txt", b"words"),
                                                       FakeAtt(2, "a.png", one), FakeAtt(3, "b.png", two)))
        kept = events[0]["data"].get("pictures", [])
        check([(p["at"], p["width"]) for p in kept] == [(1, 40), (2, 30)] and events[0]["data"]["attachments"] == ["notes.txt", "a.png", "b.png"],
              "by their place among all that came with it", events)
        check(names_in(folder) == {f"{p['id']}.png" for p in kept} and len(prompts) == 1, "and the session still gets its own", prompts)


# --- 10. The purge ---------------------------------------------------------
# Never through purge.main() without patching install_root and install_data_dir:
# they find the installed bot, also from a worktree.

PLAIN = "zebra-Quartz_7741-lantern"
QUOTED = 'pa"ss\\wörd/9\tend'            # looks different inside JSON
HEXED = "0x" + "9F3aC1e8" * 8
SHORT = "abc1234"


def schema_of(path: Path) -> list[tuple]:
    with contextlib.closing(sqlite3.connect(path)) as conn:
        return conn.execute("SELECT type, name, sql FROM sqlite_master ORDER BY name").fetchall()


def rows_of(path: Path) -> list[tuple]:
    with contextlib.closing(sqlite3.connect(path)) as conn:
        return conn.execute("SELECT * FROM events ORDER BY id").fetchall()


def leaky_log(*rows: tuple[str, dict], in_wal: bool = False) -> Path:
    """A log holding these (body, data) rows as given. Written around the
    filter: through it, a key would not be there to remove."""
    path = new_path()
    with running(path):
        event_log.record("message", T, "the first event")
    with contextlib.closing(sqlite3.connect(path)) as conn:
        conn.executemany(event_log._INSERT, [
            (1000.0 + i, T, "message", "bot", "", str(7000 + i), "q-1", body, json.dumps(data, ensure_ascii=False))
            for i, (body, data) in enumerate(rows)])
        conn.commit()
        if not in_wal:
            return path
        # As a killed bot leaves it: the rows only in the write-ahead file.
        copy = new_path()
        for end in ("", "-wal", "-shm"):
            shutil.copy(f"{path}{end}", f"{copy}{end}")
        return copy


def run_purge(path: Path, root: Path | None = None, **kw) -> tuple[int, str, str]:
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        code = purge.run(path, root or path.parent, **{"yes": True, **kw})
    SAID.append(out.getvalue() + err.getvalue())
    return code, out.getvalue(), err.getvalue()


SAID: list[str] = []


def test_purge() -> None:
    print("the purge: a key is gone from the raw files")
    reset_vault()
    for value, name in ((PLAIN, "PLAIN"), (QUOTED, "QUOTED"), (HEXED, "HEXED"), (SHORT, "SHORT")):
        vault.add(value, name, "bot")
    check(all(vault.has_name(n) for n in ("PLAIN", "QUOTED", "HEXED", "SHORT")), "the fake keys are stored")

    in_json = json.dumps(QUOTED, ensure_ascii=False)[1:-1]
    bare = HEXED[2:]
    cases = {
        "in a short text": ("PLAIN", (f"use {PLAIN} here", {}), [PLAIN]),
        "in a text over several pages": ("PLAIN", ("a" * 9000 + PLAIN + "b" * 9000, {}), [PLAIN]),
        "deep in the data": ("PLAIN", ("", {"fields": [["n", {"v": f"x{PLAIN}"}]]}), [PLAIN]),
        "in a remark on an answer": ("PLAIN", (PLAIN, {"remarks": {"answer": 5, "text": "", "items": [
            {"piece": f"the piece has {PLAIN}", "text": PLAIN}]}}), [PLAIN]),
        "as a key in the data": ("PLAIN", ("", {"meta": {PLAIN: "x"}}), [PLAIN]),
        "in a field that is otherwise kept": ("PLAIN", ("", {"error": PLAIN, "state": "x"}), [PLAIN]),
        "with quotes, in a text": ("QUOTED", (f"use {QUOTED}", {}), [QUOTED]),
        "with quotes, in the data": ("QUOTED", ("", {"title": f"use {QUOTED}"}), [in_json]),
        "hex in another case": ("HEXED", (HEXED.upper().replace("0X", "0x"), {}), [bare.upper()]),
        "hex without 0x": ("HEXED", (f"key {bare.lower()}", {"t": bare}), [bare.lower(), bare]),
    }
    for label, (name, row, traces) in cases.items():
        for in_wal in (False, True):
            path = leaky_log(("before", {}), row, ("after", {"state": "kept"}), in_wal=in_wal)
            where = f"{label}{', still in the WAL' if in_wal else ''}"
            shown = raw_bytes(path)
            check(all(t.encode() in shown for t in traces), f"{where}: it is there first")
            if in_wal:
                check(not any(t.encode() in path.read_bytes() for t in traces), f"{where}: and only there")
            schema = schema_of(path) if not in_wal else None
            code, out, err = run_purge(path, secret=name)
            left = raw_bytes(path)
            check(code == purge.DONE and not any(t.encode() in left for t in traces), f"{where}: gone after", (code, err))
            check(b"before" in left and b"after" in left, f"{where}: the search would have seen it")
            if schema:
                check(schema_of(path) == schema, f"{where}: tables and triggers are the same as before")

    print("the purge: what stays")
    path = leaky_log(
        (f"use {PLAIN}", {"title": "a card", "message_ids": ["1", "2"], "state": "x", "error": PLAIN}),
        ("innocent", {"title": "stays"}), (PLAIN, {}))
    before = rows_of(path)
    code, out, _ = run_purge(path, secret="PLAIN")
    after = rows_of(path)
    check(code == purge.DONE and [r[0] for r in after] == [1, 2, 3, 4, 5], "ids are kept and go on", after)
    check(all(a[:8] == b[:8] for a, b in zip(after, before)), "time, thread, kind, actor and message stay")
    check(after[1][8] == "" and json.loads(after[1][9]) == {"message_ids": ["1", "2"], "state": "x", "purged": True},
          "the text goes, how it hangs together stays", after[1])
    check(after[0] == before[0] and after[2] == before[2], "an event without the key is untouched")
    note = after[4]
    check(note[2:6] == ("", "removed", "system", "event_log_purge") and note[8] == ""
          and json.loads(note[9]) == {"count": 2, "events": [2, 4], "secret": "PLAIN"}, "one event says so", note)
    check("2 event(s)" in out and "snapshot" in out and "forget" in out, "it says what it did and what else to check", out)
    with contextlib.closing(sqlite3.connect(path)) as conn:
        for statement in ("UPDATE events SET body = 'x'", "DELETE FROM events"):
            try:
                conn.execute(statement)
                check(False, f"still refused: {statement}")
            except sqlite3.IntegrityError:
                check(True, f"still refused: {statement}")
        check(conn.execute("PRAGMA journal_mode").fetchone()[0] == "wal"
              and conn.execute("PRAGMA integrity_check").fetchone()[0] == "ok", "the file is sound")
    check(stat.S_IMODE(path.stat().st_mode) == 0o600, "and still private")
    events = read(path)
    text = "\n".join(reader.render_event(e) for e in events)
    check("TEXT REMOVED" in text and "2 event(s)" in text, "the reader shows it", text)
    with running(path) as log:
        event_log.record("message", T, "the bot is back")
    check(log.events[-1]["id"] == 6, "the bot goes on writing", log.events[-1])

    code, out, _ = run_purge(path, secret="PLAIN", ask=lambda _q: 1 / 0)
    check(code == purge.DONE and len(rows_of(path)) == 6, "a second run finds nothing, asks nothing, notes nothing", out)
    code, _, _ = run_purge(path, event=3)
    check(code == purge.DONE and rows_of(path)[2][8] == "" and json.loads(rows_of(path)[-1][9]) == {
        "count": 1, "events": [3]}, "one event by its id", rows_of(path))
    many = leaky_log(*[(PLAIN, {})] * 120)
    code, out, _ = run_purge(many, secret="PLAIN")
    check(code == purge.DONE and json.loads(rows_of(many)[-1][9]) == {"count": 120, "secret": "PLAIN"}
          and "and 70 more" in out, "many events: a count instead of a list", out)

    owing = leaky_log((f"use {PLAIN}", {"delivered": False, "late": True, "owed": [{"content": f"use {PLAIN}"}]}))
    code, _, _ = run_purge(owing, secret="PLAIN")
    check(code == purge.DONE and json.loads(rows_of(owing)[1][9]) == {"delivered": False, "late": True, "purged": True},
          "what Discord was still to get is not made up after it", rows_of(owing)[1])

    print("the purge: its pictures")
    shot, other = png(20, 10), png(10, 20)
    with keeping() as folder:
        store = picture_store.current()
        first, second = store.keep(shot), store.keep(other)
        late = store.keep(shot, id_=event_copies.fetched_id(2, 0))
        stays = store.keep(other, id_=event_copies.fetched_id(21, 0))
        with_pictures = leaky_log((f"look, {PLAIN}", {"files": [{"name": "a.png"}], "message_ids": ["1"], "pictures": [first.data(0)]}),
                                  ("a screenshot of a key", {"pictures": [second.data(0)]}))
        folder.rename(with_pictures.parent / "pictures")
        here = with_pictures.parent / "pictures"
        everything = names_in(here)

        def stuck(*_a, **_kw):
            raise PermissionError("no")

        with patched(event_copies, remove_of_event=stuck):
            code, _, err = run_purge(with_pictures, secret="PLAIN")
        check(code == purge.REFUSED and "No text was removed" in err and PLAIN in rows_of(with_pictures)[1][8],
              "a picture that stays stops all of it", (code, err))
        code, out, _ = run_purge(with_pictures, secret="PLAIN")
        check(code == purge.DONE and "2 picture(s) or file(s) removed" in out and names_in(here) == everything - {f"{first.id}.png", f"{late.id}.png"},
              "both copies of its picture are gone, and no other", (out, names_in(here)))
        check(f"{stays.id}.png" in names_in(here), "also not that of event 21 when it is about event 2")
        check(json.loads(rows_of(with_pictures)[1][9]) == {"message_ids": ["1"], "purged": True}, "nor does the event know them", rows_of(with_pictures)[1])
        code, out, _ = run_purge(with_pictures, event=3)
        check(code == purge.DONE and names_in(here) == {f"{stays.id}.png"}, "a key in a screenshot goes by the event", (out, names_in(here)))

    print("the purge: its files")
    with keeping_files() as folder:
        store = file_store.current()
        log_text = f"started\n{PLAIN}\nstopped\n".encode()
        holds, harmless = store.keep(log_text, kind="txt"), store.keep(b"nothing here", kind="txt")
        archive = store.keep(b"PK\x03\x04\x00\xff", kind="bin")
        late = store.keep(log_text, kind="txt", id_=event_copies.fetched_id(3, 0))
        alone = store.keep(log_text, kind="txt")
        named = [{"name": "run.log"}]
        with_files = leaky_log(("the log", {"files": [*named, *named], "copies": [holds.data(0), harmless.data(1)]}),
                               ("an older log", {"files": named}),
                               ("an archive", {"files": named, "copies": [archive.data(0)]}))
        folder.rename(with_files.parent / "files")
        here = with_files.parent / "files"
        code, out, _ = run_purge(with_files, secret="PLAIN")
        check(code == purge.DONE and "2 event(s) to empty" in out, "a key that is only in the file is found", out)
        check(names_in(here) == {f"{archive.id}.bin"}, "all copies of those events are gone, and one that no event names", (out, names_in(here)))
        check([rows_of(with_files)[n][8] for n in (1, 2, 3)] == ["", "", "an archive"], "and no other event is touched", rows_of(with_files))
        code, _, _ = run_purge(with_files, event=4)
        check(code == purge.DONE and names_in(here) == set(), "a file that is no text goes by the event", names_in(here))
        (here / f"{alone.id}.txt").write_bytes(log_text)
        real, looks = purge._matches, []

        def one_event_left(*args):
            looks.append(args)
            return real(*args) if len(looks) == 1 else [args]
        with patched(purge, _matches=one_event_left):
            code, out, err = run_purge(with_files, secret="PLAIN")
        check(code == purge.LEFT_OVER and "1 file(s) that belong to no event removed" in out and "the events" in err and names_in(here) == set(),
              "what is left is an event, and it says so and not that a file stayed", (out, err))
        check(late.id not in json.dumps([list(r) for r in rows_of(with_files)]) and alone.id not in json.dumps([list(r) for r in rows_of(with_files)]),
              "(neither was ever named)")

    print("the purge: a page")
    with keeping_files() as folder:
        store = file_store.current()
        about = [{"name": "tides.html", "title": "Marigold", "scripts": True}]
        pages = [store.keep(html, kind="page") for html in (f"<p>{PLAIN}</p>".encode(), b"<p>nothing here</p>", b"<p>nor here</p>")]
        with_pages = leaky_log(*(("", {"files": about, "copies": [page.data(0)]}) for page in pages))
        folder.rename(with_pages.parent / "files")
        here = with_pages.parent / "files"
        code, out, _ = run_purge(with_pages, secret="PLAIN")
        check(code == purge.DONE and names_in(here) == {f"{page.id}.page" for page in pages[1:]}, "a key that is only in the page takes the page with it", (out, names_in(here)))
        check("Marigold" not in rows_of(with_pages)[1][9] and "Marigold" in rows_of(with_pages)[2][9], "and its title, and no other", rows_of(with_pages))
        code, _, _ = run_purge(with_pages, event=3)
        check(code == purge.DONE and names_in(here) == {f"{pages[2].id}.page"} and "Marigold" not in rows_of(with_pages)[2][9], "one goes by its event too", names_in(here))

    print("the purge: refused, and nothing changed")
    path = leaky_log((f"use {PLAIN} and {SHORT}", {}))
    original = path.read_bytes()

    def refused(label: str, says: str = "", code: int = purge.REFUSED, **kw) -> None:
        got, out, err = run_purge(path, **{"secret": "PLAIN", **kw})
        check(got == code and says in out + err, f"{label}: refused, and says why", (got, out, err))
        check(path.read_bytes() == original, f"{label}: the file is the same")

    refused("not confirmed", "Nothing was changed", purge.DECLINED, yes=False, ask=lambda _q: "y")

    def no_terminal(_q):
        raise EOFError

    refused("nobody to ask", "Nothing was changed", purge.DECLINED, yes=False, ask=no_terminal)

    def ctrl_c(_q):
        raise KeyboardInterrupt

    refused("Ctrl+C at the question", "Nothing was changed", purge.DECLINED, yes=False, ask=ctrl_c)
    refused("an unknown name", "No stored secret", secret="NOPE")
    refused("a key given as the name", "never the key itself", secret=KEY)
    refused("a value that is too short", "too short", secret="SHORT")
    refused("an unknown event", "no event", secret=None, event=999)
    got = run_purge(new_path(), secret="PLAIN")
    check(got[0] == purge.REFUSED and "no event log" in got[2], "no database: refused", got)

    for label, code in (("reading it", ""), ("in the middle of a write", "c.execute('BEGIN IMMEDIATE');")):
        other = subprocess.Popen(
            [sys.executable, "-c", "import sqlite3, sys, time; c = sqlite3.connect(sys.argv[1], isolation_level=None);"
             f"c.execute('SELECT * FROM events').fetchall(); {code} print('open', flush=True); time.sleep(60)", str(path)],
            stdout=subprocess.PIPE, text=True)
        try:
            other.stdout.readline()
            refused(f"another process {label}", "to itself")
        finally:
            other.kill()
            other.wait()
            other.stdout.close()

    pid_file = path.parent / "bot.pid"
    bot = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)", "-m", "bot"], cwd=path.parent)
    try:
        pid_file.write_text(str(bot.pid))
        for _ in range(100):    # until the child is past exec
            if b"time.sleep" in Path(f"/proc/{bot.pid}/cmdline").read_bytes():
                break
            time.sleep(0.02)
        refused("the bot is running", "systemctl --user stop")
        refused("the bot is running, by event", "systemctl --user stop", secret=None, event=2)
    finally:
        bot.kill()
        bot.wait()
    vault_file = config.VAULT_DIR / "vault.json"
    saved = vault_file.read_text()
    vault_file.write_text("{ not json")
    refused("the vault is unreadable", "cannot be read")
    vault_file.write_text(saved)

    print("the purge: interrupted")
    original_rows, schema = rows_of(path), schema_of(path)
    with patched(event_log, _INSERT="INSERT INTO nowhere VALUES (?,?,?,?,?,?,?,?,?)"):
        code, _, err = run_purge(path, secret="PLAIN")
    check(code == purge.REFUSED and rows_of(path) == original_rows and schema_of(path) == schema,
          "a failure halfway: all of it is rolled back, the trigger too", (code, err))

    def no_space(_conn):
        raise sqlite3.OperationalError("database or disk is full")

    with patched(purge, _rewrite_file=no_space):
        code, _, err = run_purge(path, secret="PLAIN")
    check(code == purge.LEFT_OVER and "Run this again" in err, "no room to rewrite the file: it says so", (code, err))
    count = len(rows_of(path))
    code, _, err = run_purge(path, secret="PLAIN")     # the stale bot.pid is still there, and does not matter
    check(code == purge.DONE and PLAIN.encode() not in raw_bytes(path) and len(rows_of(path)) == count,
          "a rerun finishes it", (code, err))
    split = leaky_log((PLAIN[:10], {}), (PLAIN[10:], {}))
    check(run_purge(split, secret="PLAIN")[0] == purge.DONE and PLAIN[:10].encode() in raw_bytes(split),
          "a key split over two events is not found (documented)")
    with contextlib.closing(sqlite3.connect(odd := leaky_log(("x", {})))) as conn:
        conn.execute(event_log._INSERT, (1.0, T, "message", "bot", PLAIN, None, None, "", "{}"))
        conn.commit()
    code, _, err = run_purge(odd, secret="PLAIN")
    check(code == purge.LEFT_OVER and "NOT clean" in err, "a key in a field it does not empty is reported", (code, err))

    print("the purge: the command line")
    home = Path(tempfile.mkdtemp(dir=TMP))
    was = os.getcwd()

    def command(*argv: str) -> int:
        out = io.StringIO()
        with (contextlib.redirect_stdout(out), contextlib.redirect_stderr(out),
              patched(purge, install_root=lambda _r: home, install_data_dir=lambda _r: home)):
            try:
                code = purge.main(list(argv))
            except SystemExit as e:
                code = e.code
            finally:
                os.chdir(was)
        SAID.append(out.getvalue())
        return code

    check(command("--secret", "PLAIN") == purge.REFUSED and "no event log" in SAID[-1], "it looks in the bot's data folder")
    for argv in ([], [PLAIN], ["--event", PLAIN], ["--secret", "A", "--event", "1"], ["--event", "1", "--message", "1"], ["--message", PLAIN], ["--secret", "PLAIN", PLAIN],
                 [f"--value={PLAIN}"]):
        check(command(*argv) == purge.REFUSED and "--secret NAME, --event ID or --message ID" in SAID[-1],
              f"refused: {len(argv)} argument(s)", SAID[-1])
    check(command("--help") == 0 and "No option takes a secret's value" in SAID[-1], "the help says there is no such option")
    shown = "\n".join(SAID)
    check(not any(v in shown for v in (PLAIN, QUOTED, in_json, HEXED, bare, SHORT, KEY)) and len(SAID) > 40,
          "no value was ever printed")
    reset_vault()


# --- Runner ----------------------------------------------------------------


def main() -> int:
    tests = [test_inert, test_store, test_trouble, test_wrapper, test_results, test_progress,
             test_edit_results, test_secrets, test_inbound, test_door, test_held_voice, test_sources, test_direct_lines,
             test_warnings, test_script, test_pictures,
             test_purge]
    try:
        for test in tests:
            try:
                asyncio.run(test()) if asyncio.iscoroutinefunction(test) else test()
            except Exception:
                traceback.print_exc()
                check(False, f"{test.__name__} crashed")
            finally:
                event_log.stop()
                picture_store.stop()
        check(threading.active_count() < 10, "no writer thread is left behind", threading.enumerate())
    finally:
        shutil.rmtree(TMP, ignore_errors=True)
    print(f"\n{len(FAILS)} failure(s)" if FAILS else "\nAll checks passed")
    for label in FAILS:
        print(f"  - {label}")
    return 1 if FAILS else 0


if __name__ == "__main__":
    sys.exit(main())
