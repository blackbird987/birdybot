#!/usr/bin/env python3
"""Harness for the search: the fold, what a conversation says now, the index and
its thread.

Every name, word and id is invented, and nothing here opens a file of the owner's.
Run: ``python scripts/test_search.py`` (``--write`` after a change to the cases that
the app reads too). Design note: ``docs/design/search.md``.
"""

from __future__ import annotations

import _bootstrap  # noqa: F401

import contextlib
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

import _older_world as world
import _search_world as searched
from _older_world import ME, OWNER, raw
from _search_world import NOW, Data, ended, id_at, settle

from bot import config, keyfiles, vault

TMP = Path(tempfile.mkdtemp(prefix="search-"))
config.DATA_DIR = TMP / "data"
config.DATA_DIR.mkdir()
config.VAULT_DIR = TMP / "vault"
keyfiles.CONFIG_DIR = TMP / "config"
keyfiles.RECHECK_SECONDS = 0.0

from bot.app_server import search_index, search_words  # noqa: E402
from bot.app_server.events import EventReader, public_event  # noqa: E402
from bot.app_server.inbox import OldMessage, OldPicture  # noqa: E402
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
        with logged("bot.app_server.search_index") as lines:
            settle(index)
        check(everything(d.file) == [(D, LOG, 1, "", "bot")] and len(lines) == 1, "another log is another index", lines)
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


def main() -> int:
    if sys.argv[1:2] in (["--fill"], ["--fill-and-end"]):
        fill(Path(sys.argv[2]), end=sys.argv[1] == "--fill-and-end")
        return 0
    if sys.argv[1:] == ["--write"]:
        write_cases()
        return 0
    try:
        for test in (test_fold, test_line, test_cases, test_store, test_folds, test_index, test_old, test_trouble, test_private, test_stops):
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
