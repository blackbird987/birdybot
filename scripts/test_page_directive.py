"""Harness for the ``[BOT_CMD: /page]`` road: one page a session made, from the
words of its answer to the copy the app opens (bot/engine/pages.py).

Run: ``python scripts/test_page_directive.py``. Everything in a temp folder, with
invented pages, no Discord and no network. What a browser lets such a page do is
``scripts/test_page_walls.py``.
"""

from __future__ import annotations

import _bootstrap  # noqa: F401

import asyncio
import contextlib
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import traceback
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import discord  # noqa: E402

from bot import config, vault  # noqa: E402

TMP = Path(tempfile.mkdtemp(prefix="page_directive_"))
config.DATA_DIR = TMP / "data"
config.VAULT_DIR = TMP / "vault"

import event_log as reader  # noqa: E402  -- scripts/event_log.py, the read-only script
import event_log_purge as purge  # noqa: E402
from _app_world import png  # noqa: E402

from bot.app_server.events import EventReader, public_event  # noqa: E402
from bot.app_server.thread_fold import ThreadFold  # noqa: E402
from bot.discord.adapter import DiscordMessenger  # noqa: E402
from bot.engine import images, pages  # noqa: E402
from bot.platform.formatting import collapse_bot_directives  # noqa: E402
from bot.platform.recording import RecordingMessenger  # noqa: E402
from bot.store import event_log, file_store, picture_store  # noqa: E402

FAILS: list[str] = []
T = "90000000123"
# Fake, and put together here so no scanner reads this file as holding a key.
KEY = "sk-proj-" + "a1B2c3D4e5F6g7H8" * 3
HTML = "<!doctype html><title>Low tide</title><p>Three ways to draw it \u2026</p><script>document.title = 'x'</script>"


def check(cond: object, label: str, detail: object = "") -> None:
    print(f"  {'PASS' if cond else 'FAIL'}  {label}")
    if not cond:
        if detail != "":
            print(f"        {detail!r}"[:1500])
        FAILS.append(label)


class Channel:
    """Where Discord would be. ``refuse``: what each send raises, in turn."""

    def __init__(self, *refuse: Exception | None) -> None:
        self.refuse, self.got = list(refuse), []

    async def send(self, content=None, **more):
        if file := more.get("file"):
            more["file"] = file.filename
            more["bytes"] = file.fp.read()
            file.close()
        self.got.append({"content": content} | more)
        if self.refuse and (wrong := self.refuse.pop(0)):
            raise wrong
        return SimpleNamespace(id=90000000900 + len(self.got))


def refused() -> discord.HTTPException:
    return discord.HTTPException(SimpleNamespace(status=400, reason="Bad Request"), "no")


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


def new_repo(name: str) -> Path:
    repo = Path(tempfile.mkdtemp(dir=TMP)) / name
    (repo / "out").mkdir(parents=True)
    (repo / "out" / "tides.html").write_text(HTML, encoding="utf-8")
    (repo / "out" / "tides.png").write_bytes(png(40, 30))
    return repo


def run(repo: Path, text: str, *refuse: Exception | None, guest: bool = False, log: bool = True,
        keeping: bool = True, prompt: str = "go", worktree: Path | None = None) -> SimpleNamespace:
    """One answer, the whole way: what Discord got, the events, the copies and what
    the session hears."""
    home = Path(tempfile.mkdtemp(dir=TMP))
    channel = Channel(*refuse)
    messenger = RecordingMessenger(DiscordMessenger(SimpleNamespace(get_channel=lambda _id: channel)))
    ctx = SimpleNamespace(messenger=messenger, channel_id=T, store=None, guest_confined=guest)
    inst = SimpleNamespace(repo_path=str(repo), worktree_path=worktree and str(worktree), guest_confined=guest, prompt=prompt)
    if log:
        event_log.start(home / "events.db")
    if keeping:
        file_store.start(home / "files")
        picture_store.start(home / "pictures")
    try:
        troubles = asyncio.run(pages.deliver_pages(ctx, text, inst))
    finally:
        event_log.stop(10)
        file_store.stop()
        picture_store.stop()
    rows = []
    if log:
        with contextlib.closing(reader.open_log(home / "events.db")) as conn:
            rows = [tuple(r) for r in conn.execute("SELECT * FROM events ORDER BY id")]
    events = [e for r in rows if (e := public_event(r))["kind"] == "file"]
    return SimpleNamespace(
        home=home, got=channel.got, troubles=troubles, rows=rows, events=events,
        posts=[g for g in channel.got if "a page, opens in the app" in (g["content"] or "")],
        copies={p.name: p.read_bytes() for p in (home / "files").glob("*.page")} if keeping else {},
        why=[t.reason for t in troubles])


# --- The words of the answer ---


def test_words() -> None:
    print("the directive")
    parse = pages.parse_page_directives
    got = parse('Here\n[BOT_CMD: /page path="out/tides.html" title="Low tide" picture="out/tides.png"]\nend')
    check(got == [("out/tides.html", {"path": "out/tides.html", "title": "Low tide", "picture": "out/tides.png"})], "path, title and picture", got)
    check([p for p, _ in parse("[BOT_CMD: /page out/tides.html]")] == ["out/tides.html"], "only a path")
    check([(p, kv.get("title")) for p, kv in parse('[BOT_CMD: /page out/tides.html title="Low tide"]')] == [("out/tides.html", "Low tide")],
          "a path and a title")
    check(parse("> [BOT_CMD: /page a.html]\n`[BOT_CMD: /page a.html]`\nso [BOT_CMD: /page a.html] is how") == [], "an example is none")
    check(parse('[BOT_CMD: /spawn repo=x title="y"]\n~~~spawn\n[BOT_CMD: /page a.html]\n~~~') == [], "nor one in the brief of another session")
    check(parse("[BOT_CMD: /pages a.html]\n[BOT_CMD: /image a.png]\n[BOT_CMD: /page]") == [], "nor another directive, nor one with no path")
    check(images.parse_image_directives('[BOT_CMD: /page path="a.html" picture="b.png"]') == [], "its picture is not shared twice")
    shown = collapse_bot_directives('Before\n[BOT_CMD: /page path="out/tides.html" title="Low tide"]\nafter')
    check("BOT_CMD" not in shown and "tides" not in shown and "Before" in shown and "after" in shown, "it is not in what the owner reads", shown)


def test_told() -> None:
    print("what a session is told about it")
    told = config.BOT_CONTEXT.split("Handing over a page:")[1].split("\nOne-tap answers:")[0]
    example = next(line for line in told.splitlines() if line.startswith("[BOT_CMD: /page"))
    _, kv = pages.parse_page_directives(example)[0]
    check(set(kv) == {"path", "title", "picture"}, "the example works, with everything there is", kv)
    limits = (*pages.PAGE.endings, f"{pages.PAGE.max_bytes // 1_000_000} MB", f"{pages.MAX_PAGES_PER_RESPONSE} per response")
    check(all(one in told for one in limits), "the limits are the real ones", limits)
    check("/choices" in told and "without its scripts" in told, "a question stays in the answer, and it has to read without scripts")


# --- One that goes through ---


def test_arrives() -> None:
    print("a page that arrives")
    repo = new_repo("one")
    r = run(repo, '[BOT_CMD: /page path="out/tides.html" title="Low tide" picture="out/tides.png"]')
    check(r.troubles == [] and len(r.got) == 1, "one message and nothing to say about it", (r.troubles, r.got))
    sent = r.got[0]
    check(sent["content"] == "**Low tide**: a page, opens in the app" and sent["file"] == "tides.png" and sent["bytes"] == png(40, 30),
          "Discord gets its title and its picture", sent["content"])
    check("<p>" not in repr(r.got) and "html" not in repr(r.got), "and nothing of the page, nor its name")
    check(len(r.events) == 1 and r.events[0]["body"] == "" and r.events[0]["data"]["files"] == [
        {"name": "tides.png", "size": len(png(40, 30))},
        {"name": "tides.html", "size": len(HTML.encode()), "title": "Low tide", "open": "page"}],
        "the app hears of a picture with a page behind it", r.events)
    check([(p["at"], p["width"]) for p in r.events[0]["data"]["pictures"]] == [(0, 40)], "the picture is the first", r.events[0]["data"])
    check("copies" not in r.events[0]["data"] and "scripts" not in json.dumps(r.events), "and not where the copy is, nor what it may do")
    check(list(r.copies.values()) == [HTML.encode()], "the copy is the page, byte for byte", r.copies)
    there = EventReader(r.home / "events.db").page_made(T, r.events[0]["id"], 1)
    check(there is not None and there.scripts and f"{there.ids[0]}.page" in r.copies, "the app's server finds it, with its scripts", there)
    check(EventReader(r.home / "events.db").page_made(T, r.events[0]["id"], 0) is None, "its picture is no page")

    r = run(repo, "[BOT_CMD: /page out/tides.html]")
    check(r.got[0]["content"] == "**tides**: a page, opens in the app" and "file" not in r.got[0] and r.troubles == [],
          "with no title it goes by its name, and it needs no picture", r.got)
    check(r.events[0]["data"]["files"][0]["title"] == "tides" and "pictures" not in r.events[0]["data"], "the same in the app", r.events)

    (repo / "out" / "tides.html").write_bytes(b"\xef\xbb\xbf" + HTML.encode())
    check(run(repo, "[BOT_CMD: /page out/tides.html]").troubles == [], "one with a mark of its letters in front")

    r = run(repo, '[BOT_CMD: /page path="out/tides.html" title="@everyone *now* ' + "long " * 60 + '"]')
    sent = r.got[0]
    check(sent["allowed_mentions"].to_dict() == {"parse": []} and len(sent["content"]) < 260 and "\\*now\\*" in sent["content"], "a title calls nobody and is cut", sent["content"])
    check(len(r.events[0]["data"]["files"][0]["title"]) <= pages.TITLE_CHARS, "in the app too", r.events)
    r = run(repo, f'[BOT_CMD: /page path="out/tides.html" title="with {KEY}"]')
    check(len(r.posts) == 1 and KEY not in repr(r.got) + repr(r.rows), "a key in the title is hidden everywhere", r.got)
    r = run(repo, '[BOT_CMD: /page path="out/tides.html" title="up/down.png"]')
    check(r.events[0]["data"]["files"][0] | {"size": 0} == {"name": "tides.html", "size": 0, "title": "up/down.png", "open": "page"},
          "a title that looks like a path stays a title", r.events)
    said = ThreadFold()
    for row in r.rows:
        said.add((row[0], row[1], *row[3:]))
    check([i.parts for i in said.everything()] == [["", "up/down.png"]], "and the search finds it by that", [i.parts for i in said.everything()])

    three = "\n".join(f"[BOT_CMD: /page path=out/tides.html title=n{n}]" for n in range(pages.MAX_PAGES_PER_RESPONSE + 2))
    r = run(repo, three)
    check(len(r.posts) == 3 and len(r.copies) == 3 and len(r.why) == 2 and "3-pages-per-reply" in r.why[0], "three in one answer and no more", r.why)


def test_branch() -> None:
    print("a page from a branch")
    repo, tree = new_repo("main"), new_repo("tree")
    (tree / "out" / "tides.html").write_text("<p>of the branch</p>", encoding="utf-8")
    r = run(repo, "[BOT_CMD: /page out/tides.html]", worktree=tree)
    check(list(r.copies.values()) == [b"<p>of the branch</p>"], "its own file comes first", r.copies)


# --- What is no page ---


def test_refused() -> None:
    print("what is no page to hand over")
    repo = new_repo("odd")
    out = repo / "out"
    elsewhere = TMP / "elsewhere"
    elsewhere.mkdir(exist_ok=True)
    (elsewhere / "theirs.html").write_text("<p>CANARY</p>", encoding="utf-8")
    (out / "link.html").symlink_to(elsewhere / "theirs.html")
    (out / "linked").symlink_to(elsewhere)
    (out / "big.html").write_bytes(b"<p>" + b"x" * pages.PAGE.max_bytes)
    (out / "just.html").write_bytes(b"<p>" + b"x" * (pages.PAGE.max_bytes - 3))
    (out / "empty.html").write_bytes(b"")
    (out / "blank.html").write_bytes(b" \n\t ")
    (out / "picture.html").write_bytes(png(40, 30))
    (out / "zip.html").write_bytes(b"PK\x03\x04\xff\xfe\x00\x01")
    (out / "nul.html").write_bytes(b"<p>a\0b</p>")
    (out / "latin.html").write_bytes("<p>caf\xe9</p>".encode("latin-1"))
    (out / "folder.html").mkdir()
    (out / "page.txt").write_text(HTML, encoding="utf-8")
    os.mkfifo(out / "pipe.html")
    for name, says in {
        "gone.html": "not found", "big.html": "too large (5.0 MB, limit 5 MB)", "empty.html": "empty", "blank.html": "empty",
        "picture.html": "picture and not a page", "zip.html": "not text in UTF-8", "nul.html": "not text in UTF-8",
        "latin.html": "not text in UTF-8", "folder.html": "not found", "pipe.html": "not found", "page.txt": "not an .html file (.txt)",
        "link.html": "outside", "linked/theirs.html": "outside", "../../../elsewhere/theirs.html": "outside",
    }.items():
        r = run(repo, f"[BOT_CMD: /page out/{name}]")
        check(len(r.why) == 1 and says in r.why[0] and not r.posts and not r.events and not r.copies
              and not r.troubles[0].arrived and len(r.got) == 1 and "couldn't share" in r.got[0]["content"], f"{name}: {says}", (r.why, r.got))
    r = run(repo, f"[BOT_CMD: /page {elsewhere / 'theirs.html'}]")
    check("outside" in r.why[0] and "CANARY" not in repr((r.got, r.rows)), "a whole path to elsewhere", r.why)
    check(run(repo, "[BOT_CMD: /page out/just.html]").troubles == [], "exactly at the limit is a page")

    note = images.trouble_note(run(repo, "[BOT_CMD: /page out/big.html]\n[BOT_CMD: /page out/gone.html]").troubles)
    check("out/big.html" in note and "5.0 MB" in note and "out/gone.html" in note and "/page]" in note and "did NOT reach" in note,
          "the session hears which, why, and how to do it again", note)

    # Swapped for a link after it was looked at, before it is read.
    real = pages.resolve_file

    def swapped(raw, inst, kind, *, sandboxed):
        found = real(raw, inst, kind, sandboxed=sandboxed)
        (out / "tides.html").unlink()
        (out / "tides.html").symlink_to(elsewhere / "theirs.html")
        return found
    with patched(pages, resolve_file=swapped):
        r = run(repo, "[BOT_CMD: /page out/tides.html]")
    check("not readable" in r.why[0] and not r.copies and "CANARY" not in repr((r.got, r.rows)), "one that turns into a link in between", r.why)


# --- Who made it ---


def test_who() -> None:
    print("a session that something holds in")
    repo = new_repo("guest")
    config.DATA_DIR.mkdir(exist_ok=True)
    (config.DATA_DIR / "made.html").write_text("<p>CANARY</p>", encoding="utf-8")
    there = f"[BOT_CMD: /page {config.DATA_DIR / 'made.html'}]"
    check(run(repo, there).troubles == [], "the owner's session may take one from the bot's own folder")
    r = run(repo, there, guest=True)
    check("outside this session's working directory" in r.why[0] and "CANARY" not in repr((r.got, r.rows)), "that of a guest may not", r.why)
    r = run(repo, "[BOT_CMD: /page out/tides.html]", guest=True)
    at = EventReader(r.home / "events.db").page_made(T, r.events[0]["id"], 0)
    check(r.troubles == [] and at is not None and at.scripts is False, "its own page arrives, and gets no scripts", (r.why, at))
    with patched(pages, instance_confined=lambda *_a, **_k: True):
        r = run(repo, "[BOT_CMD: /page out/tides.html]")
    check(EventReader(r.home / "events.db").page_made(T, r.events[0]["id"], 0).scripts is False, "nor does one from the sandbox")


# --- Keeping and sending ---


def test_keeping() -> None:
    print("kept first, then said")
    repo = new_repo("keep")
    page = "[BOT_CMD: /page path=out/tides.html title=Tides picture=out/tides.png]"
    for label, more in (("with no event log", {"log": False}), ("with no place for copies", {"keeping": False})):
        r = run(repo, page, **more)
        check(len(r.why) == 1 and not r.posts and not r.copies, f"{label} nothing goes out", (r.why, r.got))
    with patched(file_store.FileStore, _make=lambda *_a: None):
        r = run(repo, page)
    check("could not keep" in r.why[0] and not r.posts and not r.events, "one the bot can't keep was not handed over", r.why)

    r = run(repo, page, refused(), refused())
    check("could not be posted" in r.why[0] and not r.copies, "one nobody was told about is not kept", (r.why, r.copies))
    check(len(r.events) == 1 and "open" not in json.dumps(r.events[0]["data"]["files"]), "and the app has nothing to open", r.events)
    r = run(repo, page, refused())
    check(len(r.got) == 2 and "file" not in r.got[1] and len(r.copies) == 1 and r.events[0]["data"]["files"][-1]["open"] == "page",
          "a picture Discord refuses does not stop the page", r.got)

    (repo / "out" / "fake.png").write_bytes(b"no picture")
    for wanted, says in (("out/gone.png", "not found"), ("out/fake.png", "no picture"), ("out/tides.html", "not a shareable image type"), ("../../x.png", "outside")):
        r = run(repo, f"[BOT_CMD: /page path=out/tides.html title=Tides picture={wanted}]")
        check(len(r.posts) == 1 and len(r.copies) == 1 and "file" not in r.posts[0] and r.troubles[0].arrived and says in r.why[0],
              f"nor does {wanted}, and the session hears of it", r.why)
    r = run(repo, "nothing here")
    check(r.got == [] and r.troubles == [], "an answer with no page does nothing")
    with patched(pages, parse_page_directives=lambda _t: 1 / 0):
        check(run(repo, page).troubles == [], "a fault of its own does not take the answer with it")


# --- What the session hears of one that arrived ---


def test_hints() -> None:
    print("what is different about one that arrived")
    repo = new_repo("hints")
    file = repo / "out" / "tides.html"
    look = lambda text: pages.loads_from_elsewhere(text.encode())  # noqa: E731
    for text in ('<img src="data:image/png;base64,AAA">', '<img src = "  data:x">', '<a href="https://example.test/x">x</a>',
                 '<style>a{background:url(data:x)} b{fill:url(#g)}</style>', "`<img src=\"${y}\">`", 'a.innerHTML = "<img src=" + x',
                 "about url(...) and src= in a text", "<link rel=icon href='data:,'>"):
        check(look(text) == [], f"nothing from elsewhere: {text[:45]}", look(text))
    for text, place in (('<script src="https://example.test/a.js">', "`src`"), ("<img src=a.png>", "`src`"), ('<img alt="a"\n src=" a.png">', "`src`"),
                        ('<link rel=stylesheet href="x.css">', "`<link>`"), ('<style>c{background:url("y.png")}</style>', "`url()`"),
                        ("<style>@import 'x.css';</style>", "`@import`")):
        check(len(look(text)) == 1 and place in look(text)[0] and "example" not in look(text)[0], f"from elsewhere: {text[:45]}", look(text))
    worst = 0.0
    for part in ("<a ", "< src", "<link ", "<a src= ", "@import ", " src   ", "<a" + " " * 200, "url( ", " "):
        began = time.monotonic()
        look("<a" + part * (pages.PAGE.max_bytes // len(part)))
        worst = max(worst, time.monotonic() - began)
    check(worst < 5, "and a page that is made to take long does not", worst)

    file.write_text(f"<p>{KEY}</p><img src='https://example.test/CANARY.png'>", encoding="utf-8")
    r = run(repo, "[BOT_CMD: /page out/tides.html]")
    note = images.trouble_note(r.troubles)
    check(len(r.posts) == 1 and len(r.troubles) == 2 and all(t.arrived for t in r.troubles), "a key and something from elsewhere: it goes out all the same", r.why)
    check(KEY.encode() not in b"".join(r.copies.values()) and b"[hidden" in b"".join(r.copies.values()), "without the key", r.copies)
    check(images.ARRIVED_NOTE in note and "did NOT reach" not in note and "CANARY" not in note and KEY not in note,
          "the note says where and never what", note)
    again = run(repo, "[BOT_CMD: /page out/tides.html]", prompt=note)
    check(len(again.posts) == 1 and again.troubles == [], "the turn that answers it hears no more, so it can't go round", again.why)
    gone = run(repo, "[BOT_CMD: /page out/gone.html]", prompt=note)
    check(len(gone.troubles) == 1, "but it does hear of one that did not arrive")

    with patched(file_store, without_keys=lambda _raw: 1 / 0):
        r = run(repo, "[BOT_CMD: /page out/tides.html]")
    check(not r.posts and not r.copies and "could not keep" in r.why[0], "when the filter breaks nothing goes out", r.why)


# --- Leaving again ---


def test_purge() -> None:
    print("the purge")
    repo = new_repo("purge")
    words = "zebra-Quartz & 7741-lantern"     # looks different inside a page
    (repo / "out" / "tides.html").write_text("<p>zebra-Quartz &amp; 7741-lantern</p>", encoding="utf-8")
    page = "[BOT_CMD: /page path=out/tides.html title=Marigold picture=out/tides.png]"
    for label, how in (("by the key in it", {"secret": "LATER"}), ("by its event", {"event": 1})):
        r = run(repo, page)
        event = r.events[0]["id"]
        (r.home / "bot.pid").unlink(missing_ok=True)
        if "event" in how:
            how = {"event": event}
        else:
            vault.add(words, "LATER")
        said = io.StringIO()
        with contextlib.redirect_stdout(said), contextlib.redirect_stderr(said):
            code = purge.run(r.home / "events.db", r.home, yes=True, **how)
        left = b"".join(p.read_bytes() for p in r.home.rglob("*") if p.is_file())
        check(code == purge.DONE and not list((r.home / "files").iterdir()) and not list((r.home / "pictures").iterdir()),
              f"{label}: the page and its picture are gone", (code, said.getvalue()[:600]))
        check(b"Marigold" not in left and b"Quartz" not in left, f"{label}: and its title with them")
        with contextlib.closing(reader.open_log(r.home / "events.db")) as conn:
            rows = [tuple(row) for row in conn.execute("SELECT * FROM events ORDER BY id")]
        fold = ThreadFold()
        for row in rows:
            fold.add((row[0], row[1], *row[3:]))
        check("Marigold" not in repr([i.parts for i in fold.everything()]), f"{label}: the search has no title of it")
        check(EventReader(r.home / "events.db").page_made(T, event, 1) is None, f"{label}: and the app nothing to open")


def test_git() -> None:
    print("the repo is public")
    if not (ROOT / ".git").exists():
        check(True, "skipped: this is no checkout")
        return
    names = [f"data/files/{'0' * 32}.page", f"data/files/.{'0' * 32}.page.tmp", "data/events.db", f"data/pictures/{'0' * 32}.png"]
    found = subprocess.run(["git", "check-ignore", *names], cwd=ROOT, capture_output=True, text=True).stdout.split()
    check(found == names, "no copy of a page can get into a commit", found)


def main() -> int:
    try:
        for test in (test_words, test_told, test_arrives, test_branch, test_refused, test_who, test_keeping, test_hints, test_purge, test_git):
            try:
                test()
            except Exception:
                traceback.print_exc()
                check(False, f"{test.__name__} crashed")
    finally:
        shutil.rmtree(TMP, ignore_errors=True)
    print(f"\n{len(FAILS)} failure(s)")
    for label in FAILS:
        print(f"  - {label}")
    return 1 if FAILS else 0


if __name__ == "__main__":
    sys.exit(main())
