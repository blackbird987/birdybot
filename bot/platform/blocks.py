"""Where a markdown text may be cut.

One cutter for every place that splits an answer: a table, a point with what
stands under it, a quote and a code block stay whole when they fit in one
piece. What does not fit is cut between lines, and goes on as what it was.
"""

from __future__ import annotations

import re
from typing import NamedTuple

_FENCE = re.compile(r"[ \t]*(`{3,}(?=[^`\n]*$)|~{3,})")
_QUOTE = re.compile(r" {0,3}>")
_ITEM = re.compile(r"( *)(?:[-*+]|\d{1,9}[.)])[ \t]+\S")
_TITLE = re.compile(r" {0,3}#{1,6}[ \t]|\*\*[^*\n]+\*\*[ \t]*$")
_TABLE_RULE = re.compile(r"[ \t]*\|?[ \t]*:?-+:?[ \t]*(?:\|[ \t]*:?-*:?[ \t]*)+$")

# Below this there is nothing to choose.
_SMALL = 40


class Block(NamedTuple):
    kind: str          # "fence", "table", "quote", "item", "title" or "text"
    start: int
    end: int           # with the empty lines after it


def fence_end(lines: list[str], at: int) -> int:
    """The line after the code block that begins at ``at``, or ``at`` when none does."""
    opened = _FENCE.match(lines[at])
    if not opened:
        return at
    mark = opened[1]
    for i in range(at + 1, len(lines)):
        line = lines[i].strip()
        if len(line) >= len(mark) and not line.strip(mark[0]):
            return i + 1
    return len(lines)


def _indent(line: str) -> int:
    return len(line) - len(line.lstrip(" "))


def _begins(lines: list[str], i: int) -> str:
    line = lines[i]
    if _FENCE.match(line):
        return "fence"
    if _QUOTE.match(line):
        return "quote"
    if _ITEM.match(line):
        return "item"
    if _TITLE.match(line):
        return "title"
    if "|" in line and i + 1 < len(lines) and _TABLE_RULE.match(lines[i + 1]):
        return "table"
    return "text"


def _item_end(lines: list[str], at: int) -> int:
    """A point runs on over everything that is further in, and over an empty
    line when more of it follows."""
    inside, i = _indent(lines[at]) + 2, at + 1
    while i < len(lines):
        if not lines[i].strip():
            following = next((n for n in range(i, len(lines)) if lines[n].strip()), None)
            if following is None or _indent(lines[following]) < inside:
                return i
            i = following
        elif _indent(lines[i]) >= inside:
            i = max(fence_end(lines, i), i + 1)
        elif _begins(lines, i) == "text":
            i += 1
        else:
            return i
    return i


def blocks(text: str) -> list[Block]:
    """The blocks at the top level, next to each other from the first to the last character."""
    lines = text.split("\n")
    starts = [0]
    for line in lines:
        starts.append(starts[-1] + len(line) + 1)
    found: list[Block] = []
    i = 0
    while i < len(lines):
        first = i
        while i < len(lines) - 1 and not lines[i].strip():
            i += 1
        kind = _begins(lines, i)
        if kind == "fence":
            i = fence_end(lines, i)
        elif kind == "item":
            i = _item_end(lines, i)
        elif kind == "title":
            i += 1
        else:
            i += 1
            while i < len(lines) and lines[i].strip() and (
                    "|" in lines[i] if kind == "table" else _begins(lines, i) == kind):
                i += 1
        while i < len(lines) and not lines[i].strip():
            i += 1
        found.append(Block(kind, starts[first], min(starts[i], len(text))))
    return found


def _open_fence(piece: str) -> str:
    """The line that opened the code block ``piece`` ends in, or nothing."""
    lines, i = piece.split("\n"), 0
    while i < len(lines):
        end = fence_end(lines, i)
        if end == len(lines) and end > i:
            mark = _FENCE.match(lines[i])[1]
            last = lines[-1].strip()
            if i == len(lines) - 1 or len(last) < len(mark) or last.strip(mark[0]):
                return lines[i].strip()
        i = max(end, i + 1)
    # Discord opens a block in the middle of a line as well.
    return "```" if piece.count("```") % 2 else ""


def _inside(text: str, block: Block, budget: int) -> tuple[str, str]:
    """Cut a block that is longer than a piece."""
    room = budget - 10             # what closes a code block has to fit as well
    first_line = text.find("\n", block.start)
    # Not near its beginning: that makes an almost empty piece and one more of them.
    low = max(room // 2, first_line + 1 if block.kind in ("fence", "table") else 0)
    at = text.rfind("\n", low, room)
    if at <= 0:
        at = text.rfind(" ", low, room)
    if at <= 0:
        at = room
    piece, rest = text[:at], text[at:]
    rest = rest[1:] if rest.startswith("\n") else rest
    if block.kind == "quote":
        # The mark is in front of every line, so also in front of the code in it.
        opened = _open_fence("\n".join(
            _QUOTE.sub("", line, count=1).removeprefix(" ") for line in piece[block.start:].split("\n")))
        if not _QUOTE.match(rest):
            rest = f"> {rest.lstrip()}"
        return (f"{piece}\n> ```", f"> {_short(opened, budget)}\n{rest}") if opened else (piece, rest)
    if block.kind == "table":
        head = "\n".join(text[block.start:].split("\n", 2)[:2])
        return piece, f"{head}\n{rest}" if len(head) < budget // 3 and at > block.start + len(head) else rest
    if opened := _open_fence(piece):
        mark = re.match(r"`+|~+", opened)[0]
        return f"{piece}\n{mark}", f"{_short(opened, budget)}\n{rest}"
    return piece, rest


def _short(opened: str, budget: int) -> str:
    return opened if len(opened) < budget // 3 else re.match(r"`+|~+", opened)[0]


def cut(text: str, budget: int, whole: int | None = None) -> tuple[str, str]:
    """``text`` in two: at most ``budget`` characters, and what is left.

    ``whole`` is what a later piece can hold. A block of at most that size goes
    there in one piece, and a longer one begins here.
    """
    if len(text.rstrip()) <= budget:
        return text if len(text) <= budget else text.rstrip(), ""
    if budget < _SMALL:
        return text[:budget], text[budget:]
    whole = budget if whole is None else whole
    found = blocks(text)
    i = next(n for n, b in enumerate(found) if len(text[:b.end].rstrip()) > budget)
    block, border = found[i], found[i].start
    # A title goes along with what stands under it.
    while i > 1 and found[i - 1].kind == "title" and len(text[found[i - 1].start:block.end].rstrip()) <= whole:
        i -= 1
        border = found[i].start
    fits = len(text[border:block.end].strip()) <= whole
    if text[:border].strip() and (border >= budget // 2 or (fits and block.kind != "text")):
        return text[:border].rstrip(), text[border:].lstrip("\n")
    return _inside(text, block, budget)
