#!/usr/bin/env python3
"""Harness for the copy of the older conversations: ``data/older.db``.

The file itself (``bot/store/older_store.py``) and what is kept of a message
(``bot/discord/older_form.py``). Discord is an invented one on this machine
(``scripts/_older_world.py``), and nothing here opens a file of the owner's.

Every name, word, key and id is invented. Run: ``python scripts/test_older_copy.py``
Design note: ``docs/design/older-copy.md``.
"""

from __future__ import annotations

import _bootstrap  # noqa: F401

import contextlib
import json
import logging
import os
import shutil
import sqlite3
import stat
import sys
import tempfile
import traceback
from collections.abc import Iterator
from pathlib import Path

import _older_world as world
from _older_world import FRIEND, ME, OWNER, as_discord, attachment, button, raw, thread_of

from bot import config, keyfiles, vault

TMP = Path(tempfile.mkdtemp(prefix="older-copy-"))
config.DATA_DIR = TMP / "data"
config.DATA_DIR.mkdir()
config.VAULT_DIR = TMP / "vault"
keyfiles.CONFIG_DIR = TMP / "config"
keyfiles.RECHECK_SECONDS = 0.0

from bot.discord import older, older_form  # noqa: E402
from bot.platform.formatting import format_inline_meta_line  # noqa: E402
from bot.store import older_store as store  # noqa: E402
from test_older_messages import run_of  # noqa: E402

API_KEY = "sk-proj-" + "a1B2c3D4e5F6g7H8" * 3
HASH, PRIVATE = "0x" + "ab12" * 16, "0x" + "cd34" * 16
KINDS = world.kinds(format_inline_meta_line(run_of(), ""))
FAILS: list[str] = []


def check(cond: object, label: str, detail: object = "") -> None:
    print(f"  {'PASS' if cond else 'FAIL'}  {label}{'' if cond else f'  -> {detail}'}")
    if not cond:
        FAILS.append(label)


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

        # A later stretch above it that does not get done.
        put(writer, thread, [raw(top + 500, OWNER, "Newer")], done=False, floor=top - 5, top=top + 900)
        check(writer.thread(thread).covered == top and store.batch(thread, store_max(), 1).messages[0].id == top - 1,
              "a later stretch that is not done changes nothing below, and shows no hole")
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


def main() -> int:
    tests = (test_form, test_filter, test_store, test_bad_files)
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
