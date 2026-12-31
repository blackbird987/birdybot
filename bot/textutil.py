"""Leaf string helpers, importable from any layer.

Deliberately depends on nothing inside `bot`. These helpers are needed from
`bot.store` (trimming history entries for the system prompt) and `bot.engine`
(trimming rows for Discord), and the packages that would otherwise host them
sit downstream of both: `bot.platform` imports `bot.claude`, which imports
`bot.store`, so putting a shared string helper in either would close a cycle.
Housing them in `bot.store.history` instead would technically import, but
"import the text clipper from the history store" is a lie about what the
function is. A leaf module with no `bot` imports is the only honest home.
"""

from __future__ import annotations

import re
from datetime import datetime, timezone


def clip(text: str, limit: int) -> str:
    """Shorten text to at most `limit` chars, cutting on a word boundary.

    A hard slice routinely severs a word ("**What I") and leaves whoever reads
    it — model or human — a fragment to guess at. Falls back to a hard cut only
    when there is no whitespace to break on inside the limit.
    """
    if not text or len(text) <= limit:
        return text or ""
    if limit <= 1:
        # max(0, ...) so a negative limit can't slice from the END and return
        # something longer than asked for.
        return text[: max(0, limit)]
    head = text[: limit - 1]
    cut = head.rfind(" ")
    # Only honour the word boundary if it isn't throwing away most of the text.
    if cut > limit * 0.6:
        head = head[:cut]
    return head.rstrip(" ,.;:-") + "…"


def hard_clip(text: str, limit: int, suffix: str = "\u2026") -> str:
    """Cut text to exactly ``limit`` chars or fewer, ending in ``suffix``.

    For hard platform ceilings (a Discord field, title or description), where
    one char over is a rejected request. ``clip`` may come in shorter on a
    word boundary; this never exceeds the limit and never wastes it.
    """
    if not text or len(text) <= limit:
        return text or ""
    if limit <= len(suffix):
        return text[: max(0, limit)]
    return text[: limit - len(suffix)] + suffix


def text_bar(fraction: float, width: int = 16) -> str:
    """A ``width``-cell block bar filled to ``fraction``, clamped to 0..1."""
    filled = round(max(0.0, min(fraction, 1.0)) * width)
    return "\u2588" * filled + "\u2591" * (width - filled)


def flatten(value: object) -> str:
    """Collapse any whitespace run (including newlines) to single spaces.

    Free-form markdown rendered into a single line of a list needs this, or an
    embedded newline silently splits one entry into two.

    Only ``None`` becomes empty. A falsy-but-real value (``0``, ``False``) is
    rendered, not swallowed — a shared helper that quietly drops a zero is a
    trap for the next caller even though today's callers only pass strings.
    """
    if value is None:
        return ""
    return " ".join(str(value).split())


def match_name(name: str, candidates) -> str | None:  # noqa: ANN001
    """The candidate spelled ``name``, exactly or else ignoring case.

    Repo names are registered lowercase by convention, while a session's
    project, a model's /spawn line or a typed slash option often arrives as
    CamelCase from the directory name. An exact match wins, so two names that
    differ only in case still resolve to the one asked for.
    """
    if not name:
        return None
    names = list(candidates)
    if name in names:
        return name
    folded = name.lower()
    return next((n for n in names if n.lower() == folded), None)


def parse_iso_utc(raw: object) -> datetime | None:
    """ISO-8601 timestamp -> timezone-aware datetime, or ``None``.

    ``None`` for anything that is not a non-empty string or does not parse,
    so a caller only ever has one failure to handle. A NAIVE stamp is taken
    to be UTC: every writer in the bot uses ``datetime.now(timezone.utc)``, but
    a hand-edited or migrated ``state.json`` can carry a naive one, and
    comparing that against an aware ``now`` raises ``TypeError`` deep inside
    whatever loop was reading it. A trailing ``Z`` parses natively on 3.11+.
    """
    if not isinstance(raw, str) or not raw:
        return None
    try:
        dt = datetime.fromisoformat(raw)
    except ValueError:
        return None
    return dt if dt.tzinfo is not None else dt.replace(tzinfo=timezone.utc)


# --- Durations -------------------------------------------------------------
#
# ONE duration grammar, shared by everything that lets a session name a span of
# time: `/wake delay=`, `/watch timeout=`, and the collapsed directive chip that
# renders both back to the user. It lived in `bot.engine.watches` while /watch
# was its only caller; it moved here when /wake grew unit suffixes, because the
# chip renderer lives in `bot.platform` — upstream of `bot.engine` — and a leaf
# module is the only place all three can reach without closing a cycle.
#
# Anchored on purpose: "3days" is a typo, not three days, and must fall back
# rather than silently parse as its "3d" prefix. The same goes for compounds
# (`_read_compound`).
_DURATION_RE = re.compile(r"^\s*(\d+(?:\.\d+)?)\s*([smhdw]?)\s*$", re.IGNORECASE)
_DURATION_MULT = {"": 1, "s": 1, "m": 60, "h": 3600, "d": 86400, "w": 604800}
# One part of a compound such as "2h30m". Read part by part rather than with
# one big pattern of optional groups, whose adjacent whitespace runs would
# backtrack badly on a long unreadable value.
_DURATION_PART_RE = re.compile(r"\s*(\d+)\s*([wdhms])", re.IGNORECASE)
_DURATION_ORDER = "wdhms"


def _read_compound(text: str) -> int | None:
    """``"2h30m"`` / ``"1d 6h"`` -> seconds, or ``None``.

    Whole numbers only, each unit at most once, largest unit first. Anything
    looser is more likely a typo than a time: "30m2h" and "2h2h" have no one
    obvious meaning, and "2h30" does not say thirty of what.
    """
    total, pos, last = 0, 0, -1
    text = text.rstrip()
    while pos < len(text):
        m = _DURATION_PART_RE.match(text, pos)
        if not m:
            return None
        unit = m.group(2).lower()
        rank = _DURATION_ORDER.index(unit)
        if rank <= last:
            return None
        total += int(m.group(1)) * _DURATION_MULT[unit]
        pos, last = m.end(), rank
    return total if last >= 0 else None


def read_duration(raw: object) -> int | None:
    """``"6h"`` / ``"2h30m"`` / ``"1d 6h"`` / ``"3600"`` -> seconds, else ``None``.

    ``None`` means absent or unreadable, so a caller that has to say "I could
    not read that" can tell it apart from a real value. A bare number is
    seconds, so the older numeric-only spellings still parse identically.
    """
    if raw is None:
        return None
    text = str(raw)
    try:
        m = _DURATION_RE.match(text)
        if m:
            return int(float(m.group(1)) * _DURATION_MULT[m.group(2).lower()])
        return _read_compound(text)
    except (ValueError, KeyError, OverflowError):
        return None


def parse_duration(raw: str | None, default: int) -> int:
    """`read_duration`, with ``default`` for anything absent or unreadable.

    A typo'd unit must not drop the request that carried it, so every caller
    falls back to its own default. The caller that arms something also has to
    SAY it did (`unreadable_duration_note`): a silent fallback turned a wait of
    hours into three minutes.
    """
    secs = read_duration(raw)
    return default if secs is None else secs


def shown_value(raw: object, limit: int = 40) -> str:
    """A value somebody typed, made safe to quote back inside one line of chat."""
    text = flatten(flatten(raw).replace("`", ""))
    return hard_clip(text, limit, "...").replace("@", "@\u200b")


def unreadable_duration_note(name: str, raw: object, used: str) -> str:
    """One sentence saying ``raw`` was not understood and what is used instead."""
    return f'I couldn\'t read the {name} "{shown_value(raw)}", so I\'m using {used}.'


# --- Tilde-fenced directive bodies -----------------------------------------
#
# Every bot directive carries its payload in a tilde block (``~~~spawn``,
# ``~~~wake``, ``~~~plan``, ...), and a body can legitimately contain another
# directive with its own block: a parent's /spawn brief that tells the child
# how to arm a /wake is the ordinary case. Two things went wrong with that
# while each parser used a flat ``~~~tag\n(.*?)\n~~~`` regex and scanned the
# whole text for directives:
#
# * the body stopped at the FIRST ``~~~`` line, which was the nested block's
#   closer, so the child received half its brief;
# * the nested directive was read as the PARENT's, so the parent armed the
#   wake it had only written down for the child.
#
# Both are the same missing fact, which block a line is inside, so one
# depth-aware scanner answers it for every parser. An opener is a line that is
# ``~~~`` plus a tag; a closer is a line that is exactly ``~~~``. A block left
# open runs to the end of the text, the way an unclosed Markdown fence does.
_TILDE_OPEN_RE = re.compile(r"[ \t]*~~~([A-Za-z][\w-]*)[ \t]*\r?")
_TILDE_CLOSE_RE = re.compile(r"[ \t]*~~~[ \t]*\r?")


def _tilde_lines(text: str, start: int):
    """Yield ``(line_start, line_end, kind, tag)`` for each line from ``start``.

    ``start`` is snapped back to the start of its line. ``kind`` is "open",
    "close" or "" for an ordinary line; ``line_end`` is the index of the
    newline (or ``len(text)``).
    """
    pos = text.rfind("\n", 0, start) + 1 if start > 0 else 0
    n = len(text)
    while pos <= n:
        nl = text.find("\n", pos)
        end = n if nl == -1 else nl
        line = text[pos:end]
        if "~~~" in line:
            mo = _TILDE_OPEN_RE.fullmatch(line)
            if mo:
                yield pos, end, "open", mo.group(1)
            elif _TILDE_CLOSE_RE.fullmatch(line):
                yield pos, end, "close", ""
            else:
                yield pos, end, "", ""
        else:
            yield pos, end, "", ""
        if nl == -1:
            return
        pos = nl + 1


def find_tilde_block(
    text: str, tag: str, start: int = 0, end: int | None = None,
) -> tuple[int, int, int] | None:
    """Locate the first top-level ``~~~<tag>`` block opening in ``[start, end)``.

    Returns ``(body_start, body_end, block_end)``: ``text[body_start:body_end]``
    is the body, and ``block_end`` is the index just past the closing ``~~~``.
    ``None`` when there is no such opener, or the block is never closed (a
    truncated block has no trustworthy end, so it has no body either).

    Nesting is honoured both ways: a ``~~~<tag>`` inside some other block
    between ``start`` and the target is not the target, and a block nested
    inside the target does not end it.
    """
    if not text or "~~~" not in text:
        return None
    limit = len(text) if end is None else end
    depth = 0
    body_start = -1
    for line_start, line_end, kind, found in _tilde_lines(text, start):
        if body_start < 0:
            if line_start >= limit:
                return None
            if kind == "open":
                if depth == 0 and found == tag and line_start >= start:
                    body_start = min(line_end + 1, len(text))
                    depth = 1
                else:
                    depth += 1
            elif kind == "close" and depth > 0:
                depth -= 1
            continue
        if kind == "open":
            depth += 1
        elif kind == "close":
            depth -= 1
            if depth == 0:
                # The body excludes the newline in front of the closer, as
                # the regexes this replaced did.
                body_end = max(body_start, line_start - 1)
                return body_start, body_end, line_end
    return None


def mask_tilde_bodies(text: str) -> str:
    """Blank the inside of every top-level tilde block, keeping every offset.

    Directive scanners run on the result, so a directive quoted inside
    another directive's body (a /wake written into a /spawn brief for the
    child) is invisible to them, while the opener and closer lines survive
    and positions still index the original text. Body characters become
    spaces and newlines are kept, so line-based guards see the same lines.
    An unclosed block is masked to the end of the text.
    """
    if not text or "~~~" not in text:
        return text or ""
    depth = 0
    body_start = 0
    spans: list[tuple[int, int]] = []
    for line_start, line_end, kind, _tag in _tilde_lines(text, 0):
        if kind == "open":
            if depth == 0:
                body_start = min(line_end + 1, len(text))
            depth += 1
        elif kind == "close" and depth > 0:
            depth -= 1
            if depth == 0:
                spans.append((body_start, line_start))
    if depth > 0:
        spans.append((body_start, len(text)))
    if not spans:
        return text
    chars = list(text)
    for a, b in spans:
        for i in range(a, b):
            if chars[i] != "\n":
                chars[i] = " "
    return "".join(chars)


# The arguments of a ``[BOT_CMD: /verb ...]`` directive, one character or one
# quoted value at a time, so a quoted value may contain ``]``
# (``title="[t-9201] Fix it"``). Every directive pattern is built on this; a
# bare ``[^\]]`` cut such a title off at its inner bracket. One line only.
# The group is atomic, and has to be: a quote matches both the quoted branch
# and the single-character one, so a plain group backtracks through every way
# of pairing the quotes on a line with no closing bracket, 2**n of them (37s
# for twenty quoted words). Atomic commits to a closed quote when there is
# one and treats an unbalanced quote as an ordinary character, as before.
DIRECTIVE_ARGS = r"""(?>"[^"\n]*"|'[^'\n]*'|[^\]\n])"""
# key=value, bare or quoted: the one grammar every directive's arguments use.
DIRECTIVE_KV_RE = re.compile(r'''(\w+)=(?:"([^"]*)"|'([^']*)'|(\S+))''')


def without_directives(text: str) -> str:
    """Old text without what the bot would act on, for a quote in a prompt: a
    quoted directive could ride the next answer back into the dispatcher."""
    text = "\n".join(ln for ln in text.splitlines() if not ln.lstrip().startswith("[BOT_CMD:")).strip()
    return re.sub(r"~~~(?:spawn|wake|watch)\s*\n.*?\n~~~", "", text, flags=re.DOTALL).strip()


def directive_kv(args: str) -> dict[str, str]:
    """Every key=value pair in a directive's arguments; anything else is ignored."""
    return {k: (d or s or b or "") for k, d, s, b in DIRECTIVE_KV_RE.findall(args or "")}


def directive_needs_owner(kv: dict[str, str]) -> bool:
    """Did the session write needs=you: only the owner can end this wait?

    Any other value counts as not written.
    """
    return (kv.get("needs") or "").strip().lower() == "you"


# What may follow an unquoted duration and still belong to it: "2h 30m",
# "2 hours". A word with "=" in it is the next key.
_BARE_WORD_RE = re.compile(r"\s+([^\s=]+)(?=\s|$)")
_DURATION_WORD_RE = re.compile(
    r"\d.*|s|m|h|d|w|secs?|seconds?|mins?|minutes?|hrs?|hours?|days?|weeks?",
    re.IGNORECASE,
)


def directive_duration(args: str, *keys: str) -> str | None:
    """The duration written for the first of ``keys`` that has one, as typed.

    `directive_kv` ends an unquoted value at the first space, which read
    ``delay=2h 30m`` as 2h and ``delay=2 hours`` as two seconds without a word.
    This also takes the words after it that belong to the same duration, so it
    is either read whole or reported as unreadable. A match inside another
    key's quoted value is never seen, because the walk consumes that value.
    """
    args = args or ""
    found: dict[str, str] = {}
    for m in DIRECTIVE_KV_RE.finditer(args):
        key, double, single, bare = m.groups()
        if key not in keys:
            continue
        value = double or single or bare or ""
        if bare:
            pos = m.end()
            while ((word := _BARE_WORD_RE.match(args, pos))
                   and _DURATION_WORD_RE.fullmatch(word.group(1))):
                value += " " + word.group(1)
                pos = word.end()
        found[key] = value.strip()
    return next((found[k] for k in keys if found.get(k)), None)


def directive_re(verb: str, *, args_optional: bool = False) -> re.Pattern[str]:
    """``[BOT_CMD: /<verb> args]``, the arguments captured as group 1."""
    args = rf"\s+({DIRECTIVE_ARGS}+?)"
    if args_optional:
        args = f"(?:{args})?"
    return re.compile(rf"\[BOT_CMD:\s*/{verb}{args}\s*\]")


# A line opening with a quote, code or heading marker shows something rather
# than asking for it.
_QUOTED_LINE_PREFIX = re.compile(r"^\s*(?:>|`|```|#{1,3}\s)")


def is_quoted_example(scan: str, pos: int) -> bool:
    """True if the directive starting at ``pos`` is an EXAMPLE, not a request.

    The one guard every directive dispatcher shares, so discussing a feature
    never triggers it. Three shapes count: the line opens with a quote, code
    or heading marker; the directive sits inside an open ``` fence (an odd
    number of fences precede it, and the fence marker is on another line, so
    the prefix check alone misses it); or a backtick sits right before it
    (inline code in prose). Pass the tilde-MASKED text, so ``` fences inside
    another directive's body neither count nor hide anything.
    """
    line_start = scan.rfind("\n", 0, pos) + 1
    if _QUOTED_LINE_PREFIX.match(scan[line_start:pos]):
        return True
    if scan.count("```", 0, pos) % 2 == 1:
        return True
    return pos > 0 and scan[pos - 1] == "`"


def code_block(text: str) -> str:
    """*text* in a code block that nothing inside it can close."""
    return "```\n" + re.sub(r"`{3,}", "``", text) + "\n```"


def quoted(text: str) -> str:
    """*text* as a markdown quote."""
    return "\n".join(f"> {line}" for line in text.splitlines())


def sanitize_channel_name(text: str, separator: str = "-") -> str:
    """Convert text to a valid Discord channel name. Here because two projects
    whose names come out the same would share one forum (bot/engine/projects.py)."""
    name = text.lower()
    name = re.sub(r"[^a-z0-9\s\-_]", "", name)
    name = re.sub(r"[\s]+", separator, name)
    name = re.sub(r"[-_]{2,}", separator, name)
    name = name.strip("-_")
    return name[:70] or "session"
