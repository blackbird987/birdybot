"""What counts as the same words when somebody searches.

One function, ``fold``, goes over what is put in the index, over the question and
over a text that is read again, so the three can never disagree. SQLite's own
folding plays no part. ``app/src/lib/words.ts`` does the same for the marks on the
screen, and both are held to ``app/fixtures/search-cases.json``.

Design note: ``docs/design/search.md``.
"""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Sequence

# More than anybody types. What is behind it is not looked for.
MAX_QUESTION = 300
# A half word needs three characters to be in the index.
SHORT = 3
_MAX_TRIGRAMS = 48

# Letters that are one character of their own, so no accent comes off them, and
# marks that have more than one form.
_ALIKE = {
    "ø": "o", "ł": "l", "đ": "d", "ð": "d", "þ": "th", "æ": "ae", "œ": "oe", "ħ": "h", "ŧ": "t", "ı": "i", "ĸ": "k",
    **dict.fromkeys("\u2018\u2019\u201a\u201b\u2032\u02bc\u02b9", "'"),
    **dict.fromkeys("\u201c\u201d\u201e\u201f\u2033\u00ab\u00bb", '"'),
    **dict.fromkeys("\u2010\u2011\u2012\u2013\u2014\u2015\u2212", "-"),
}
_SPACES = frozenset("\t\n\v\f\r\x85")
_MARKS = "*_`~|"


def _one(char: str) -> str:
    """One character, folded. Nothing in here depends on what is next to it."""
    out = []
    for c in unicodedata.normalize("NFKD", unicodedata.normalize("NFKD", char).casefold()):
        kind = unicodedata.category(c)
        if c in _SPACES or kind[0] == "Z":
            out.append(" ")
        elif kind[0] != "C" and kind not in ("Mn", "Me"):
            out.append(_ALIKE.get(c, c))
    return "".join(out)


class _Table(dict):
    def __missing__(self, code: int) -> str:
        self[code] = found = _one(chr(code))
        return found


_TABLE = _Table()
# A star, an underscore and the like stay inside a word and go at its edge, where
# they are how a text is written: ``max_tokens`` keeps it, ``**new**`` does not.
_LOOSE = re.compile(rf"(?<![^\W_]|[{_MARKS}])[{_MARKS}]+|[{_MARKS}]+(?![^\W_]|[{_MARKS}])")
_WIDE = re.compile(r" {2,}")


def fold(text: str) -> str:
    """Without accents, capitals, invisible characters and marks of writing."""
    return _WIDE.sub(" ", _LOOSE.sub("", text.translate(_TABLE))).strip(" ")


def folded(text: str) -> tuple[str, list[int]]:
    """The same as ``fold``, with the place in ``text`` of every character."""
    chars: list[str] = []
    places: list[int] = []
    for at, char in enumerate(text):
        for c in _TABLE[ord(char)]:
            chars.append(c)
            places.append(at)
    whole = "".join(chars)
    loose = {i for m in _LOOSE.finditer(whole) for i in range(*m.span())}
    out: list[str] = []
    where: list[int] = []
    for i, c in enumerate(chars):
        if i in loose or c == " " and (not out or out[-1] == " "):
            continue
        out.append(c)
        where.append(places[i])
    if out and out[-1] == " ":
        out.pop()
        where.pop()
    return "".join(out), where


# --- What somebody sees of a text ---

_FENCE = re.compile(r"^[ \t]*(```|~~~)[^\n`]*\n(.*?)(?:^[ \t]*\1[ \t]*$|\Z)", re.M | re.S)
_CODE = re.compile(r"(?<!`)(`+)(?!`)(.+?)(?<!`)\1(?!`)")
_ESCAPED = re.compile(r"\\([*_`~|\\#>\[\]()-])")
_LINK = re.compile(r"!?\[([^\[\]\n]*)\]\(<?[^()\s]*(?:\([^()\s]*\)[^()\s]*)*>?(?: \"[^\"\n]*\")?\)")
_BARE = re.compile(r"<(https?://[^\s<>]+)>")
_LINE = re.compile(r"^[ \t]*(?:>+[ \t]?)*[ \t]*(?:\[!\w+\][ \t]*|#{1,6}[ \t]+|-#[ \t]+|[-*+][ \t]+(?:\[[ xX]\][ \t]+)?)?", re.M)
_RULE = re.compile(r"^[ \t|:*_-]*-[ \t|:*_-]*$\n?", re.M)
# With an end to how far a mark looks for its other half, or a text full of them takes
# seconds. What stays behind is loose, and goes with the fold.
_PAIRS = (
    re.compile(r"(\*\*|__|~~|\|\|)(?=\S)(.{1,1000}?)(?<=\S)\1"),
    re.compile(r"(\*)(?=[^\s*])([^*\n]{0,1000}?)(?<=[^\s*])\*"),
    re.compile(r"(?<!\w)(_)(?=[^\s_])([^\n]{0,1000}?)(?<=[^\s_])_(?!\w)"),
)
_KEPT = re.compile("\0(\\d+)\0")


def visible(text: str) -> str:
    """The words on the screen: no stars, no address behind a link, code as it is.

    Close to how the app draws it and no more than that: where the two differ, the
    marks fall on the whole message. ``fold`` takes loose marks out once more.
    """
    kept: list[str] = []

    def keep(what: str) -> str:
        kept.append(what)
        return f"\0{len(kept) - 1}\0"

    text = text.replace("\0", "").replace("\r\n", "\n")
    if any(mark in text for mark in "`\\") or "~~~" in text:
        text = _FENCE.sub(lambda m: keep(m[2]), text)
        text = _CODE.sub(lambda m: keep(m[2]), text)
        text = _ESCAPED.sub(lambda m: keep(m[1]), text)
    text = _BARE.sub(r"\1", _LINK.sub(r"\1", text))
    text = _LINE.sub("", _RULE.sub("", text))
    for pair in _PAIRS:
        text = pair.sub(r"\2", text)
    if kept:
        # An escaped star inside code was kept first, so that is put back first.
        for _ in range(3):
            if "\0" not in text:
                break
            text = _KEPT.sub(lambda m: kept[int(m[1])], text)
    return text.replace("\0", "")


# --- The question ---

_EDGES = "\"'()[]{}<>,*"


def words(question: str) -> list[str]:
    """What has to be in a text, folded. Nothing somebody types is an operator."""
    found = []
    for word in fold(question[:MAX_QUESTION]).split(" "):
        word = word.strip(_EDGES)
        if word not in found and any(c.isalnum() or ord(c) > 0x2000 for c in word):
            found.append(word)
    return found


def match(wanted: Sequence[str]) -> str | None:
    """For the index: every run of three characters, quoted. None when all words are
    too short for it. The index says "maybe", so each find is read again."""
    parts = list(dict.fromkeys(word[i:i + SHORT] for word in wanted for i in range(len(word) - SHORT + 1)))
    if len(parts) > _MAX_TRIGRAMS:
        step = len(parts) / _MAX_TRIGRAMS
        parts = [parts[int(i * step)] for i in range(_MAX_TRIGRAMS)]
    return " AND ".join('"' + part.replace('"', '""') + '"' for part in parts) or None


def holds(text: str, wanted: Sequence[str]) -> bool:
    """Whether all of them are in a folded text."""
    return bool(wanted) and all(word in text for word in wanted)


# --- The line that is shown ---

_LINE_CHARS = 220
_FRAGMENTS = 3


def places(text: str, wanted: Sequence[str]) -> list[tuple[int, int]]:
    """Where they are in ``text``, from and to, in order and none over another."""
    spans = []
    begin = 0
    for row in text.split("\n"):
        # A word has no space in it, so it never goes on in the next line, and most
        # lines need no map.
        whole = fold(row)
        if any(word in whole for word in wanted):
            found, where = folded(row)
            for word in wanted:
                at = found.find(word)
                while word and at >= 0:
                    end = begin + where[at + len(word) - 1] + 1
                    while end < len(text) and not _TABLE[ord(text[end])]:
                        end += 1    # the accent that belongs to it
                    spans.append((begin + where[at], end))
                    at = found.find(word, at + len(word))
        begin += len(row) + 1
    spans.sort()
    merged: list[tuple[int, int]] = []
    for start, end in spans:
        if merged and start <= merged[-1][1]:
            merged[-1] = (merged[-1][0], max(end, merged[-1][1]))
        else:
            merged.append((start, end))
    return merged


def _windows(text: str, wanted: Sequence[str], spans: list[tuple[int, int]]) -> list[tuple[int, int]]:
    """The parts of the text to show: one that has every word, or a few."""
    has = [frozenset(w for w in wanted if w in fold(text[a:b])) for a, b in spans]
    everything = frozenset().union(*has)
    best = None
    for i in range(len(spans)):
        seen: set[str] = set()
        for j in range(i, len(spans)):
            if spans[j][1] - spans[i][0] > _LINE_CHARS - 40:
                break
            seen |= has[j]
            if seen == everything:
                if best is None or spans[j][1] - spans[i][0] < best[1] - best[0]:
                    best = (spans[i][0], spans[j][1])
                break
    if best is not None:
        return [_around(text, *best, _LINE_CHARS)]
    picked: list[tuple[int, int]] = []
    left = set(everything)
    for (start, end), of in zip(spans, has, strict=True):
        if len(picked) < _FRAGMENTS and of & left:
            left -= of
            picked.append(_around(text, start, min(end, start + _LINE_CHARS), _LINE_CHARS // _FRAGMENTS))
    merged = picked[:1]
    for start, end in picked[1:]:
        if start <= merged[-1][1] + 1:
            merged[-1] = (merged[-1][0], max(end, merged[-1][1]))
        else:
            merged.append((start, end))
    return merged


def _around(text: str, start: int, end: int, size: int) -> tuple[int, int]:
    room = max(0, size - (end - start))
    low = max(0, start - room // 3)
    high = min(len(text), end + room - (start - low))
    # From the start of a word, unless that is far away.
    while low and low < start and not text[low - 1].isspace():
        low += 1
    cut = high
    while high < len(text) and cut > end and not text[cut].isspace():
        cut -= 1
    return low, cut if cut > end else high


def line(text: str, wanted: Sequence[str]) -> list[dict]:
    """``SearchPiece`` in app/contract/api.ts: the text around the words."""
    spans = places(text, wanted)
    if not spans:
        short = " ".join(text[:_LINE_CHARS * 2].split())
        return [{"text": short[:_LINE_CHARS] + ("…" if len(short) > _LINE_CHARS else "")}] if short else []
    pieces: list[dict] = []

    def put(part: str, marked: bool) -> None:
        part = re.sub(r"\s+", " ", part)
        if pieces and pieces[-1]["text"].endswith(" "):
            part = part.lstrip(" ")
        if part:
            pieces.append({"text": part} | ({"marked": True} if marked else {}))

    at = 0
    for low, high in _windows(text, wanted, spans):
        if low > at:
            put("… " if not at else " … ", False)
        at = low
        for start, end in spans:
            start, end = max(start, low), min(end, high)
            if start < end:
                put(text[at:start], False)
                put(text[start:end], True)
                at = end
        put(text[at:high], False)
        at = high
    if text[at:].strip():
        put("…", False)
    joined: list[dict] = []
    for piece in pieces:
        if joined and joined[-1].get("marked") == piece.get("marked"):
            joined[-1]["text"] += piece["text"]
        else:
            joined.append(piece)
    return joined
