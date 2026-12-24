#!/usr/bin/env python3
"""Harness for the Live page: the format, the reader, the checker and the guide.

What the server answers over HTTP is in ``test_app_server.py``, a session that is
started from the page is in ``test_app_inbox.py``. Here:

1. The validator (``bot/live_page.py``): each kind, each limit, and files that
   try to break it. Whatever comes in, it answers, and never with a value.
2. The reader (``bot/app_server/live_page.py``): nothing outside the project is
   opened, a key is hidden in every field, a coin's name is not, and a key that
   is learned later is hidden as well.
3. The command the agent of a project uses (``scripts/live_page.py``), run with
   the plain ``python3`` from a folder of its own.
4. The guide: every example passes.
5. The kinds are the same in the validator, the contract, the app and the guide.
6. Which sessions are pointed at the guide.

Everything in here is invented. Design note: ``docs/design/live-page.md``.
"""
from __future__ import annotations

import _bootstrap  # noqa: F401  -- relaunches under .venv if deps are missing

import ast
import contextlib
import json
import math
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from bot import config, live_page  # noqa: E402
from bot.app_server import live_page as reader  # noqa: E402
from bot.claude.runner import prompt_build  # noqa: E402
from bot.platform import redact  # noqa: E402

NOW = 1_798_000_000.0
SCRIPT = ROOT / "scripts" / "live_page.py"
FAILS: list[str] = []


def check(cond: bool, label: str, detail: object = "") -> None:
    print(f"{'PASS' if cond else 'FAIL'}  {label}" + (f"\n      {detail}" if detail and not cond else ""))
    if not cond:
        FAILS.append(label)


def card(*blocks: object, **over: object) -> dict:
    return {"v": 1, "title": "Berths", "updated_at": NOW - 60, "every": 300, "blocks": list(blocks)} | over


TEXT = {"kind": "text", "text": "Fine"}


def judge(value: object, **kwargs) -> live_page.Checked:
    text = value if isinstance(value, str) or value is None else json.dumps(value)
    return live_page.check("berths", text, now=NOW, **kwargs)


def rows(*items: dict, **over: object) -> dict:
    return {"kind": "list", "rows": list(items)} | over


def row(n: int = 1, **over: object) -> dict:
    return {"id": f"r{n}", "title": f"Ship {n}"} | over


# --- 1. The validator ----------------------------------------------------------


def test_kinds() -> None:
    whole = card(
        {"kind": "stats", "title": "Today", "stats": [{"value": "14", "label": "ships in", "tone": "ok"}, {"value": "3", "label": "free"}]},
        {"kind": "chart", "form": "bars", "prefix": "$", "suffix": " net", "decimals": 2, "caption": "A week.",
         "points": [{"label": "Mon", "value": -1.5}, {"label": "Tue", "value": None}, {"label": "Wed", "value": 0}]},
        rows(row(1, tag="12 m", text="Too deep", value="left", at=NOW - 5, tone="problem", detail=[
            TEXT, rows(row(1, tone="off"))]), row(2), total=48, empty="None today"),
        {"kind": "status", "word": "Open", "tone": "ok", "text": "Both gates", "at": NOW - 90},
        TEXT, {"kind": "link", "label": "The tide table", "url": "https://tides.example/harbor?day=1#low"},
        scope="today", order=2)
    found = judge(whole)
    check(not found.problems and not found.notes, "a card with every kind has nothing wrong", (found.problems, found.notes))
    made = found.card
    check([b["kind"] for b in made["blocks"]] == ["stats", "chart", "list", "status", "text", "link"], "all blocks are there, in order")
    check((made["title"], made["scope"], made["order"], made["every"], made["problem"]) == ("Berths", "today", 2, 300, None),
          "the head is as written")
    stats, chart, items, status, _, link = made["blocks"]
    check(stats["stats"][1] == {"value": "3", "label": "free", "tone": None}, "what is left out is null", stats)
    check([p["value"] for p in chart["points"]] == [-1.5, None, 0], "a gap stays a gap and zero stays zero")
    check((chart["prefix"], chart["suffix"]) == ("$", " net"), "the space in a suffix stays")
    check(items["rows"][0]["detail"][1]["rows"][0]["tone"] == "off" and items["rows"][1]["detail"] is None, "a detail has blocks of its own")
    check((items["total"], items["empty"], status["at"], link["title"]) == (48, "None today", NOW - 90, None), "the other fields too")
    check(judge(rows() | {"v": 1}).problems != [], "a block is not a card")
    check(not judge(card(rows(empty="No ship"))).problems, "a list may be empty")
    check(not judge(card({"kind": "chart", "form": "line", "points": []})).problems, "and so may a chart")
    check(judge(card(TEXT, every=None)).card["every"] is None, "every may be null")
    check(not judge("\ufeff" + json.dumps(card(TEXT))).problems, "a byte order mark is not a problem")


def test_limits() -> None:
    def problems(*blocks: object, **over: object) -> str:
        return "; ".join(judge(card(*blocks, **over)).problems)

    many = judge(card(*[TEXT] * 13))
    check(len(many.card["blocks"]) == 12 and "takes 12" in many.problems[0], "12 blocks in a card", many.problems)
    stats = judge(card({"kind": "stats", "stats": [{"value": "1", "label": "a"}] * 13}))
    check(len(stats.card["blocks"][0]["stats"]) == 12 and "takes 12" in stats.problems[0], "12 figures in a block")
    long = judge(card(rows(*[row(n) for n in range(230)])))
    made = long.card["blocks"][0]
    check((len(made["rows"]), made["total"], long.problems) == (200, 230, []), "200 rows, and total says how many there were")
    check("first 200" in long.notes[0], "with a warning for whoever writes it", long.notes)
    check(judge(card(rows(*[row(n) for n in range(230)], total=900))).card["blocks"][0]["total"] == 900, "a total of its own is kept")
    chart = judge(card({"kind": "chart", "form": "line", "points": [{"label": str(n), "value": n} for n in range(410)]}))
    points = chart.card["blocks"][0]["points"]
    check(len(points) == 400 and points[-1]["value"] == 409 and points[0]["value"] == 10, "400 points, and the newest are kept")
    check("only the last are shown" in chart.problems[0], "and it says so", chart.problems)
    wide = judge(card(TEXT, title="x" * 99))
    check(len(wide.card["title"]) == 60 and wide.card["title"].endswith("…") and "is cut" in wide.notes[0], "a long text is cut")
    check("bigger than 256 KB" in problems({"kind": "text", "text": "x" * live_page.MAX_BYTES}), "256 KB in a file")
    check(problems(rows(row(1), row(1))) == "blocks[0].rows[1].id is used by an earlier row too", "an id only once")
    check("used by an earlier row" in problems(rows(row(1)), rows(row(1))), "also in another list of the card")
    check(problems(rows(row(1, detail=[rows(row(1))]), row(2, detail=[rows(row(1))]))) == "", "a list in a detail counts by itself")
    check("one level too deep" in problems(rows(row(1, detail=[rows(row(1, detail=[TEXT]))]))), "a detail goes one level deep")
    check("can't be only dots" in problems(rows(row(1, id=".."))), "an id of dots would be another address")
    check("at most 80" in problems(rows(row(1, id="x" * 81))), "an id has a limit and is never cut")
    check("smaller than the number of rows" in problems(rows(row(1), row(2), total=1)), "a total below the rows")
    check("in the future" in problems(TEXT, updated_at=NOW + 301) and not problems(TEXT, updated_at=NOW + 299), "five minutes ahead at most")
    check("since 1970" in problems(TEXT, updated_at=NOW * 1000), "milliseconds are refused")
    gone = card(TEXT)
    del gone["every"]
    check("every is missing" in judge(gone).problems[0], "every has to be there")
    for every in (0, -5, "300", True, 1e12, math.inf):
        check("every has to be a number" in problems(TEXT, every=every), f"every of {every!r}")
    check("v has to be 1" in problems(TEXT, v=2) and "v has to be 1" in problems(TEXT, v=True), "another version")
    check("1 to 12" in problems() and "1 to 12" in problems(blocks={}), "a card needs a block")
    check("whole number from 0 to 8" in problems({"kind": "chart", "form": "bars", "points": [], "decimals": 1.5}), "decimals")
    for url in ("javascript:alert(1)", "ftp://a.example", "//a.example", "https://", "https://a b.example",
                "https://me:pw@a.example", "https://a.example/\u202e", "HTTPS", "data:text/html,x", "https://[", 5, None):
        check("has to be a link" in problems({"kind": "link", "label": "x", "url": url}), f"no link: {url!r}")


def test_broken_parts() -> None:
    """The rest of a card is still drawn, and the page says something is missing."""
    found = judge(card(
        {"kind": "status", "word": "Open", "tone": "green"}, {"kind": "map", "x": 1}, 7,
        rows(row(1, at="yesterday", tone="bad"), {"title": "No id"}, "x", row(2)), TEXT))
    kinds = [b["kind"] for b in found.card["blocks"]]
    check(kinds == ["unknown", "list", "text"], "broken blocks go, an unknown one stays in its place", kinds)
    check(found.card["blocks"][0] == {"kind": "unknown", "name": "map"}, "with only its name")
    check([r["id"] for r in found.card["blocks"][1]["rows"]] == ["r1", "r2"], "broken rows go too")
    check(found.problems == [
        "blocks[0].tone has to be one of ok, problem, off",
        "blocks[2] has to be an object",
        "blocks[3].rows[0].at has to be a time in seconds since 1970",
        "blocks[3].rows[0].tone has to be one of ok, problem, off",
        "blocks[3].rows[1].id has to be a text that is not empty",
        "blocks[3].rows[2] has to be an object",
        "blocks[1].kind has to be one of stats, chart, list, status, text, link"], "every problem has its place", found.problems)
    check(found.card["problem"] == "blocks[0].tone has to be one of ok, problem, off (and 5 more)", "the card says the first", found.card["problem"])
    alone = judge(card({"kind": "map"}))
    check(alone.card["problem"] is None and len(alone.problems) == 1, "an unknown kind alone is a problem for its writer only")
    twice = judge('{"v": 1, "title": "A", "title": "B", "updated_at": 5, "every": null, "blocks": [{"kind": "text", "text": "x"}]}')
    check(twice.card["title"] == "B" and "in here twice" in twice.problems[0], "a key that is there twice", twice.problems)
    extra = judge(card(TEXT | {"colour": "red"}))
    check(not extra.problems and "the key colour is not in the format" in extra.notes[0], "a key that is not known is a warning", extra.notes)
    odd = judge(card(TEXT | {"My Secret Thing": 1}))
    check("My Secret Thing" not in str(odd.notes) and odd.notes, "whose name is only shown when it looks like one")


def test_whole_file() -> None:
    for text, reason in (
        (None, "could not be opened"), ("", "not valid JSON (line 1)"), ("{", "not valid JSON"), ('{"v": 1,\n\n nope', "(line 3)"),
        ("[]", "one object"), ("null", "one object"), ('"x"', "one object"), ("{}", "v has to be 1"),
        ("[" * 100_000, "nested too deep"),
        ('{"v": ' + "9" * 5000 + "}", "not valid JSON"),
    ):
        found = judge(text)
        head = found.card
        check(reason in (head["problem"] or "") and head["blocks"] == [] and head["title"] == "berths" and head["updated_at"] is None,
              f"a file that is {str(text)[:12]!r} is a card that says why", head)
    # How deep a python goes before it gives up differs. It has to answer.
    check(judge('{"a":' * 40_000 + "1" + "}" * 40_000).card["problem"] is not None, "a very deep object is a problem too")


def test_hostile() -> None:
    """Every field gets every wrong thing. It answers, in good types, without the value."""
    planted = "PLANTED-7731"
    good = card(
        {"kind": "stats", "title": "t", "stats": [{"value": "1", "label": "a", "tone": "ok"}]},
        {"kind": "chart", "form": "bars", "prefix": "$", "suffix": "x", "decimals": 1, "caption": "c", "points": [{"label": "a", "value": 1}]},
        rows(row(1, tag="t", text="t", value="v", at=5, tone="ok", detail=[TEXT]), total=5, empty="e"),
        {"kind": "status", "word": "w", "tone": "ok", "text": "t", "at": 5}, TEXT,
        {"kind": "link", "label": "l", "url": "https://a.example"}, scope="s", order=1)
    wrong = [None, True, 0, -1, 10 ** 400, float("nan"), float("inf"), "", "  ", [planted], {planted: planted}, [[]], [None],
             {"kind": planted}, "\x00\u202e\ud800", planted * 500]

    def places(value: object, path: tuple = ()) -> list[tuple]:
        under = value.items() if isinstance(value, dict) else enumerate(value) if isinstance(value, list) else ()
        return [path] * bool(path) + [p for key, one in under for p in places(one, (*path, key))]

    tried, bad = 0, []
    for path in places(good):
        for thing in wrong:
            broken = json.loads(json.dumps(good))
            at = broken
            for key in path[:-1]:
                at = at[key]
            at[path[-1]] = thing
            tried += 1
            try:
                # The lone half of a pair goes in as an escape, which is how JSON holds it.
                found = judge(json.dumps(broken))
                json.dumps(found.card, allow_nan=False).encode("utf-8")
                if planted in " ".join(found.problems + found.notes):
                    bad.append((path, "the value is in the message"))
                if "\u202e" in json.dumps(found.card, ensure_ascii=False) or "\x00" in json.dumps(found.card, ensure_ascii=False):
                    bad.append((path, "an odd character is still there"))
            except Exception as exc:
                bad.append((path, repr(exc)))
    check(not bad, f"{tried} broken cards all get an answer that can be sent", bad[:5])
    flood = judge(card(*[rows(*[{"id": n} for n in range(200)]) for _ in range(12)]))
    check(len(flood.problems) == live_page.MAX_LINES, "a flood of problems stops somewhere", len(flood.problems))


def test_time() -> None:
    def stale(every: float | None, age: float) -> bool:
        return live_page.is_stale(NOW - age, every, NOW)

    check(not stale(30, 150) and stale(30, 151), "a quick one is old after its time and two minutes more")
    check(not stale(3600, 7200) and stale(3600, 7201), "a slow one after twice its time")
    check(not stale(120, 240) and stale(120, 241), "both rules meet at two minutes")
    check(not stale(None, 1e9), "something made once is never old")
    check(not live_page.is_stale(None, None, NOW), "and a file that can't be read has no age")


def test_folder(tmp: Path) -> None:
    live = tmp / "project" / ".live"
    check(live_page.list_files(live) is None, "no folder is no page")
    live.mkdir(parents=True)
    check(live_page.list_files(live) is None, "nor is an empty one")
    for name in (".tmp.json", ".berths.123.tmp", "notes.txt", "berths.json.tmp", "json"):
        (live / name).write_text("{}", encoding="utf-8")
    check(live_page.list_files(live) is None, "half-written and other files are not cards")
    (live / "My Card.json").write_text("{}", encoding="utf-8")
    only = live_page.list_files(live)
    check(only is not None and only.names == [] and "can't be used" in only.problems[0] and "My Card" not in only.problems[0],
          "a wrong name is told, without the name", only)
    for n in range(14):
        (live / f"c{n:02}.json").write_text("{}", encoding="utf-8")
    full = live_page.list_files(live)
    check(full.names == [f"c{n:02}" for n in range(12)] and "There are 14 files" in full.problems[1], "12 cards, by name", full)
    os.symlink(live, tmp / "linked")
    linked = live_page.list_files(tmp / "linked")
    check(linked == live_page.Listing([], [".live is a link, and a link is never followed"]), "a folder that is a link is not opened, and it says so", linked)
    (tmp / "a-file").write_text("{}", encoding="utf-8")
    broken = live_page.list_files(tmp / "a-file")
    check(broken.names == [] and "could not be opened" in broken.problems[0], "nor is a file in its place", broken)
    crowded = tmp / "crowded"
    crowded.mkdir()
    for n in range(live_page.MAX_LISTED):
        (crowded / f".berths.{n}.tmp").touch()
    check(live_page.list_files(crowded) is None, "as many files as it looks at")
    (crowded / "one-more").touch()
    more = live_page.list_files(crowded)
    check(more is not None and "more than 1000 files" in more.problems[0], "and one more is told, since a card can be missing", more)
    cards = [{"name": n, "order": o} for n, o in (("b", None), ("a", None), ("z", 1), ("y", 1), ("x", 0.5))]
    check([c["name"] for c in live_page.in_order(cards)] == ["x", "y", "z", "a", "b"], "by order, then by name, and those without one last")


# --- 2. The reader -------------------------------------------------------------


def write(project: Path, name: str, value: object) -> Path:
    live = project / ".live"
    live.mkdir(parents=True, exist_ok=True)
    temporary = live / f".{name}.tmp"
    temporary.write_text(value if isinstance(value, str) else json.dumps(value), encoding="utf-8")
    os.replace(temporary, live / f"{name}.json")
    return live / f"{name}.json"


def page(project: Path, pages: reader.LivePages | None = None) -> dict[str, dict]:
    return {c["name"]: c for c in (pages or reader.LivePages()).page(str(project), NOW)["cards"]}


def test_reader(tmp: Path) -> None:
    project = tmp / "harbor"
    outside = tmp / "outside.json"
    outside.write_text(json.dumps(card(TEXT, title="Outside")), encoding="utf-8")
    write(project, "good", card(rows(row(1, detail=[TEXT]), row(2))))
    os.symlink(outside, project / ".live" / "linked.json")
    os.symlink(tmp / "nowhere", project / ".live" / "dangling.json")
    os.mkfifo(project / ".live" / "pipe.json")
    (project / ".live" / "folder.json").mkdir()
    write(project, "big", json.dumps(card(TEXT)) + " " * live_page.MAX_BYTES)
    (project / ".live" / "latin.json").write_bytes(json.dumps(card(TEXT)).replace("Fine", "Caf\xe9").encode("latin-1"))

    began = time.monotonic()
    found = page(project)
    check(time.monotonic() - began < 5, "a pipe does not hold it up")
    for name in ("linked", "dangling", "pipe", "folder"):
        check("could not be opened" in found[name]["problem"] and "not a link" in found[name]["problem"] and not found[name]["blocks"], f"not opened: {name}", found[name])
    check("Outside" not in json.dumps(found), "nothing from outside the project is on the page")
    check("bigger than 256 KB" in found["big"]["problem"], "too much is a problem and not half a file", found["big"])
    check(set(found) == {"good", "linked", "dangling", "pipe", "folder", "big", "latin"}, "no file is silently missing", set(found))
    check(found["latin"]["blocks"][0]["text"] == "Caf\ufffd", "a file in another encoding is shown, but for what can't be read", found["latin"])

    good = found["good"]["blocks"][0]["rows"]
    check([r["has_detail"] for r in good] == [True, False] and "detail" not in good[0], "the page has no details, but says where they are")
    pages = reader.LivePages()
    one = pages.row(str(project), "good", "r1", NOW)
    check(one["row"]["title"] == "Ship 1" and one["detail"][0]["text"] == "Fine" and one["card"]["title"] == "Berths", "a row with its detail", one)
    check(pages.row(str(project), "good", "r2", NOW)["detail"] == [], "a row without one")
    for asked in (("good", "r9"), ("nope", "r1"), ("../good", "r1"), ("linked", "r1")):
        check(pages.row(str(project), *asked, NOW) is None, f"not there: {asked}")
    check(reader.count(str(project)) == {"cards": 7, "problems": 0}, "the count reads names only")
    check(reader.count(str(tmp / "empty")) is None and pages.page(str(tmp / "empty"), NOW)["cards"] == [], "a project without a page")
    late = {c["name"]: c["stale"] for c in reader.LivePages().page(str(project), NOW + 9999)["cards"]}
    check(late == {name: name in ("good", "latin") for name in found}, "every card says whether it is old, and one without a time is not", late)
    check(page(project)["good"]["stale"] is False and {c["name"]: c for c in pages.page(str(project), NOW + 700)["cards"]}["good"]["stale"],
          "which is worked out anew, also for a file that is kept")


def test_replaced(tmp: Path) -> None:
    """Somebody writes while it reads: always one whole version, never half."""
    project = tmp / "busy"
    stop = threading.Event()

    def writer() -> None:
        n = 0
        while not stop.is_set():
            n += 1
            write(project, "a", card({"kind": "text", "text": f"{n}"}, title=f"{n}"))
            write(project, "b", card(TEXT))
            (project / ".live" / "b.json").unlink()
            # No writer goes on without a pause, and against one that does no
            # number of looks is enough.
            stop.wait(0.002)

    write(project, "a", card(TEXT, title="Fine"))
    thread = threading.Thread(target=writer)
    thread.start()
    pages, wrong = reader.LivePages(), []
    try:
        until = time.monotonic() + 1.5
        while time.monotonic() < until:
            found = page(project, pages)
            a = found.get("a")
            if a is None or a["problem"] or a["title"] != a["blocks"][0]["text"]:
                wrong.append(a)
            if found.get("b", {}).get("problem"):
                wrong.append(found["b"])
    finally:
        stop.set()
        thread.join()
    check(not wrong, "a file that is replaced or taken away while it is read", wrong[:2])
    check(page(project, pages)["a"] == page(project)["a"], "and the last version is the one that is shown")

    # The two moments that go wrong, which the writer above seldom hits.
    scan, looks = os.scandir, []

    def missed(folder: object) -> object:
        looks.append(folder)
        return contextlib.nullcontext([]) if len(looks) == 1 else scan(folder)

    with mock.patch.object(os, "scandir", missed):
        check("a" in page(project), "a card that was replaced while the folder was listed is still there")
    read, reads = reader.read_contained_text, []

    def gone(*args: object, **kw: object) -> str | None:
        reads.append(args)
        return None if len(reads) == 1 else read(*args, **kw)

    with mock.patch.object(reader, "read_contained_text", gone):
        check(page(project)["a"]["problem"] is None, "one that was taken away and put back in between has no problem")


KEY = "sk-ant-api03-" + "Zq8" * 12


def test_filter(tmp: Path) -> None:
    project = tmp / "keys"
    texts = {"title": KEY, "scope": KEY}
    detail = [{"kind": "status", "word": KEY, "tone": "ok", "text": KEY}, rows(row(1, title=KEY, tag=KEY, text=KEY, value=KEY))]
    write(project, "all", card(
        {"kind": "stats", "title": KEY, "stats": [{"value": KEY, "label": KEY}]},
        {"kind": "chart", "form": "bars", "prefix": KEY, "suffix": KEY, "caption": KEY, "points": [{"label": KEY, "value": 1}]},
        rows(row(1, title=KEY, tag=KEY, text=KEY, value=KEY, detail=detail), empty=KEY),
        {"kind": "text", "text": f"It is {KEY}"}, {"kind": KEY},
        {"kind": "link", "label": KEY, "url": "https://a.example"},
        {"kind": "link", "label": "Its address is a key", "url": f"https://a.example/?q={KEY}"}, **texts))
    pages = reader.LivePages()
    everything = json.dumps([page(project, pages), pages.row(str(project), "all", "r1", NOW)])
    check(KEY[:20] not in everything and "Zq8Zq8" not in everything, "a key is hidden in every field")
    check(everything.count("hidden") >= 18, "and each says that something was hidden", everything.count("hidden"))
    # Hidden they would all be one id, and only the first row would be left.
    hashes = [f"{n:064x}" for n in range(0xa1, 0xa4)]
    write(project, "all", card(rows(*[row(1, id=one) for one in (*hashes, "0x" + hashes[0], KEY)], row(9, id=hashes[0][-16:]))))
    found = page(project)["all"]
    check(found["problem"] == "blocks[0].rows[0].id looks like a key, so it can't be an id (and 4 more)"
          and [r["id"] for r in found["blocks"][0]["rows"]] == [hashes[0][-16:]], "an id that looks like a key is refused, and says why", found)
    # Cut last: a key that straddles the limit must not leave its first half.
    write(project, "all", card({"kind": "text", "text": "x " * 292 + KEY}))
    check("sk-ant" not in json.dumps(page(project)), "a key at the edge of the limit does not leave a half")

    coin, wallet, mint = "PEPEWIFHAT", "0x" + "1a2B" * 10, "So1" + "Zz9xQ" * 8
    explorer = "https://etherscan.io/tx/0x" + "ab12" * 16
    write(project, "all", card(
        rows(row(1, title=coin, tag="token", text=wallet, value="$1,204.50"), row(2, title=mint, text="token", value="+12%")),
        {"kind": "link", "label": "The trade", "url": explorer},
        {"kind": "text", "text": "tx 0x" + "ab12" * 16}, {"kind": "text", "text": "0x" + "ab12" * 16}))
    found = page(project)["all"]
    first, second = found["blocks"][0]["rows"]
    check((first["title"], first["text"], second["title"]) == (coin, wallet, mint), "the name of a coin and an address stay", found)
    check(found["blocks"][1]["url"] == explorer, "a link to an explorer too")
    check(found["blocks"][2]["text"].startswith("tx 0xab12") and "ab12" not in found["blocks"][3]["text"],
          "a bare hash looks like a private key, one that is called a tx does not", found["blocks"][2:])


def test_kept(tmp: Path) -> None:
    project = tmp / "kept"
    learned = "correct-horse-battery-9917"
    file = write(project, "a", card({"kind": "text", "text": f"It is {learned}"}))
    clock = [1000.0]
    seen: list[str] = []
    real = redact.redact_secrets

    def clean(text: str) -> str:
        seen.append(text)
        return real(text)

    pages = reader.LivePages()
    with mock.patch.object(reader.time, "monotonic", lambda: clock[0]), mock.patch.object(reader, "redact_secrets", clean):
        page(project, pages)
        once = len(seen)
        page(project, pages)
        check(once > 0 and len(seen) == once, "a file that did not change is not filtered again")
        with mock.patch.object(redact, "_strip_literals", lambda text, label, hits: text.replace(learned, "[hidden]")):
            clock[0] += 59
            check(learned in json.dumps(page(project, pages)), "for less than a minute")
            clock[0] += 2
            check(learned not in json.dumps(page(project, pages)), "so a key that was learned since is hidden")
        before = file.stat()
        write(project, "a", card({"kind": "text", "text": "It is " + "y" * len(learned)}))
        os.utime(file, ns=(before.st_atime_ns, before.st_mtime_ns))
        check("yyy" in json.dumps(page(project, pages)), "a new file of the same size and time is a new file")
        clock[0] += 61
        pages.page(str(tmp / "other"), NOW)
        check(str(project) not in pages._kept, "a project nobody looks at is forgotten")


# --- 3. The command --------------------------------------------------------------


def run(cwd: Path, *args: str, env: dict | None = None) -> tuple[int, str]:
    done = subprocess.run(["python3", str(SCRIPT), *args], cwd=cwd, capture_output=True, text=True, encoding="utf-8",
                          timeout=60, env=env)
    return done.returncode, done.stdout + done.stderr


def test_command(tmp: Path) -> None:
    project = tmp / "orchard"
    (project / "src").mkdir(parents=True)

    def git(*args: str, at: Path = project) -> None:
        subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@example.com", *args], cwd=at, check=True, capture_output=True)

    git("init", "-q")
    code, out = run(project, "check")
    check(code == 1 and "There are no result files here" in out, "check without a page", out)
    code, out = run(project, "show")
    check(code == 0 and "There are no result files" in out, "show without a page", out)

    now = time.time()
    write(project, "berths", card({"kind": "stats", "stats": [{"value": "14", "label": "ships in", "tone": "ok"}]},
                                  rows(row(1, text="Too deep", value="left", at=now - 7200, detail=[TEXT]),
                                       row(2, at=now + 7230), total=9),
                                  updated_at=now - 240, scope="today", order=2))
    code, out = run(project / "src", "check")
    check(code == 0 and "1 card(s): berths. 0 problem(s), 1 warning(s)." in out, "a good page, from a folder in the project", (code, out))
    check("add it to .gitignore" in out and "not checked" not in out, "git would take it along, and the filter was there", out)
    (project / ".gitignore").write_text(".live/\n", encoding="utf-8")
    git("add", ".gitignore")
    git("commit", "-qm", "x")

    write(project, "old", card({"kind": "text", "text": f"It is {KEY}"}, updated_at=now - 7 * 3600, title="Old one", order=1))
    write(project, "torn", '{"v": 1,')
    write(project, "newer", card({"kind": "map"}, TEXT, updated_at=now))
    code, out = run(project, "check")
    check(code == 1, "problems give another exit code", code)
    for line in ("PROBLEM  torn.json: The file is not valid JSON (line 1)",
                 "PROBLEM  newer.json: blocks[0].kind has to be one of",
                 "warning  old.json: blocks[0].text holds something the secret filter hides",
                 "warning  old.json: is old. The last update was 7 h ago and it says there is one every 5 min",
                 "2 problem(s), 2 warning(s)."):
        check(line in out, f"check says: {line[:60]}", out)
    check(KEY[:16] not in out and "gitignore" not in out, "and not the key itself")

    code, out = run(tmp, "show", str(project / ".live"))
    titles = re.findall(r"^== (.*)$", out, re.M)
    check(code == 0 and titles == ["Old one (7 h ago, old)", "Berths (today, 4 min ago)", "Berths (just now)", "torn"],
          "show has the order of the app", titles)
    for line in ("[ok] 14  ships in", "- Ship 1  Too deep  left  2 h ago", "      Fine", "- Ship 2  in 2 h", "2 of 9", "This result could not be read",
                 "a block of a kind that is not known: map"):
        check(line in out, f"show has: {line.strip()}", out)
    check(KEY[:16] not in out, "without the key")
    check(sorted(p.name for p in project.iterdir()) == [".git", ".gitignore", ".live", "src"] and not list((project / "src").iterdir()),
          "neither leaves anything in the project", sorted(p.name for p in project.iterdir()))

    git("worktree", "add", "-q", str(tmp / "build"), "-b", "build")
    write(tmp / "build", "berths", card(TEXT, updated_at=now))
    code, out = run(tmp / "build", "check")
    check(code == 0 and f"a build's own copy of the project. The owner's page reads {project / '.live'}" in out,
          "a build is told that its page is not the owner's", out)

    # A python without the bot's packages, on a machine without its .venv.
    alone = tmp / "alone"
    for part in ("bot/live_page.py", "bot/fsutil.py", "bot/__init__.py", "scripts/live_page.py", "docs/live-page-guide.md"):
        (alone / part).parent.mkdir(parents=True, exist_ok=True)
        shutil.copy(ROOT / part, alone / part)
    done = subprocess.run(["python3", "-S", str(alone / "scripts" / "live_page.py"), "check"], cwd=project, capture_output=True,
                          text=True, encoding="utf-8", timeout=60)
    check(done.returncode == 1 and "not checked: whether a text holds something the secret filter hides" in done.stdout,
          "without the filter it says that it did not check for keys", done.stdout + done.stderr)
    for args in ((), ("nope",)):
        check(run(tmp, *args)[0] == 2, f"a command that makes no sense: {args}")


# --- 4. The guide ----------------------------------------------------------------


def test_guide(tmp: Path) -> None:
    text = reader_guide()
    code, out = run(tmp, "guide")
    check(code == 0 and "{script}" not in out and f"python3 {SCRIPT} check" in out, "the guide has the command in it", out[-600:])
    examples = [json.loads(e) for e in re.findall(r"^```json\n(.*?)^```", text, re.M | re.S)]
    check(len(examples) >= 7, "the guide has examples", len(examples))
    used = set()
    for example in examples:
        whole = example if "v" in example else card(example)
        found = judge(whole)
        used |= {b["kind"] for b in whole["blocks"]}
        check(not found.problems and not found.notes, f"an example that is right: {example.get('title') or example.get('kind')}",
              (found.problems, found.notes))
    check(used == set(live_page.KINDS), "and one of each kind", used)

    # The writer in Python, as it stands there.
    code_block = re.search(r"^```python\n(.*?)^```", text, re.M | re.S).group(1)
    project = tmp / "grove"
    (project / "src").mkdir(parents=True)
    script = project / "src" / "job.py"
    script.write_text(code_block, encoding="utf-8")
    subprocess.run(["python3", str(script)], cwd=tmp, check=True, timeout=30)
    check([p.name for p in (project / ".live").iterdir()] == ["berths.json"], "its writer writes one file and leaves no other")
    code, out = run(project, "check", ".live")
    check(code == 0 and "1 card(s): berths. 0 problem(s)" in out, "that is right", out)
    shutil.rmtree(project / ".live")
    (project / ".live").write_text("in the way", encoding="utf-8")
    done = subprocess.run(["python3", str(script)], cwd=tmp, capture_output=True, text=True, timeout=30)
    check(done.returncode == 0 and "could not write berths" in done.stderr, "and a failure does not break the job", done.stderr)

    for number in (live_page.MAX_CARDS, live_page.MAX_BLOCKS, live_page.MAX_ROWS, live_page.MAX_BYTES // 1024):
        check(str(number) in text.split("## 8.")[1], f"the guide names the limit of {number}")
    check(f"At most {live_page.MAX_POINTS} points" in text, "and that of the points")


def reader_guide() -> str:
    return (ROOT / "docs" / "live-page-guide.md").read_text(encoding="utf-8")


# --- 5. The same kinds everywhere ---------------------------------------------------


def test_same_kinds() -> None:
    kinds = set(live_page.KINDS)
    contract = (ROOT / "app" / "contract" / "api.ts").read_text(encoding="utf-8")
    union = re.search(r"export type LiveBlock =(.*?);", contract, re.S).group(1)
    names = re.findall(r"Live\w+", union)
    typed = {re.search(rf"export interface {name}\b.*?\bkind: \"(\w+)\"", contract, re.S).group(1) for name in names}
    check(typed == kinds | {"unknown"}, "the contract has the kinds of the validator, and one for what is not known", typed)
    table = (ROOT / "app" / "src" / "components" / "live" / "blocks.tsx").read_text(encoding="utf-8")
    drawn = set(re.findall(r"^  (\w+):", re.search(r"BLOCKS[^=]*= \{\n(.*?)^\}", table, re.M | re.S).group(1), re.M))
    check(drawn == kinds | {"unknown"}, "the app draws each of them", drawn)
    check(set(re.findall(r"^### (\w+):", reader_guide(), re.M)) == kinds, "the guide explains each of them")
    shown = {node.value for node in ast.walk(ast.parse(SCRIPT.read_text(encoding="utf-8")))
             if isinstance(node, ast.Constant) and isinstance(node.value, str)}
    check(kinds <= shown, "`show` prints each of them", kinds - shown)
    sample = json.loads((ROOT / "app" / "contract" / "server-answers.json").read_text(encoding="utf-8"))
    in_sample = set(re.findall(r'"kind": "(\w+)"', json.dumps([sample["live"], sample["live_rows"]])))
    check(kinds | {"unknown"} <= in_sample, "the invented projects have one of each", kinds - in_sample)


# --- 6. The pointer -----------------------------------------------------------------


def test_pointer(tmp: Path) -> None:
    devices = tmp / "devices.json"

    def paired(*seen: float) -> None:
        devices.write_text(json.dumps({"version": 1, "devices": [
            {"name": "Phone", "hash": f"{n:064x}", "created_at": 1.0, "last_seen_at": at} for n, at in enumerate(seen)]}), encoding="utf-8")

    def note(*, owner: bool = True, bash: str = "all", confined: bool = False, port: int = 8080) -> str:
        session = SimpleNamespace(is_owner_session=owner, bash_policy=bash, repo_path="/r")
        with mock.patch.object(prompt_build, "instance_confined", lambda _store, _one: confined), \
                mock.patch.object(config, "APP_PORT", port), mock.patch.object(config, "APP_DEVICES_FILE", devices):
            return prompt_build._live_page_note(None, session)

    check(not note(), "no device was ever paired: no pointer")
    paired(time.time() - 3600)
    text = note()
    check(f"python3 {SCRIPT} guide" in text and ".live/" in text, "an owner's session is pointed at the guide", text)
    check(not note(owner=False), "a guest is not")
    check(not note(confined=True), "nor a session in the sandbox")
    check(not note(bash="none"), "nor one that can't run it")
    check(not note(port=0), "nor when the app is off")
    paired()
    check(not note(), "nor when the last device was forgotten")
    paired(time.time() - 91 * 86400)
    check(not note(), "nor when nobody opened the app for 90 days")
    devices.write_text("{", encoding="utf-8")
    check(not note(), "a device file that can't be read is no reason to fail")
    check(devices.read_text(encoding="utf-8") == "{", "and it is left as it is")
    check(config.LIVE_PAGE_NOTE.count("{") == 1, "the pointer has one thing to fill in")


def main() -> int:
    with tempfile.TemporaryDirectory(prefix="live_page_") as folder:
        tmp = Path(folder).resolve()
        for test in (test_kinds, test_limits, test_broken_parts, test_whole_file, test_hostile, test_time, test_folder, test_reader,
                     test_replaced, test_filter, test_kept, test_command, test_guide, test_same_kinds, test_pointer):
            print(f"\n== {test.__name__}")
            began = time.monotonic()
            try:
                if test.__code__.co_argcount:
                    own = tmp / test.__name__
                    own.mkdir()
                    test(own)
                else:
                    test()
            except Exception as exc:
                check(False, f"{test.__name__} ran to its end", repr(exc))
            print(f"      {time.monotonic() - began:.1f} s")
    # Their names again at the end: the suite shows the last lines only.
    print(f"\n{'OK' if not FAILS else 'FAILED'}: {len(FAILS)} failure(s)", *FAILS, sep="\n  ")
    return 1 if FAILS else 0


if __name__ == "__main__":
    sys.exit(main())
