#!/usr/bin/env python3
"""The Live page of a project: how to make one, and whether the files are right.

    python3 /home/quincy/Programming/claude-telegram-bot/scripts/live_page.py <command>

    guide             what the page is for and how a project gets on it
    check [folder]    every problem in the files, with its place
    show [folder]     the page as plain text, in the order the owner sees it

Called by sessions that work in some other repo, so it runs from any folder with
the standard library alone. ``folder`` is ``.live`` in the project this is run
from, unless another one is given. The rules are those of the server, from the
same file (bot/live_page.py). Reads only. Why it is like this:
docs/design/live-page.md. Harness: ``python scripts/test_live_page.py``.

Exit codes: 0 fine, maybe with warnings, 1 `check` found problems, 2 the command
made no sense.
"""

from __future__ import annotations

import argparse
import contextlib
import io
import os
import subprocess
import sys
import time
from collections.abc import Callable
from pathlib import Path

# Called from every repo at once, by sessions that do not own this checkout.
sys.dont_write_bytecode = True
ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from bot import live_page  # noqa: E402
from bot.fsutil import read_contained_text  # noqa: E402

GUIDE = ROOT / "docs" / "live-page-guide.md"


def secret_filter() -> Callable[[str], str] | None:
    """The filter the server puts over every text, or None when this python
    can't load it. It needs the bot's own packages, so this may start the script
    again under the bot's python. So call it before anything is printed, and
    find the folder before that, because it leaves the current one."""
    try:
        with contextlib.redirect_stderr(io.StringIO()):
            import _bootstrap  # noqa: F401
        # The settings name the data folder from the current one and make it.
        # That must not happen in somebody's project.
        os.chdir(ROOT)
        from bot.platform.redact import redact_secrets
    except Exception:
        return None
    return redact_secrets


def git(folder: Path, *args: str) -> subprocess.CompletedProcess | None:
    try:
        return subprocess.run(["git", "-C", str(folder), *args], capture_output=True, text=True,
                              encoding="utf-8", errors="replace", timeout=20)
    except (OSError, subprocess.SubprocessError):
        return None


def find_folder(given: str | None) -> Path:
    if given:
        return Path(os.path.abspath(given))
    top = git(Path.cwd(), "rev-parse", "--show-toplevel")
    root = Path(top.stdout.strip()) if top and top.returncode == 0 and top.stdout.strip() else Path.cwd()
    return root / live_page.FOLDER


def read(folder: Path, names: list[str], now: float, clean: Callable[[str], str] | None) -> list[live_page.Checked]:
    """Every card, in the order of the page."""
    found = {}
    for name in names:
        file = f"{name}.json"
        text = read_contained_text(folder.parent, os.path.join(folder.name, file),
                                   max_bytes=live_page.MAX_BYTES + 1)
        if text is None and not os.path.lexists(folder / file):
            continue   # taken away since the folder was listed
        found[name] = live_page.check(name, text, now=now, clean=clean or str)
    return [found[card["name"]] for card in live_page.in_order(c.card for c in found.values())]


# --- check -----------------------------------------------------------------


def not_ignored(folder: Path) -> bool:
    """Whether git would take these files along."""
    asked = git(folder.parent, "check-ignore", "-q", f"{folder.name}/any.json")
    return asked is not None and asked.returncode == 1


def main_checkout(folder: Path) -> Path | None:
    """Where the project itself lives, when this is a build's own copy of it."""
    asked = git(folder.parent, "rev-parse", "--path-format=absolute", "--git-dir", "--git-common-dir")
    if asked is None or asked.returncode != 0:
        return None
    own, _, shared = asked.stdout.strip().partition("\n")
    return Path(shared).parent if shared and own != shared else None


def cmd_check(folder: Path) -> int:
    clean = secret_filter()
    now = time.time()
    listing = live_page.list_files(folder)
    print(f"{folder}")
    if listing is None:
        print("PROBLEM  There are no result files here, so the project has no Live page.")
        return 1
    problems, warnings = list(listing.problems), []
    checked = read(folder, listing.names, now, clean)
    for one in checked:
        card = one.card
        file = f"{card['name']}.json"
        problems += [f"{file}: {p}" for p in one.problems]
        warnings += [f"{file}: {n}" for n in one.notes]
        if live_page.is_stale(card["updated_at"], card["every"], now):
            warnings.append(f"{file}: is old. The last update was {ago(now - card['updated_at'])} and it says "
                            f"there is one every {span(card['every'])}")
    if not_ignored(folder):
        warnings.append(f"git does not ignore {folder.name}/: add it to .gitignore")
    if clean is None:
        warnings.append("not checked: whether a text holds something the secret filter hides. "
                        "The filter could not be loaded here")
    for line in problems:
        print(f"PROBLEM  {line}")
    for line in warnings:
        print(f"warning  {line}")
    cards = ", ".join(one.card["name"] for one in checked) or "none"
    print(f"{len(checked)} card(s): {cards}. {len(problems)} problem(s), {len(warnings)} warning(s).")
    if main := main_checkout(folder):
        print(f"This is a build's own copy of the project. The owner's page reads {main / live_page.FOLDER}")
    return 1 if problems else 0


# --- show ------------------------------------------------------------------


def span(secs: float) -> str:
    """A length of time in one unit."""
    for size, unit in ((86_400, "d"), (3600, "h"), (60, "min")):
        if secs >= size:
            return f"{secs / size:.0f} {unit}"
    return f"{max(0, secs):.0f} s"


def ago(secs: float) -> str:
    if secs <= -60:
        return f"in {span(-secs)}"
    return "just now" if secs < 60 else f"{span(secs)} ago"


TONES = {"ok": "[ok] ", "problem": "[problem] ", "off": "[off] ", None: ""}


def amount(chart: dict, value: float) -> str:
    decimals = chart["decimals"]
    text = f"{abs(value):,.{decimals}f}" if decimals is not None else f"{abs(value):,}"
    return f"{'-' if value < 0 else ''}{chart['prefix']}{text}{chart['suffix']}"


def draw(blocks: list[dict], now: float, indent: str) -> None:
    def line(text: str) -> None:
        print(f"{indent}{text}")

    for block in blocks:
        if block.get("title"):
            line(f"{block['title']}:")
        kind = block["kind"]
        if kind == "stats":
            for stat in block["stats"]:
                line(f"{TONES[stat['tone']]}{stat['value']}  {stat['label']}")
        elif kind == "chart":
            known = [p for p in block["points"] if p["value"] is not None]
            line(f"({block['form']}, {len(block['points'])} points)")
            if known:
                for word, point in (("highest", max(known, key=lambda p: p["value"])),
                                    ("lowest", min(known, key=lambda p: p["value"])), ("latest", known[-1])):
                    line(f"  {word} {amount(block, point['value'])}, {point['label']}")
            if block["caption"]:
                line(block["caption"])
        elif kind == "list":
            for row in block["rows"]:
                parts = [row["title"], row["tag"] and f"({row['tag']})", row["text"], row["value"],
                         row["at"] and ago(now - row["at"])]
                line(f"- {TONES[row['tone']]}{'  '.join(filter(None, parts))}")
                draw(row["detail"] or [], now, indent + "    ")
            if not block["rows"]:
                line(block["empty"] or "Nothing yet")
            if (block["total"] or 0) > len(block["rows"]):
                line(f"  {len(block['rows'])} of {block['total']}")
        elif kind == "status":
            line(f"{TONES[block['tone']]}{block['word']}")
            for more in (block["text"], block["at"] and f"since {ago(now - block['at'])}"):
                if more:
                    line(f"  {more}")
        elif kind == "text":
            line(block["text"])
        elif kind == "link":
            line(f"{block['label']}: {block['url']}")
        else:
            line(f"(a block of a kind that is not known: {block['name']})")


def cmd_show(folder: Path) -> int:
    clean = secret_filter()
    now = time.time()
    listing = live_page.list_files(folder)
    if listing is None:
        print(f"There are no result files in {folder}, so the project has no Live page.")
        return 0
    for line in listing.problems:
        print(f"{line}\n")
    for one in read(folder, listing.names, now, clean):
        card = one.card
        when = card["updated_at"] and ago(now - card["updated_at"])
        old = "old" if live_page.is_stale(card["updated_at"], card["every"], now) else None
        aside = ", ".join(filter(None, (card["scope"], when, old)))
        print(f"== {card['title']}{f' ({aside})' if aside else ''}")
        if card["problem"]:
            what = "Part of this" if card["blocks"] else "This result"
            print(f"  {what} could not be read: {card['problem']}")
        draw(card["blocks"], now, "  ")
        print()
    return 0


def cmd_guide() -> int:
    print(GUIDE.read_text(encoding="utf-8").replace("{script}", str(Path(__file__).resolve())))
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description="The Live page of a project.")
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("guide", help="what the page is for and how a project gets on it")
    for name, text in (("check", "every problem in the files"), ("show", "the page as plain text")):
        commands.add_parser(name, help=text).add_argument("folder", nargs="?", help="default: .live in this project")
    args = parser.parse_args()
    for stream in (sys.stdout, sys.stderr):
        with contextlib.suppress(AttributeError, ValueError):
            stream.reconfigure(encoding="utf-8", errors="replace")
    if args.command == "guide":
        return cmd_guide()
    return (cmd_check if args.command == "check" else cmd_show)(find_folder(args.folder))


if __name__ == "__main__":
    sys.exit(main())
