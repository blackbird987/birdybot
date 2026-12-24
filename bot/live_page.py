"""The Live page of a project: what the files in its ``.live/`` folder may hold.

A project writes one JSON file per section ("card") and the owner's own app
draws them. This is the only check of those files. The server uses it before it
answers and the agent that writes them uses it through ``scripts/live_page.py``,
so the two can never disagree about what is right.

Stdlib only and free of any bot import, like ``fsutil``: the script runs with
whatever ``python3`` the other project has.

``check`` takes anything and never raises. It gives back a clean card, with the
parts that could not be read left out, and says about each of those where it is
(``blocks[2].rows[5].at``) and what was expected there. Never what was in it: the
message goes to a log and to a screen, and the value may be somebody's name or a
key. A file that is wrong as a whole becomes a card that says so, because a
result that is silently missing looks like nothing happened.

The format for whoever writes it: ``docs/live-page-guide.md``. Why it is like
this: ``docs/design/live-page.md``. Harness: ``python scripts/test_live_page.py``.
"""

from __future__ import annotations

import json
import math
import os
import re
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from typing import Any, NoReturn
from urllib.parse import urlsplit

FOLDER = ".live"
VERSION = 1

MAX_CARDS = 12
MAX_BYTES = 256 * 1024
MAX_BLOCKS = 12
MAX_STATS = 12
MAX_ROWS = 200
MAX_POINTS = 400
MAX_DECIMALS = 8
# Clocks of two programs on one machine agree. This is for rounding, and for a
# time that came from somewhere else.
MAX_AHEAD_SECS = 300
# No more entries than this are looked at, whatever else is in the folder.
MAX_LISTED = 1000
# After this many a file is wrong in general and the rest says nothing new.
MAX_LINES = 40

TONES = ("ok", "problem", "off")
FORMS = ("bars", "line")

# The most characters of each text. What is longer is cut.
CHARS = {
    "title": 60, "scope": 40, "value": 24, "label": 40, "caption": 200, "affix": 8,
    "row title": 80, "tag": 24, "row text": 200, "empty": 120, "word": 40, "text": 600,
    "point": 24, "kind": 40,
}
ID_CHARS = 80
URL_CHARS = 500

_NAME = re.compile(r"[a-z0-9][a-z0-9-]{0,39}")
# Control characters, line ends, and the marks that turn the direction of a
# line around: with those a name can rewrite the row it stands in.
_ODD = re.compile("[\x00-\x1f\x7f-\x9f\u2028\u2029\u200e\u200f\u202a-\u202e\u2066-\u2069]")
_KEY_TO_NAME = re.compile(r"[a-z_]{1,24}")
_LATEST = 4_000_000_000  # seconds. Milliseconds are far past it.
_BIGGEST = 1e15
_YEAR = 366 * 86_400


@dataclass(frozen=True)
class Checked:
    """One file. ``card`` holds everything the app needs, details included."""

    card: dict
    problems: list[str] = field(default_factory=list)   # parts that are not shown
    notes: list[str] = field(default_factory=list)      # shown, but not as written


@dataclass(frozen=True)
class Listing:
    """The names in a ``.live`` folder, without ``.json``."""

    names: list[str]
    problems: list[str]


def list_files(folder: str | os.PathLike) -> Listing | None:
    """Which files make up the page, or None when there is no page.

    Only names: nothing is opened. A folder that is itself a link is refused,
    since it would list a place outside the project.
    """
    found: set[str] = set()
    odd: set[str] = set()
    problems = []
    try:
        if os.path.islink(folder):
            return Listing([], [f"{FOLDER} is a link, and a link is never followed"])
        # Twice, because a file that is replaced while the folder is listed can be
        # missing from the list. One that is really gone is noticed when it is opened.
        crowded = [_scan(folder, found, odd) for _ in range(2)]
    except FileNotFoundError:
        return None
    except OSError:
        return Listing([], [f"{FOLDER} could not be opened. It has to be a folder"])
    if any(crowded):
        problems.append(f"There are more than {MAX_LISTED} files in {FOLDER}, so some can be missing here")
    if not found and not odd and not problems:
        return None
    names = sorted(found)
    if odd:
        problems.append(
            f"{_count(len(odd), 'file has', 'files have')} a name that can't be used: only small letters, "
            "digits and hyphens, at most 40, and then .json")
    if len(names) > MAX_CARDS:
        problems.append(f"There are {len(names)} files and a page takes {MAX_CARDS}. "
                        "The last ones by name are left out")
    return Listing(names[:MAX_CARDS], problems)


def _scan(folder: str | os.PathLike, names: set[str], odd: set[str]) -> bool:
    """Adds what is in there now. True when there is more than it looks at."""
    with os.scandir(folder) as entries:
        for n, entry in enumerate(entries):
            if n >= MAX_LISTED:
                return True
            stem, dot, ending = entry.name.rpartition(".")
            # Half-written files start with a dot or end in something else.
            if ending != "json" or not dot or entry.name.startswith("."):
                continue
            if _NAME.fullmatch(stem):
                names.add(stem)
            else:
                odd.add(entry.name)
    return False


def is_stale(updated_at: float | None, every: float | None, now: float) -> bool:
    """Whether whoever writes this seems to have stopped."""
    if updated_at is None or every is None:
        return False
    return now - updated_at > max(2 * every, every + 120)


def in_order(cards: Iterable[dict]) -> list[dict]:
    return sorted(cards, key=lambda c: (math.inf if c["order"] is None else c["order"], c["name"]))


def check(name: str, text: str | None, *, now: float,
          clean: Callable[[str], str] = str) -> Checked:
    """The card in ``text``. None is a file that could not be opened.

    ``clean`` gets each text by itself, before it is cut. The server gives the
    secret filter: over the whole file that would also hide a coin's name behind
    a label that says "token".
    """
    return _Check(now, clean).file(name, text)


def _count(n: int, one: str, many: str) -> str:
    return f"{n} {one if n == 1 else many}"


class _Object(dict):
    """A JSON object that remembers whether a key was in it twice."""

    twice = False


def _pairs(pairs: list[tuple[str, Any]]) -> _Object:
    made = _Object(pairs)
    made.twice = len(made) < len(pairs)
    return made


class _Broken(Exception):
    """This part can't be shown. What is wrong with it has been written down."""


class _Check:
    """One pass over one file: writes down what is wrong and goes on."""

    def __init__(self, now: float, clean: Callable[[str], str]) -> None:
        self._now = now
        self._clean = clean
        self._cleaned: dict[str, str] = {}   # the same labels come back in every row
        self._ids: set[str] = set()          # a row's page is found by card and id
        self.problems: list[str] = []
        self.unknown: list[str] = []
        self.notes: list[str] = []

    # --- The file ---

    def file(self, name: str, text: str | None) -> Checked:
        card: dict = {"name": name, "title": name, "updated_at": None, "every": None, "scope": None,
                      "order": None, "problem": None, "blocks": []}
        try:
            self._fill(card, text)
            card["problem"] = self._summary()
        except _Broken:
            card["problem"] = self.problems[-1]
        # A kind nobody knows has its own line on the page, so it is not in
        # ``problem``. For whoever wrote it, it is as wrong as the rest.
        return Checked(card, self.problems + self.unknown, self.notes)

    def _summary(self) -> str | None:
        if not self.problems:
            return None
        more = len(self.problems) - 1
        return self.problems[0] + (f" (and {more} more)" if more else "")

    def _fill(self, card: dict, text: str | None) -> None:
        if text is None:
            self._stop("The file could not be opened. It has to be a normal file, not a link")
        if len(text.encode("utf-8", "replace")) > MAX_BYTES:
            self._stop(f"The file is bigger than {MAX_BYTES // 1024} KB")
        try:
            # Some languages put this mark in front of every UTF-8 file.
            value = json.loads(text.removeprefix("\ufeff"), object_pairs_hook=_pairs)
        except RecursionError:
            self._stop("The file is nested too deep")
        except ValueError as exc:
            # Only the place: the message of the parser can quote the file.
            line = getattr(exc, "lineno", None)
            self._stop("The file is not valid JSON" + (f" (line {line})" if line else ""))
        card_in = self._object(value, "", (
            "v", "title", "updated_at", "every", "scope", "order", "blocks"))
        if card_in.get("v") != VERSION or isinstance(card_in.get("v"), bool):
            self._stop(f"v has to be {VERSION}")
        card["title"] = self._need(card_in, "", "title", "title")
        updated = self._time(card_in, "", "updated_at", required=True)
        if updated > self._now + MAX_AHEAD_SECS:
            self._stop("updated_at is in the future")
        if "every" not in card_in:
            self._stop("every is missing: the seconds between two writes, or null for something made once")
        every = None if card_in["every"] is None else self._number(card_in["every"]) or 0
        if every is not None and not 0 < every <= _YEAR:
            self._stop("every has to be a number of seconds above 0, or null")
        blocks = card_in.get("blocks")
        if not isinstance(blocks, list) or not blocks:
            self._stop(f"blocks has to be a list of 1 to {MAX_BLOCKS} blocks")

        card["updated_at"], card["every"] = updated, every
        card["scope"] = self._text(card_in, "", "scope", "scope")
        if card_in.get("order") is not None:
            card["order"] = self._number(card_in["order"])
            if card["order"] is None:
                self._wrong("order", "has to be a number")
        card["blocks"] = self._blocks(blocks, "blocks", deep=False)

    def _blocks(self, blocks: list, place: str, *, deep: bool) -> list[dict]:
        if len(blocks) > MAX_BLOCKS:
            self._wrong(place, f"has {len(blocks)} blocks and takes {MAX_BLOCKS}")
        found = []
        for i, block in enumerate(blocks[:MAX_BLOCKS]):
            at = f"{place}[{i}]"
            try:
                found.append(self._block(block, at, deep))
            except _Broken:
                pass
        return found

    def _block(self, block: Any, place: str, deep: bool) -> dict:
        if not isinstance(block, dict):
            self._stop(place, "has to be an object")
        kind = block.get("kind")
        if not isinstance(kind, str) or not kind:
            self._stop(f"{place}.kind", f"has to be one of {', '.join(KINDS)}")
        if kind not in KINDS:
            self._add(self.unknown, f"{place}.kind has to be one of {', '.join(KINDS)}")
            return {"kind": "unknown", "name": self._shown(kind, place, "kind")}
        checker, keys = KINDS[kind]
        self._object(block, place, ("kind", "title", *keys))
        made = {"kind": kind, "title": self._text(block, place, "title", "title")}
        return made | checker(self, block, place, deep)

    # --- The kinds ---

    def _stats(self, block: dict, place: str, _deep: bool) -> dict:
        items = self._list(block, place, "stats", MAX_STATS, least=1)

        def stat(item: dict, at: str) -> dict:
            return {
                "value": self._need(item, at, "value", "value"),
                "label": self._need(item, at, "label", "label"),
                "tone": self._tone(item, at),
            }

        stats = self._each(items, f"{place}.stats", ("value", "label", "tone"), stat)
        if not stats:
            raise _Broken
        return {"stats": stats}

    def _chart(self, block: dict, place: str, _deep: bool) -> dict:
        form = block.get("form")
        if form not in FORMS:
            self._stop(f"{place}.form", f"has to be one of {', '.join(FORMS)}")
        points = self._list(block, place, "points")
        first = max(0, len(points) - MAX_POINTS)
        if first:
            self._wrong(f"{place}.points", f"has {len(points)} points and takes {MAX_POINTS}: only the last are shown")

        def point(item: dict, at: str) -> dict:
            label = self._need(item, at, "label", "point")
            if "value" not in item:
                self._stop(f"{at}.value", "is missing: a number, or null for a gap")
            value = item["value"]
            if value is not None and (value := self._number(value)) is None:
                self._wrong(f"{at}.value", "has to be a number, or null for a gap")
            return {"label": label, "value": value}

        decimals = block.get("decimals")
        if decimals is not None and not (_whole(decimals) and 0 <= decimals <= MAX_DECIMALS):
            self._wrong(f"{place}.decimals", f"has to be a whole number from 0 to {MAX_DECIMALS}")
            decimals = None
        return {
            "form": form,
            "points": self._each(points[first:], f"{place}.points", ("label", "value"), point, first=first),
            "prefix": self._text(block, place, "prefix", "affix", strip=False) or "",
            "suffix": self._text(block, place, "suffix", "affix", strip=False) or "",
            "decimals": decimals,
            "caption": self._text(block, place, "caption", "caption"),
        }

    def _rows(self, block: dict, place: str, deep: bool) -> dict:
        rows = self._list(block, place, "rows")
        total = block.get("total")
        if total is not None and not (_whole(total) and 0 <= total <= _BIGGEST):
            self._wrong(f"{place}.total", "has to be a whole number, or be left out")
            total = None
        if total is not None and total < len(rows):
            self._wrong(f"{place}.total", "is smaller than the number of rows")
            total = None
        if len(rows) > MAX_ROWS:
            self._add(self.notes, f"{place}.rows has {len(rows)} rows: the first {MAX_ROWS} are shown")
            total = total or len(rows)
        seen = set() if deep else self._ids

        def row(item: dict, at: str) -> dict:
            if isinstance(item.get("id"), str) and self._hides(item["id"]):
                # Hidden, they would all be the same one.
                self._stop(f"{at}.id", "looks like a key, so it can't be an id")
            id_ = self._need(item, at, "id", None)
            if len(id_) > ID_CHARS:
                self._stop(f"{at}.id", f"has to be at most {ID_CHARS} characters")
            if id_ in (".", ".."):
                self._stop(f"{at}.id", "can't be only dots")   # it goes in an address
            if id_ in seen:
                self._stop(f"{at}.id", "is used by an earlier row too")
            made = {
                "id": id_,
                "title": self._need(item, at, "title", "row title"),
                "tag": self._text(item, at, "tag", "tag"),
                "text": self._text(item, at, "text", "row text"),
                "value": self._text(item, at, "value", "value"),
                "at": self._time(item, at, "at"),
                "tone": self._tone(item, at),
                "detail": None,
            }
            seen.add(id_)
            detail = item.get("detail")
            if detail is None:
                return made
            if deep:
                self._wrong(f"{at}.detail", "is one level too deep: a list inside a detail has none of its own")
            elif not isinstance(detail, list) or not detail:
                self._wrong(f"{at}.detail", f"has to be a list of 1 to {MAX_BLOCKS} blocks")
            else:
                made["detail"] = self._blocks(detail, f"{at}.detail", deep=True) or None
            return made

        return {
            "rows": self._each(rows[:MAX_ROWS], f"{place}.rows", (
                "id", "title", "tag", "text", "value", "at", "tone", "detail"), row),
            "total": total,
            "empty": self._text(block, place, "empty", "empty"),
        }

    def _status(self, block: dict, place: str, _deep: bool) -> dict:
        return {
            "word": self._need(block, place, "word", "word"),
            "tone": self._tone(block, place, required=True),
            "text": self._text(block, place, "text", "row text"),
            "at": self._time(block, place, "at"),
        }

    def _paragraph(self, block: dict, place: str, _deep: bool) -> dict:
        return {"text": self._need(block, place, "text", "text")}

    def _link(self, block: dict, place: str, _deep: bool) -> dict:
        label = self._need(block, place, "label", "label")
        url = block.get("url")
        at = f"{place}.url"
        if not isinstance(url, str) or not _is_link(url):
            self._stop(at, f"has to be a link that starts with https:// or http://, at most {URL_CHARS} characters")
        if self._hides(url):
            self._stop(at, "holds something that looks like a key")
        return {"label": label, "url": url}

    # --- The fields ---

    @staticmethod
    def _add(where: list[str], line: str) -> None:
        if len(where) < MAX_LINES:
            where.append(line)

    def _wrong(self, place: str, expected: str = "") -> None:
        self._add(self.problems, f"{place} {expected}".strip())

    def _stop(self, place: str, expected: str = "") -> NoReturn:
        """Write it down and give up on this part."""
        self._wrong(place, expected)
        raise _Broken

    def _object(self, value: Any, place: str, known: tuple[str, ...]) -> dict:
        if not isinstance(value, dict):
            self._stop(place, "has to be an object") if place else self._stop("The file has to hold one object")
        at = f"{place}: " if place else ""
        if getattr(value, "twice", False):
            self._wrong("", f"{at}the same key is in here twice, and only the last one counts")
        for key in value:
            if key not in known:
                name = f"the key {key}" if _KEY_TO_NAME.fullmatch(key) else "a key"
                self._add(self.notes, f"{at}{name} is not in the format and is not shown")
                break
        return value

    def _list(self, block: dict, place: str, key: str, most: int | None = None, least: int = 0) -> list:
        value = block.get(key)
        if not isinstance(value, list) or len(value) < least:
            size = f" of {least} to {most}" if most else ""
            self._stop(f"{place}.{key}", f"has to be a list{size}")
        if most and len(value) > most:
            self._wrong(f"{place}.{key}", f"has {len(value)} and takes {most}")
            return value[:most]
        return value

    def _each(self, items: list, place: str, known: tuple[str, ...],
              make: Callable[[dict, str], dict], *, first: int = 0) -> list[dict]:
        """``make`` for each item. One that is broken is left out."""
        made = []
        for i, item in enumerate(items, first):
            at = f"{place}[{i}]"
            try:
                made.append(make(self._object(item, at, known), at))
            except _Broken:
                pass
        return made

    def _need(self, item: dict, place: str, key: str, cap: str | None) -> str:
        text = self._text(item, place, key, cap)
        if text is None:
            if not isinstance(item.get(key), (str, type(None))):
                raise _Broken   # it has been written down
            self._stop(_join(place, key), "has to be a text that is not empty")
        return text

    def _text(self, item: dict, place: str, key: str, cap: str | None, *, strip: bool = True) -> str | None:
        value = item.get(key)
        if value is None:
            return None
        if not isinstance(value, str):
            self._wrong(_join(place, key), "has to be a text")
            return None
        return self._shown(value, _join(place, key), cap, strip=strip) or None

    def _shown(self, value: str, place: str, cap: str | None, *, strip: bool = True) -> str:
        """As the page has it: one line, filtered, and cut last of all."""
        line = _line(value, strip=strip)
        text = self._filter(line)
        if text != line:
            self._add(self.notes, f"{place} holds something the secret filter hides")
        if cap is not None and len(text) > CHARS[cap]:
            self._add(self.notes, f"{place} is longer than {CHARS[cap]} characters and is cut")
            text = text[:CHARS[cap] - 1].rstrip() + "…"
        return text

    def _hides(self, value: str) -> bool:
        line = _line(value)
        return self._filter(line) != line

    def _filter(self, text: str) -> str:
        if text not in self._cleaned:
            self._cleaned[text] = self._clean(text)
        return self._cleaned[text]

    def _tone(self, item: dict, place: str, *, required: bool = False) -> str | None:
        tone = item.get("tone")
        if tone in TONES if isinstance(tone, str) else (tone is None and not required):
            return tone
        at, expected = _join(place, "tone"), f"has to be one of {', '.join(TONES)}"
        if required:
            self._stop(at, expected)
        self._wrong(at, expected)
        return None

    def _time(self, item: dict, place: str, key: str, *, required: bool = False) -> float | None:
        if item.get(key) is None and not required:
            return None
        value = self._number(item.get(key))
        if value is not None and 0 < value < _LATEST:
            return value
        at, expected = _join(place, key), "has to be a time in seconds since 1970"
        if required:
            self._stop(at, expected)
        self._wrong(at, expected)
        return None

    @staticmethod
    def _number(value: Any) -> float | None:
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            return None
        # Compared first: a whole number can be too big to become a float.
        return value if -_BIGGEST <= value <= _BIGGEST else None


def _line(value: str, *, strip: bool = True) -> str:
    # Half an emoji cannot be sent.
    line = _ODD.sub(" ", value.encode("utf-8", "replace").decode("utf-8"))
    return " ".join(line.split()) if strip else line


def _join(place: str, key: str) -> str:
    return f"{place}.{key}" if place else key


def _whole(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _is_link(url: str) -> bool:
    if len(url) > URL_CHARS or not url.isprintable() or " " in url:
        return False
    try:
        parts = urlsplit(url)
        return parts.scheme in ("http", "https") and bool(parts.hostname) and "@" not in parts.netloc
    except ValueError:
        return False


# Every kind of block: what checks it, and its keys besides ``kind`` and
# ``title``. A new one also needs its type in app/contract/api.ts, a component
# in app/src/components/live, a part of the guide and a sample. The harness
# fails when one of those is missing.
KINDS: dict[str, tuple[Callable[[_Check, dict, str, bool], dict], tuple[str, ...]]] = {
    "stats": (_Check._stats, ("stats",)),
    "chart": (_Check._chart, ("form", "points", "prefix", "suffix", "decimals", "caption")),
    "list": (_Check._rows, ("rows", "total", "empty")),
    "status": (_Check._status, ("word", "tone", "text", "at")),
    "text": (_Check._paragraph, ("text",)),
    "link": (_Check._link, ("label", "url")),
}
