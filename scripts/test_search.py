#!/usr/bin/env python3
"""Harness for the search: the fold, what a conversation says now, the index and
its thread.

Every name, word and id is invented, and nothing here opens a file of the owner's.
Run: ``python scripts/test_search.py`` (``--write`` after a change to the cases that
the app reads too). Design note: ``docs/design/search.md``.
"""

from __future__ import annotations

import _bootstrap  # noqa: F401

import asyncio
import contextlib
import io
import json
import logging
import os
import random
import shutil
import signal
import sqlite3
import stat
import subprocess
import sys
import tempfile
import time
import traceback
import unicodedata
from collections.abc import Iterator
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import _older_world as world
import _search_world as searched
import event_log_purge
import search_check
from _older_world import FRIEND, ME, OWNER, raw
from _search_world import NOW, Data, ended, id_at, settle

from bot import config, keyfiles, vault

TMP = Path(tempfile.mkdtemp(prefix="search-"))
config.DATA_DIR = TMP / "data"
config.DATA_DIR.mkdir()
config.VAULT_DIR = TMP / "vault"
keyfiles.CONFIG_DIR = TMP / "config"
keyfiles.RECHECK_SECONDS = 0.0

from bot.app_server import search as search_mod  # noqa: E402
from bot.app_server import search_index, search_words  # noqa: E402
from bot.app_server.events import EventReader, public_event  # noqa: E402
from bot.app_server.inbox import OldMessage, OldPicture  # noqa: E402
from bot.app_server.search import BadPlace, Question, Search, Superseded  # noqa: E402
from bot.app_server.search_index import Folds, State  # noqa: E402
from bot.app_server.search_words import fold, folded, line, match, places, visible, words  # noqa: E402
from bot.app_server.thread_fold import ThreadFold, join_pieces  # noqa: E402
from bot.store import older_store, search_store  # noqa: E402
from bot.store.search_store import LOG, OLD, Row  # noqa: E402

CASES_FILE = Path(__file__).resolve().parent.parent / "app" / "fixtures" / "search-cases.json"
CASES = json.loads(CASES_FILE.read_text(encoding="utf-8"))
A, B, C, D = (900000000000000100 + n for n in range(4))
FAILS: list[str] = []
COUNT = [0]


def check(cond: object, label: str, detail: object = "") -> None:
    COUNT[0] += 1
    print(f"  {'PASS' if cond else 'FAIL'}  {label}{'' if cond else f'  -> {detail}'}")
    if not cond:
        FAILS.append(label)


def raises(kind: type[BaseException], fn: Any, *args: Any, **kw: Any) -> bool:
    try:
        fn(*args, **kw)
    except kind:
        return True
    return False


@contextlib.contextmanager
def patched(target: object, **names: Any) -> Iterator[None]:
    was = {name: getattr(target, name) for name in names}
    for name, value in names.items():
        setattr(target, name, value)
    try:
        yield
    finally:
        for name, value in was.items():
            setattr(target, name, value)


@contextlib.contextmanager
def data() -> Iterator[Data]:
    was, config.DATA_DIR = config.DATA_DIR, Path(tempfile.mkdtemp(prefix="data-", dir=TMP))
    older_store._told.clear()
    made = Data(config.DATA_DIR)
    try:
        yield made
    finally:
        made.log.close()
        config.DATA_DIR = was


@contextlib.contextmanager
def logged(name: str) -> Iterator[list[str]]:
    lines: list[str] = []

    class Lines(logging.Handler):
        def emit(self, record: logging.LogRecord) -> None:
            lines.append(record.getMessage())

    handler, logger = Lines(), logging.getLogger(name)
    logger.addHandler(handler)
    was = logger.level
    logger.setLevel(logging.INFO)
    try:
        yield lines
    finally:
        logger.removeHandler(handler)
        logger.setLevel(was)


def found(file: Path, question: str, **kw: object) -> list[tuple[int, int, int]]:
    """Thread, store and place of what the index says "maybe" to, newest first."""
    with search_store.reading(file) as conn:
        return [(f.thread, f.store, f.place) for f in search_store.candidates(conn, match(words(question)), **kw)]


def everything(file: Path) -> list[tuple]:
    with contextlib.closing(sqlite3.connect(file)) as conn:
        return conn.execute("SELECT thread, store, place, ids, who FROM said ORDER BY store, place").fetchall()


# --- The words ---


def test_fold() -> None:
    print("\nWhat counts as the same words")
    wrong = [text for text, expected in CASES["fold"] if fold(text) != expected]
    check(not wrong, "every case of the app is folded the same here", wrong)
    wrong = [case["text"] for case in CASES["finds"]
             if [case["text"][a:b] for a, b in places(case["text"], case["words"])] != case["marked"]]
    check(not wrong, "and marked the same", wrong)
    wrong = [question for question, expected in CASES["questions"] if words(question) != expected]
    check(not wrong, "and a question is taken apart the same", wrong)

    accented = [chr(c) for c in range(0xC0, 0x3000) if unicodedata.category(chr(c))[0] == "L"
                and len(unicodedata.normalize("NFD", chr(c))) > 1
                and "a" <= unicodedata.normalize("NFD", chr(c))[0].lower() <= "z"]
    wrong = []
    for char in accented:
        bare = "".join(c for c in unicodedata.normalize("NFD", char) if not unicodedata.combining(c))
        with_, without = f"wo{char}rd", f"wo{bare}rd"
        apart = unicodedata.normalize("NFD", with_)
        for text in (with_, without, apart, with_.upper()):
            for asked in (with_, without, apart, without.upper()):
                if not search_words.holds(fold(text), words(asked)):
                    wrong.append(char)
    check(len(accented) > 450 and not wrong, f"{len(accented)} letters with an accent are found without it, and the other way round", wrong[:9])

    check(words("  \"één\", (Twee) *drie* <vier> [] - , een ") == ["een", "twee", "drie", "vier"], "what is around a word goes, and nothing is asked twice",
          words("  \"één\", (Twee) *drie* <vier> [] - , een "))
    check(words("it's max_tokens a.b c:d NOT x OR y*") == ["it's", "max_tokens", "a.b", "c:d", "not", "x", "or", "y"], "inside a word it stays, and no word is an operator")
    check(match(["een", "ab"]) == '"een"' and match(["ab"]) is None and match(['a"bc']) == '"a""b" AND """bc"', "three characters in a row are asked for, in quotes", match(['a"bc']))
    check(match(["x" * 5000]) and len(match([str(n) for n in range(10**5, 10**5 + 90)]).split(" AND ")) <= 48, "and never too many of them")

    chars = [chr(c) for c in range(0x3000) if not 0xD800 <= c < 0xE000] + list("🌊👨‍👩‍👧𝒳") + list("*_`~|[]()#>-\n ") * 200
    some = random.Random(9)
    texts = ["".join(some.choices(chars, k=300)) for _ in range(200)]
    check(all(folded(t)[0] == fold(t) and fold(fold(t)) == fold(t) for t in texts), "the fold with places gives the same text, and twice is once")
    check(all(a < b <= len(t) and (not n or a >= p[n - 1][1]) for t in texts for p in [places(t, ["a", "e", " "])] for n, (a, b) in enumerate(p)), "every mark lies in the text")

    said = visible("# The **new** plan\n> see [the tides](https://almanac.example/x_y) and `**kept**`\n\n```py\na_b = '**'\n```\n- [x] done \\*so\\*")
    check(fold("the new plan") in fold(said) and "almanac" not in said and "**kept**" in said and "a_b = '**'" in said and "*so*" in said and "py" not in said,
          "a text is the words one sees: no stars, no address behind a link, code as it is", said)
    began = time.perf_counter()
    for nasty in ("*" * 25_000, "[" * 25_000, "_a" * 12_000, "`" * 25_000, "**a" * 8_000, "[a](" * 6_000, "~~~\n" * 6_000, "> " * 12_000, "- | " * 6000, "\\" * 25_000, "_a " * 8_000, "**a " * 6_000, "`a ``b " * 4_000):
        fold(visible(nasty))
    check(time.perf_counter() - began < 2.0, "a text made to be slow is not", f"{time.perf_counter() - began:.1f} s")


def test_line() -> None:
    print("\nThe line that is shown")
    text = "The start of it. " * 40 + "Here the spring tide comes in at noon, says the almanac. " + "And on it goes. " * 40
    shown = line(text, ["tide", "almanac"])
    whole = "".join(p["text"] for p in shown)
    check([p["text"] for p in shown if p.get("marked")] == ["tide", "almanac"] and len(whole) < 260 and whole.startswith("…") and whole.endswith("…"), "a part of the text, with the words marked", shown)
    far = "The tide first. " + "Something else. " * 60 + "The almanac last."
    whole = "".join(p["text"] for p in line(far, ["tide", "almanac"]))
    check("tide" in whole and "almanac" in whole and "…" in whole and len(whole) < 280, "two words far apart both show", whole)
    check(line("Short tide", ["tide"]) == [{"text": "Short "}, {"text": "tide", "marked": True}], "a short text is whole")
    check(line("", ["x"]) == [] and line("Nothing", ["x"]) == [{"text": "Nothing"}], "without a mark it is the start of it")
    check("\n" not in "".join(p["text"] for p in line("one\n\ntide\n\ntwo", ["tide"])), "and one line")


# --- What stands there ---


def rows_of(events: list[dict]) -> Iterator[tuple]:
    for e in events:
        yield (e["id"], e["ts"], e["kind"], e["actor"], e["source"], e["message_id"], e["instance_id"], e["body"], json.dumps(e["data"]))


def public(events: list[dict]) -> list[dict]:
    return [public_event((e["id"], e["ts"], "900000001", e["kind"], e["actor"], e["source"], e["message_id"], e["instance_id"], e["body"],
                          json.dumps(e["data"]))) for e in events]


def test_cases() -> None:
    print("\nWhat a conversation says now, by the cases of the app")
    for case in CASES["threads"]:
        now = ThreadFold()
        for row in rows_of(case["events"]):
            now.add(row)
        said = [{"id": i.event, "who": i.who, "text": "\n".join(p for p in i.parts if p.strip())} for i in now.everything()]
        check(said == case["said"], case["name"], said)
    check(all(case.get("public") == public(case["events"]) for case in CASES["threads"]), "the app reads the same events (else run this with --write)")
    for case in CASES["pieces"]:
        joined = join_pieces(OldMessage(m["id"], m["at"], m["from"], m["text"], tuple(OldPicture(n, 1, 1) for n in range(m["pictures"]))) for m in case["messages"])
        check([{"ids": [str(i) for i in t.ids], "text": t.text} for t in joined] == case["joined"], f"before the log: {case['name']}", joined)


def write_cases() -> None:
    for case in CASES["threads"]:
        case["public"] = public(case["events"])
    # No long dash as itself in a file of the app (test_app_build.py).
    CASES_FILE.write_text(json.dumps(CASES, ensure_ascii=False, indent=1).replace("\u2014", "\\u2014") + "\n", encoding="utf-8")


# --- The file ---


def test_store() -> None:
    print("\nThe file")
    file = TMP / "store.db"
    writer = search_store.Writer(file)
    with writer.whole():
        writer.put([Row(A, LOG, n, NOW, "owner" if n % 2 else "session", f"the tide of day {n}") for n in (3, 1, 2)])
        writer.put([Row(B, OLD, 900000000000000500, NOW - 50, "bot", "an old tide", (900000000000000500, 900000000000000501))])
    check(found(file, "tide") == [(A, LOG, 2), (A, LOG, 1), (A, LOG, 3), (B, OLD, 900000000000000500)] , "the newest first, and one second holds any number", found(file, "tide"))
    check(found(file, "tide", who="owner") == [(A, LOG, 1), (A, LOG, 3)] and found(file, "tide", threads=[B]) == [(B, OLD, 900000000000000500)] and found(file, "tide", threads=[]) == [],
          "only my words, and only in some conversations")
    with search_store.reading(file) as conn:
        first = next(search_store.candidates(conn, match(["tide"])))
        rest = list(search_store.candidates(conn, match(["tide"]), before=first.row))
        check(len(rest) == 3 and rest[-1].ids == (900000000000000500, 900000000000000501), "on from a place, and every message of an old text is known")
    with writer.whole():
        was = writer.forget(LOG, [1, 77])
        writer.put([Row(A, LOG, 1, NOW, "owner", "the moon of day 1")], was)
    check(len(was) == 1 and found(file, "moon") == [(A, LOG, 1)] and (A, LOG, 1) not in found(file, "tide"), "a text that changed is found by its new words only, in the same place")
    with writer.whole():
        was = writer.forget(LOG, [1])
        writer.put([Row(A, LOG, n, NOW, "owner", f"the comet of day {n}") for n in (0, 1, 4)], was)
    check(sorted(found(file, "comet")) == [(A, LOG, 0), (A, LOG, 1), (A, LOG, 4)], "one that comes in with it never takes that place", found(file, "comet"))
    with writer.whole():
        writer.forget_old(B)
    check(found(file, "old tide") == [], "an old conversation can go out whole")
    with contextlib.suppress(ZeroDivisionError), writer.whole():
        writer.forget(LOG, [2])
        _ = 1 / 0
    check((A, LOG, 2) in found(file, "tide"), "all or nothing")
    check(all(stat.S_IMODE(f.stat().st_mode) == 0o600 for f in search_store.files(file) if f.exists()), "only this user may read any of it")
    names = [f.name for f in search_store.files(Path("search.db"))]
    ignored = subprocess.run(["git", "check-ignore", *names, *(f"scratch/{n}" for n in names)], capture_output=True, text=True, check=False,
                             cwd=Path(__file__).resolve().parent.parent).stdout.split()
    check(len(ignored) == 8, "git ignores each of its names, in any folder", ignored)
    writer.close()
    check(search_store.remove(file) and not any(f.exists() for f in search_store.files(file)) and not search_store.remove(file), "and it can be thrown away")


# --- The thread that fills it ---


def some_talk(d: Data) -> None:
    m1, m2, m3 = d.message_id(), d.message_id(), d.message_id()
    d.say(A, "inbound", "Wanneer is de één na laatste **vergunningsaanvraag**?", msg=m1, message_ids=[m1])
    d.say(A, "progress", "Reading the tables", msg=m2, state="started", run="q-1")
    d.say(A, "result", "The harbour closes at noon", msg=m3, message_ids=[m3], run="q-1")
    d.say(B, "message", "Merged the lighthouse", ts=NOW + 5, msg=d.message_id())


def old_talk(thread: int, *texts: tuple[int, str], ago: float = 5_000_000.0) -> list[dict]:
    return [raw(id_at(NOW - ago + 10 * n, n), by, text) for n, (by, text) in enumerate(texts)]


def test_index() -> None:
    print("\nThe index follows the log")
    with data() as d:
        some_talk(d)
        index = d.index()
        check(index.state == State() and not d.file.exists(), "nothing happens before somebody asks")
        settle(index)
        check(index.state == State(None, True, "missing"), "after that it is ready, and says there is no copy of the old ones", index.state)
        check(found(d.file, "aanvraag") == [(A, LOG, 1)] and found(d.file, "één") == [(A, LOG, 1)] and found(d.file, "HARBOUR closes") == [(A, LOG, 3)], "half a word, without its accent, in capitals")
        check(found(d.file, "reading the tables") == [], "the states of a run are not in it")
        first = everything(d.file)

        d.say(A, "edit", "The harbour stays open", msg=str(900000000000000103))
        d.say(B, "inbound", "Thank you", msg=d.message_id())
        settle(index)
        check(found(d.file, "closes at noon") == [] and found(d.file, "stays open") == [(A, LOG, 3)] and found(d.file, "thank") == [(B, LOG, 6)], "an edit and a new message are in it the next time")
        d.say(A, "delete", msg=str(900000000000000103))
        settle(index)
        check(found(d.file, "stays open") == [] and found(d.file, "harbour") == [], "a delete takes it out")
        quiet = d.message_id()
        d.say(C, "message", "Looked at the sluice", msg=quiet, run="q-9")
        settle(index)
        before = found(d.file, "sluice")
        d.say(C, "nothing_new", runs=["q-9"])
        settle(index)
        check(before == [(C, LOG, 8)] and found(d.file, "sluice") == [], "and so does a check that found nothing new")
        ended(index)

        settle(index := d.index())
        reads = len(first) and everything(d.file)
        d.say(A, "edit", "Wanneer komt de brug?", msg=str(900000000000000101))
        settle(index)
        check(reads and found(d.file, "vergunningsaanvraag") == [] and found(d.file, "komt de brug") == [(A, LOG, 1)], "after a restart it goes on where it was, also with an edit of long ago")
        ended(index)

        # Every event one by one, or everything at once: the same index.
        step = everything(d.file)
        search_store.remove(d.file)
        settle(index := d.index())
        check(everything(d.file) == step, "built at once it is the same as step by step")
        ended(index)


def test_old() -> None:
    print("\nAnd the copy of the old conversations")
    with data() as d:
        some_talk(d)
        d.old(C, old_talk(C, (OWNER, "Is the **spring tide** on Monday?"), (ME, "First the tables"), (ME, "then the café")))
        d.old(D, old_talk(D, (OWNER, "Sent by hand"), ago=9_000_000), done=False)
        sent = str(id_at(NOW - 5_000_000 + 10, 1))
        settle(index := d.index())
        check(index.state == State(None, True, "partly"), "it says that one of them is not whole yet", index.state)
        check(len(found(d.file, "spring tide")) == 1 and found(d.file, "sent by hand") == [], "a whole one is in it, and the other one waits")
        check(found(d.file, "tide", who="owner") and not found(d.file, "tables", who="owner"), "the owner's words are known as such")
        read = d.inbox.read
        settle(index)
        check(d.inbox.read == read, "what did not change is not read again")
        settle(index, {C: {sent: "sent-here"}})
        d.old(D, old_talk(D, (OWNER, "Sent by hand"), ago=9_000_000))
        settle(index)
        check(found(d.file, "sent by hand") and index.state.old == "whole" and d.inbox.read == read + 1, "a copy that goes on is taken in, and only that one", d.inbox.read - read)
        d.old(D, old_talk(D, (OWNER, "Sent by hand"), (OWNER, "And by pigeon"), ago=9_000_000))
        with patched(older_store, batch=lambda *_a, **_kw: None):
            settle(index)
        check(index.state == State(None, True, "partly") and not found(d.file, "pigeon"), "one that can't be read now is said to be missing", index.state)
        settle(index)
        check(index.state.old == "whole" and found(d.file, "pigeon"), "and is taken in the next time", index.state)
        with contextlib.closing(sqlite3.connect(d.old_file, isolation_level=None)) as conn:
            conn.execute("DELETE FROM messages WHERE thread_id = ?", (D,))
            conn.execute("DELETE FROM threads WHERE id = ?", (D,))
        settle(index)
        check(found(d.file, "sent by hand") == [], "one that is gone from the copy goes out")
        d.old_file.write_bytes(b"not a database at all" * 500)
        settle(index)
        check(index.state.old == "missing" and found(d.file, "harbour"), "a copy that can't be read is said, and the log goes on", index.state)
        ended(index)


def test_trouble() -> None:
    print("\nWhat can be wrong with the file")
    with data() as d:
        some_talk(d)
        settle(index := d.index())
        ended(index)
        good = everything(d.file)
        for name, spoil in {
            "missing": lambda: search_store.remove(d.file),
            "missing, with what SQLite kept next to it": lambda: (d.file.unlink(), Path(f"{d.file}-wal").write_bytes(b"x" * 5000)),
            "empty": lambda: d.file.write_bytes(b""),
            "no database": lambda: d.file.write_bytes(b"something else " * 900),
            "cut in half": lambda: d.file.write_bytes(d.file.read_bytes()[:len(d.file.read_bytes()) // 2]),
            "of a newer version": lambda: version(d.file, 99),
            "half made": lambda: (search_store.remove(d.file), half(d.file)),
        }.items():
            spoil()
            with logged("bot.app_server.search_index") as lines:
                settle(index := d.index())
                ended(index)
            check(everything(d.file) == good and len(lines) <= 1, f"{name}: it is made again", lines)

        settle(index := d.index())
        search_store.remove(d.file)
        settle(index)
        check(everything(d.file) == good, "thrown away while it is open: made again as well")
        ended(index)

        d.log.close()
        for end in ("", "-wal", "-shm"):
            Path(f"{d.log_file}{end}").unlink(missing_ok=True)
        settle(index := d.index())
        check(not index.state.log and everything(d.file) == good, "without a log it says so, and keeps what it has")
        d.log = d.new_log()
        d.say(D, "message", "A log of its own", msg=d.message_id())
        def stuck(_file: Path) -> bool:
            raise PermissionError
        with patched(search_store, remove=stuck):
            settle(index)
        check(index.state.broken, "another log, and the index of the old one can't be taken away: it says so", index.state)
        with logged("bot.app_server.search_index") as lines:
            settle(index)
        check(not index.state.broken and everything(d.file) == [(D, LOG, 1, "", "bot")] and len(lines) == 1, "another log is another index", lines)
        ended(index)

    with data() as d:
        some_talk(d)
        settle(index := d.index())
        d.say(B, "message", "The ferry is late", msg=d.message_id())
        was, search_store.WRITE_TIMEOUT_SECS = search_store.WRITE_TIMEOUT_SECS, 0.05
        ended(index)
        index = d.index()
        with contextlib.closing(sqlite3.connect(d.file, isolation_level=None)) as other, logged("bot.app_server.search_index") as lines:
            other.execute("BEGIN IMMEDIATE")
            settle(index)
            settle(index)
            check(index.state.broken and len(lines) == 1 and found(d.file, "harbour"), "a file that is locked: it says so once, and what is in it counts", lines)
            other.execute("ROLLBACK")
        settle(index)
        check(not index.state.broken and found(d.file, "ferry"), "and at a later question it goes on")
        d.say(B, "message", "The quay is full " * 4000, msg=d.message_id())
        index._writer.conn.execute(f"PRAGMA max_page_count = {index._writer.conn.execute('PRAGMA page_count').fetchone()[0] + 2}")
        for n in range(200):
            d.say(C, "message", f"Barrel {n} " + "".join(random.Random(n).choices("abcdefgh ", k=3000)), msg=d.message_id())
        settle(index)
        check(index.state.broken and found(d.file, "ferry"), "a full disk: the same", index.state)
        settle(index)
        check(not index.state.broken and len(found(d.file, "barrel")) == 200, "with room again it goes on by itself")
        search_store.WRITE_TIMEOUT_SECS = was
        ended(index)


def version(file: Path, number: int) -> None:
    with contextlib.closing(sqlite3.connect(file)) as conn:
        conn.execute(f"PRAGMA user_version = {number}")


def half(file: Path) -> None:
    with contextlib.closing(sqlite3.connect(file)) as conn:
        conn.execute("CREATE TABLE said (row INTEGER PRIMARY KEY)")


def many(d: Data, threads: int = 60) -> None:
    """Enough to be busy with for a second or so."""
    some = random.Random(4)
    pool = "tide moon harbour lighthouse ferry sluice almanac barrel quay noon spring water table height".split()
    say = lambda k: " ".join(some.choices(pool, k=k))  # noqa: E731
    d.log.execute("BEGIN")
    for n in range(1500):
        d.say(A + n % 40, ("inbound", "result", "message")[n % 3], say(80), ts=NOW + n, msg=d.message_id())
    d.log.execute("COMMIT")
    for n in range(threads):
        d.old(B + 1000 + n, old_talk(0, *((OWNER if i % 2 else ME, say(60)) for i in range(40)), ago=5_000_000 + 1000 * n))


def test_stops() -> None:
    print("\nA stop and a kill, wherever it is")
    with data() as d:
        many(d)
        began = time.monotonic()
        settle(index := d.index())
        whole = time.monotonic() - began
        good = everything(d.file)
        ended(index)
        slowest = 0.0
        for n in range(12):
            search_store.remove(d.file) if n % 3 == 0 else None
            index = d.index()
            index.wake({})
            time.sleep(whole * n / 12)
            slowest = max(slowest, ended(index))
        check(slowest < 0.5, f"a stop takes {slowest * 1000:.0f} ms at most, out of {whole:.1f} s of work")
        check(index.wake({}) is not None and not index._thread.is_alive(), "and nothing starts it again")
        settle(index := d.index())
        check(everything(d.file) == good, "after twelve stops it is the same index")
        ended(index)

        search_store.remove(d.file)
        for n in range(8):
            child = subprocess.Popen([sys.executable, __file__, "--fill", str(d.folder)], stdout=subprocess.PIPE)
            child.stdout.readline()
            time.sleep(0.02 + whole * n / 8)
            child.send_signal(signal.SIGKILL)
            child.wait()
        settle(index := d.index())
        check(everything(d.file) == good, "after eight kills as well")
        with search_store.reading(d.file) as conn:
            words_ = conn.execute("SELECT count(*) FROM words").fetchone()[0]
            check(words_ == len(good), "with a text for every row", (words_, len(good)))
        ended(index)
        child = subprocess.run([sys.executable, __file__, "--fill-and-end", str(d.folder)], timeout=20, check=False)
        check(child.returncode == 0, "the process can end while it is busy")


def fill(folder: Path, *, end: bool) -> None:
    config.DATA_DIR = folder
    d = object.__new__(Data)
    d.log_file, d.file, d.inbox = folder / "events.db", folder / "search.db", searched.Inbox()
    if end:
        search_store.remove(d.file)
    index = d.index()
    index.wake({})
    print("on it", flush=True)
    if not end:
        time.sleep(60)


def test_folds() -> None:
    print("\nReading a conversation again")
    with data() as d:
        some_talk(d)
        folds = Folds(EventReader(d.log_file), room=1)
        first = folds.get(A)
        check(first.said(1).parts[0].startswith("Wanneer") and folds.get(A) is first, "one that was just read is still there")
        d.say(A, "edit", "Later words", msg=str(900000000000000101))
        check(folds.get(A).said(1).parts[0] == "Later words", "and brought up to date first")
        folds.get(B)
        check(list(folds._folds) == [B], "no more than there is room for")


def test_private() -> None:
    print("\nWhat never goes in")
    with data() as d:
        hidden = "cedar-Quill-77-marble-Osprey"
        vault.add(hidden, "ALMANAC_KEY")
        d.say(A, "message", f"The word is {hidden} today", msg=d.message_id())
        d.old(C, old_talk(C, (OWNER, "An old one")))
        settle(index := d.index())
        ended(index)
        check(found(d.file, "the word is") and not found(d.file, "marble-Osprey") and not found(d.file, "quill"), "a stored secret does not, though it stands in the log")


class Known:
    """What a search asks of ``World``: which sessions there are and what they are called."""

    def __init__(self, **sessions: tuple[int, str, str]) -> None:
        self.sessions = {str(tid): (title, repo) for tid, title, repo in sessions.values()}
        self.log_on = True

    def newest(self, project: str | None) -> list[str]:
        return [t for t, (_, repo) in self.sessions.items() if project in (None, repo)]

    def projects(self) -> list[str]:
        return sorted({repo for _, repo in self.sessions.values()})

    def title(self, tid: str) -> str:
        return self.sessions[tid][0]

    def repo_of(self, tid: str) -> str:
        return self.sessions[tid][1]

    def state_of(self, tid: str) -> str:
        return "done"

    def summaries(self, ids: list[str]) -> list[dict]:
        return [{"id": t, "title": self.title(t)} for t in ids]

    def has_thread(self, tid: str) -> bool:
        return tid in self.sessions


def test_check() -> None:
    print("\nThe check with random sentences")
    letters, rng = "abcdefghijklmnopqrstuvwxyz", random.Random(4)
    vocabulary = ["".join(rng.choices(letters, k=rng.randint(3, 10))) for _ in range(400)]

    def text() -> str:
        return " ".join(rng.choices(vocabulary, k=rng.randint(4, 60)))

    def check_(*argv: str) -> tuple[int, str]:
        out = io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
            code = search_check.command(list(argv), d.folder, owner=OWNER, get_ready=lambda _state: 1)
        return code, out.getvalue()

    def steady(output: str) -> list[str]:
        return [line_ for line_ in output.splitlines() if " ms" not in line_]

    with data() as d:
        d.folder.joinpath("state.json").write_text(json.dumps({"platform_state": {"discord": {"forum_projects": {"almanac": {
            "repo_name": "almanac", "forum_channel_id": "900000000000000050", "threads": {
                str(t): {"thread_id": str(t), "topic": "Harbour lamps"} for t in (A, B, C)}}}}}}))
        check(check_()[0] == 2, "without an index it refuses")
        for n in range(60):
            d.say(A if n % 2 else B, "inbound" if n % 3 else "result", text(), ts=NOW + n, msg=d.message_id())
        for n, thread in enumerate((B, C, D)):
            d.old(thread, old_talk(thread, *((rng.choice((ME, OWNER)), text()) for _ in range(40)), ago=6_000_000.0 + 9_000 * n))
        index = d.index()
        settle(index)
        ended(index)
        was = d.file.read_bytes()
        code, output = check_("60", "--seed", "5")
        check(code == 0 and "60 found and opened" in output and "30 of 30 sentences from before it" in output, "everything is found", (code, output))
        check(search_check.NOT_OPENED in output, "a session the app does not open is counted apart", output)
        check(not [w for w in [*vocabulary, "Harbour", "almanac"] if w in output.split()], "no word of anybody and no title in what it says")
        check(steady(check_("60", "--seed", "5")[1]) == steady(output) != steady(check_("60", "--seed", "6")[1]), "the same seed takes the same sentences")
        check(d.file.read_bytes() == was, "the index is only read")

        for _ in range(60):
            d.say(A, "inbound", text(), ts=NOW + 99)
        code, output = check_("40", "--seed", "5")
        check(code == 3 and search_check.NOT_INDEXED in output and "WRONG" not in output, "what came in later is not a fault", (code, output))
        with contextlib.closing(sqlite3.connect(d.file)) as conn, conn:
            conn.execute("DELETE FROM said WHERE thread = ?", (B,))
        code, output = check_("40", "--seed", "5")
        check(code == 1 and f"WRONG  session {B}, place " in output and f"session {A}" not in output, "a hole in the index is found", (code, output))
        with patched(EventReader, page=lambda *_a, **_k: SimpleNamespace(events=[])):
            check("not on the page around it" in check_("10")[1], "and a page without it")
        with patched(search_check.Check, look=lambda _s: (_ for _ in ()).throw(ValueError("a secret word"))):
            code, output = check_()
            check(code == 1 and "ValueError" in output and "secret" not in output, "when it breaks it says only what kind", output)


KNOWN = {"a": (A, "The harbour plan", "almanac"), "b": (B, "Lighthouse", "almanac"), "c": (C, "Café tables", "atlas"), "d": (D, "Weather", "atlas")}


@contextlib.contextmanager
def searching(d: Data) -> Iterator[Any]:
    """``ask(words, ...)`` on a search of its own. Every question sees what is new."""
    search, world_ = Search(d.file, d.log_file, d.inbox), Known(**KNOWN)
    loop = asyncio.new_event_loop()

    def ask(question: str, *, device: str = "phone", settled: bool = True, **kw: Any) -> dict:
        async def go() -> dict:
            if settled:
                await asyncio.to_thread(settle, search._index, d.inbox.sent)
            return await search.ask(device, Question(question, **kw), world_)
        return loop.run_until_complete(go())

    ask.search, ask.world, ask.loop = search, world_, loop
    try:
        yield ask
    finally:
        loop.run_until_complete(search.stop())
        loop.close()


def places_in(answer: dict) -> list[str]:
    return [hit["place"] for group in answer["found"] for hit in group["hits"]]


def shown(hit: dict) -> str:
    return "".join(f"[{p['text']}]" if p.get("marked") else p["text"] for p in hit["line"])


def test_question() -> None:
    print("\nA question and its answer")
    with data() as d:
        some_talk(d)
        d.old(C, old_talk(C, (OWNER, "Is the **spring tide** on Monday?"), (ME, "First the tables"), (FRIEND, "A guest of the harbour")))
        with searching(d) as ask:
            got = ask("AANVRAAG laatste")
            check(places_in(got) == ["1"] and got["found"][0]["thread"] == str(A) and got["found"][0]["title"] == "The harbour plan"
                  and got["found"][0]["repo"] == "almanac" and got["cursor"] is None, "in capitals, in another order, half a word", got)
            hit = got["found"][0]["hits"][0]
            check(shown(hit) == "Wanneer is de één na [laatste] vergunnings[aanvraag]?" and hit["from"] == "owner" and hit["at"] == NOW, "the line, with the words marked and no markup", hit)
            check(got["state"] == {"names_only": False, "reading": None, "older": "whole", "log": True, "stopped": False, "trouble": False}, "and how the search is doing", got["state"])
            got = ask("harbour")
            check([(g["thread"], [h["from"] for h in g["hits"]]) for g in got["found"]] == [(str(A), ["session"]), (str(C), ["guest"])], "both stores, the newest first, and a guest is one", got["found"])
            check(places_in(got)[1] == f"old-{id_at(NOW - 5_000_000 + 20, 2)}" and [s["id"] for s in got["sessions"]] == [str(A)], "the place of an old one, and the session with that name", places_in(got))
            check([g["thread"] for g in ask("harbour", project="atlas")["found"]] == [str(C)] and ask("harbour", project="nowhere")["found"] == [], "in one project")
            check(places_in(ask("de", mine=True)) == [] and places_in(ask("harbour", mine=True)) == [] and places_in(ask("tide", mine=True)), "only the owner's words")
            check(places_in(ask("harbour", thread=str(C))) and not ask("harbour", thread=str(C))["sessions"], "in one session")
            got = ask("cafe")
            check([s["id"] for s in got["sessions"]] == [str(C)] and ask("atlas")["projects"] == ["atlas"] and ask("atlas")["sessions"] == [], "names without an accent, and of a project", got)
            check([s["id"] for s in ask("weather atlas")["sessions"]] == [str(D)], "a name together with its project")
            got = ask("de")
            check(got["state"]["names_only"] and got["found"] == [], "two letters are looked for in names only, and it says so", got)
            check(places_in(ask("de laatste")) == ["1"] and not places_in(ask("ok laatste")), "next to a longer word they count")
            for odd in ("", "   ", "\"'()[]{}*", "NEAR(a b)", "harbour OR lighthouse", "\"", "text:harbour", "-harbour", "a" * 10_000, "\0", "har\0bour",
                        "🌊", "🌊🌊🌊🌊", "שלום עולם", "\u202eharbour", "%", "' OR 1=1 --", "\ud800"):
                got = ask(odd)
                check(isinstance(got["found"], list), f"an answer and no error: {ascii(odd)[:24]}")
            check(places_in(ask("harbour OR lighthouse")) == [] and places_in(ask('"harbour"*')) and places_in(ask("har\0bour")), "nothing is an operator")


def test_as_it_is_now() -> None:
    print("\nWhat was found is read again")
    with data() as d:
        some_talk(d)
        old = old_talk(C, (OWNER, "Is the spring tide on Monday?"), (ME, "First the tables"), (OWNER, "And the ferry"))
        d.old(C, old)
        hidden = "maple-Inkpot-58-granite-Heron"
        d.say(B, "message", f"The word is {hidden} today", msg=d.message_id())
        with searching(d) as ask:
            check(all(places_in(ask(w)) for w in ("closes", "ferry", hidden)), "there at first", [places_in(ask(w)) for w in ("closes", "ferry", hidden, "today")])
            # From here on the index is behind.
            with patched(ask.search._index, wake=lambda sent: 0):
                def now(question: str, **kw: Any) -> dict:
                    return ask(question, settled=False, **kw)

                d.say(A, "edit", "The harbour stays open", msg=str(900000000000000103))
                check(not places_in(now("closes")), "edited away is not found")
                d.say(A, "delete", msg=str(900000000000000103))
                check(not places_in(now("harbour")), "nor what was deleted")
                m = d.message_id()
                vault.add(hidden, "ALMANAC_KEY")
                got = now("today")
                check(places_in(got) and "Inkpot" not in json.dumps(got), "a key that was stored later is not shown", got)
                for part in (hidden, "maple-Inkpot", "granite-heron", f"word {hidden}"):
                    got = now(part)
                    check(got["found"] == [] and got["state"] == now("nothing like it")["state"], f"nor said to be there: {part[:6]}")
                vault.forget("ALMANAC_KEY")
                with contextlib.closing(sqlite3.connect(d.old_file, isolation_level=None)) as conn:
                    conn.execute("UPDATE messages SET purged = 1, body = '{}' WHERE id = ?", (int(old[2]["id"]),))
                check(not places_in(now("ferry")) and places_in(now("spring")), "an old one that was purged is gone at once")
                del ask.world.sessions[str(C)]
                check(not places_in(now("spring")), "a session the app can't open gives nothing")
                ask.world.sessions[str(C)] = ("Café tables", "atlas")
                d.say(C, "message", "Went on", ts=NOW - 5_000_000 - 5, msg=m)
                check(not places_in(now("spring")), "what is in the log as well is not an old one")
                ask.world.log_on = False
                got = now("laatste harbour")
                check(got["found"] == [] and got["state"]["log"] is False and now("harbour")["sessions"], "with no log to read, only names", got["state"])


def answers(thread: int, *talk: str | tuple[int, str], ago: float = 5_000_000.0) -> list[dict]:
    """An old conversation, a message a second. ``run`` is the card of a run at work,
    and a text without a person is the bot's, as Discord has them both."""
    return [raw(id_at(NOW - ago + n, n), ME, embeds=[world.status()]) if what == "run"
            else raw(id_at(NOW - ago + n, n), *((ME, what) if isinstance(what, str) else what))
            for n, what in enumerate(talk)]


def test_answers_in_pieces() -> None:
    print("\nAn old answer that only its place tells")
    long = "tide " * 390
    asked = (OWNER, "And the next one?")

    def hit(ask: Any, question: str) -> tuple | None:
        found_ = ask(question)["found"]
        return (found_[0]["hits"][0]["from"], found_[0]["hits"][0]["place"]) if found_ else None

    def place(messages: list[dict], n: int) -> str:
        return f"old-{messages[n]['id']}"

    talks = {
        "right after the card of its run": (["run", f"Amber opens {long}", f"{long} then bronze", asked], 1, ("amber", "bronze")),
        "with something between the pieces": (["run", f"Amber opens {long}", "run", f"{long} then bronze", asked], 1, ("amber", "bronze")),
        "at the top of a conversation, without a card": ([f"Amber opens {long}", f"{long} then bronze", asked], 0, ("amber", "bronze")),
        "at the end of a conversation": ([asked, "run", f"Amber opens {long}", f"{long} then bronze"], 2, ("amber", "bronze")),
        "in one piece": ([asked, "run", "Amber opens at twelve", asked], 2, ("amber", "twelve")),
        "in twenty pieces": (["run", f"Amber opens {long}", *[long] * 18, f"{long} then bronze", asked], 1, ("amber", "bronze")),
        "right after another one": (["run", "The quay is dry", asked, "run", f"Amber opens {long}", f"{long} then bronze", "run", "The quay is wet"],
                                    4, ("amber", "bronze")),
    }
    for name, (talk, first, words_) in talks.items():
        with data() as d:
            some_talk(d)
            d.old(C, messages := answers(C, *talk))
            with searching(d) as ask:
                got = [hit(ask, word) for word in words_]
                who = "bot" if "without a card" in name else "session"
                check(got == [(who, place(messages, first))] * 2, name, got)

    # A page reads on from the card, so the answer has to be the session's there as well.
    with data() as d:
        some_talk(d)
        d.old(C, messages := answers(C, "run", "A word nobody wants", "run", f"Amber opens {long}", f"{long} then bronze", asked))
        with searching(d) as ask:
            def purge(n: int) -> None:
                with contextlib.closing(sqlite3.connect(d.old_file, isolation_level=None)) as conn:
                    conn.execute("UPDATE messages SET purged = 1, body = '{}' WHERE id = ?", (int(messages[n]["id"]),))
                search_store.remove(d.file)     # as the purge does

            purge(1)
            check(hit(ask, "amber") == hit(ask, "bronze") == ("session", place(messages, 3)) and not hit(ask, "nobody"), "next to a purged message")
            settle(ask.search._index, d.inbox.sent)
            with patched(ask.search._index, wake=lambda sent: 0), contextlib.closing(sqlite3.connect(d.old_file, isolation_level=None)) as conn:
                conn.execute("UPDATE messages SET purged = 1, body = '{}' WHERE id = ?", (int(messages[4]["id"]),))
                check(ask("amber", settled=False)["found"] == [], "and one with a piece that was purged is no find, before the index knows")


def test_pages() -> None:
    print("\nMore of it")
    with data() as d:
        for n in range(400):
            d.say(A, "message", f"tide number {n}", ts=NOW + n, msg=d.message_id())
        for n in range(30):
            d.say(B, "message", f"tide at the lighthouse {n}", ts=NOW + 395 - 9 * n, msg=d.message_id())
        d.old(C, old_talk(C, *((OWNER, f"tide of long ago {n}") for n in range(2))))
        d.old(D, old_talk(D, *((OWNER, f"tide and weather {n}") for n in range(3)), ago=9_000_000))
        with searching(d) as ask:
            got = ask("tide")
            check([(g["thread"], len(g["hits"]), g["more"]) for g in got["found"]] == [(str(A), 3, True), (str(B), 3, True), (str(C), 2, False), (str(D), 3, False)]
                  and got["cursor"] is None, "three of a session, and that there is more in it", [(g["thread"], len(g["hits"]), g["more"]) for g in got["found"]])
            seen, cursor, rounds = [], None, 0
            while rounds == 0 or cursor:
                got = ask("tide", thread=str(A), cursor=cursor)
                seen += places_in(got)
                cursor, rounds = got["cursor"], rounds + 1
                if rounds == 3:
                    d.say(A, "message", "tide that comes in between", ts=NOW + 900, msg=d.message_id())
            check(len(seen) == 400 == len(set(seen)) and seen == sorted(seen, key=int, reverse=True) and rounds == 20,
                  "all of one session, a page at a time, each once and also when something comes in", (len(seen), rounds))
            with patched(search_mod, PAGE=5):
                first = ask("tide")
                second = ask("tide", cursor=first["cursor"])
                third = ask("tide", cursor=second["cursor"])
            check([len(places_in(p)) for p in (first, second, third)] == [5, 5, 3] and third["cursor"] is None
                  and len({p for page in (first, second, third) for p in places_in(page)}) == 13, "a session that was left out stays out on the next page",
                  [(p["cursor"], places_in(p)) for p in (first, second, third)])
            check(second["sessions"] == [] and ask("lighthouse", cursor=str(2**62))["sessions"] == [], "names only the first time")
            for bad in ("x", "1~", "-1", "1~2~x", "٣", "1" * 30, ""):
                check(raises(BadPlace, ask, "tide", cursor=bad), f"not a place: {bad[:6]!r}")
            check(ask("tide", cursor="0")["found"] == [], "and one before everything")

            # Out of time, and on from there.
            with patched(search_mod, LOOK_SECS=0.0):
                got = ask("tide", thread=str(A))
            check(got["state"]["stopped"] and got["cursor"] and not places_in(got), "when the time is up it says so", got["state"])
            check(len(places_in(ask("tide", thread=str(A), cursor=got["cursor"]))) == 20, "and goes on from there")

            # Only the newest question of a device counts.
            async def race() -> list:
                world_ = ask.world
                asks = [asyncio.ensure_future(ask.search.ask("phone", Question(w), world_)) for w in ("t", "ti", "tid", "tide")]
                asks.append(asyncio.ensure_future(ask.search.ask("tablet", Question("lighthouse"), world_)))
                return await asyncio.gather(*asks, return_exceptions=True)
            got = ask.loop.run_until_complete(race())
            check([type(g) for g in got] == [Superseded] * 3 + [dict] * 2 and places_in(got[3]) and not ask.search._turns, "a newer question ends the older one, and nobody else's", [type(g).__name__ for g in got])


def test_purge() -> None:
    print("\nTaking something out")
    word = "beacon-" + "Marble5520"
    vault.add(word, "BEACON")  # So it can be named below, and unknown while it is read in.
    vault.forget("BEACON")

    def scene_() -> None:
        for name in (d.log_file, d.old_file, d.file):
            search_store.remove(name)
        d.log = d.new_log()
        d.event = d.say(A, "inbound", f"the {word} is lit", ts=NOW + 1)
        d.say(A, "result", "the harbour is quiet", ts=NOW + 2)
        d.message = old_talk(B, (OWNER, f"an old {word}"), (ME, "an old harbour"))
        d.old(B, d.message)

    def purge(**kw: Any) -> int:
        d.log.close()
        with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
            return event_log_purge.run(d.log_file, d.folder, **{"yes": True, **kw})

    def there(words_: str) -> set[int]:
        with searching(d) as ask:
            return {int(group["thread"]) for group in ask(words_)["found"]}

    with data() as d:
        for name, left, wanted in (("by name", set(), lambda: {"secret": "BEACON"}), ("by event", {B}, lambda: {"event": d.event}),
                                   ("by message", {A}, lambda: {"message": int(d.message[0]["id"])})):
            scene_()
            both = there("marble5520")
            vault.add(word, "BEACON")
            try:
                check(both == {A, B} and purge(yes=False, ask=lambda _q: "no", **wanted()) == 1 and d.file.exists(), f"{name}: a no leaves the index")
                at_the_time = []
                real = (event_log_purge._empty_rows, event_log_purge._empty_older)
                with patched(event_log_purge, _empty_rows=lambda *a: (at_the_time.append(d.file.exists()), real[0](*a))[1],
                             _empty_older=lambda *a: (at_the_time.append(d.file.exists()), real[1](*a))[1]):
                    code = purge(**wanted())
                check(code == 0 and at_the_time and not any(at_the_time) and not any(f.exists() for f in search_store.files(d.file)),
                      f"{name}: the index is gone before anything is emptied", (code, at_the_time))
            finally:
                vault.forget("BEACON")
            check(there("marble5520") == left and there("harbour") == {A, B}, f"{name}: made again without it, and the rest is there")

        def fails(*_a: object) -> None:
            raise sqlite3.OperationalError("disk I/O error")

        scene_()
        there("marble5520")
        vault.add(word, "BEACON")
        try:
            with patched(event_log_purge, _empty_older=fails):
                check(purge(secret="BEACON") == 3 and not d.file.exists(), "stopped halfway: no index")
        finally:
            vault.forget("BEACON")
        check(there("marble5520") == {B}, "and a search finds what is still there, so it says what is true")

        scene_()
        there("marble5520")
        with patched(search_store, remove=lambda _f: (_ for _ in ()).throw(PermissionError(13, "no"))):
            check(purge(event=d.event) == 2, "an index that can't be removed: nothing is emptied")
        check(there("marble5520") == {A, B}, "and it is all still there")


def test_question_trouble() -> None:
    print("\nA question while something is wrong")
    with data() as d:
        some_talk(d)
        with logged("bot.app_server.search") as lines, searching(d) as ask:
            check(places_in(ask("harbour")), "found first")
            with patched(ask.search._index, wake=lambda sent: 0):
                search_store.remove(d.file)
                got = ask("harbour", settled=False)
                check(got["found"] == [] and [s["id"] for s in got["sessions"]] == [str(A)], "with no file: the names", got["state"])
                d.file.write_bytes(b"SQLite format 3\0" + b"\1" * 9000)
                got = ask("harbour", settled=False)
                check(got["found"] == [] and got["state"]["trouble"], "a damaged one: the names, and that something is wrong", got["state"])
                search_store.remove(d.file)
            check(places_in(ask("harbour")), "and at the next look it is made again")
            d.log.close()
            for name in d.folder.glob("events.db*"):
                name.unlink()
            got = ask("harbour", settled=False)
            check(got["found"] == [] and got["state"]["log"] is False, "without a log", got["state"])
        check(lines and not any("harbour" in line_.lower() for line_ in lines), "no line in the bot's log says what was looked for", lines)
    with data() as d, searching(d) as ask:
        check(ask("tide")["found"] == [], "an empty log")


def main() -> int:
    if sys.argv[1:2] in (["--fill"], ["--fill-and-end"]):
        fill(Path(sys.argv[2]), end=sys.argv[1] == "--fill-and-end")
        return 0
    if sys.argv[1:] == ["--write"]:
        write_cases()
        return 0
    try:
        for test in (test_fold, test_line, test_cases, test_store, test_folds, test_index, test_old, test_trouble, test_private,
                     test_question, test_as_it_is_now, test_answers_in_pieces, test_pages, test_purge, test_check, test_question_trouble, test_stops):
            try:
                test()
            except Exception:
                traceback.print_exc()
                check(False, f"{test.__name__} ran to its end")
    finally:
        shutil.rmtree(TMP, ignore_errors=True)
    print(f"\n{COUNT[0] - len(FAILS)} of {COUNT[0]} passed" + (f", {len(FAILS)} FAILED: {FAILS}" if FAILS else ""))
    return bool(FAILS)


if __name__ == "__main__":
    sys.exit(main())
