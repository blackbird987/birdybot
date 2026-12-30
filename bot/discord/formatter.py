"""Discord-specific formatting: embeds, escape, chunking."""

from __future__ import annotations

import re

from bot.platform.blocks import cut, fence_end


def escape_discord(text: str) -> str:
    """Escape Discord markdown special characters."""
    for char in ('\\', '*', '_', '~', '`', '|', '>', '#'):
        text = text.replace(char, '\\' + char)
    return text


# --- Markdown table -> Discord-safe rendering ---
#
# Discord ignores GFM pipe tables — they render as raw "| col | col |" lines
# with a literal "|---|---|" separator. We rewrite tables into either a padded
# monospace code block (preferred, fits mobile) or a bullet list (fallback for
# wide tables that would wrap awkwardly inside ```).

# Width above which the code-block form wraps badly on Discord mobile. Tuned
# from observed wrapping in the default mobile font.
_MOBILE_CODEBLOCK_WIDTH = 58

_TABLE_RE = re.compile(
    r'(?:^[ \t]*\|.*\|[ \t]*\n)'         # header row
    r'[ \t]*\|[ \t:|\-]+\|[ \t]*\n'       # separator row (---|---|...)
    r'(?:[ \t]*\|.*\|[ \t]*\n?)+',        # one or more body rows
    re.MULTILINE,
)

_FENCE_RE = re.compile(r'```')


def _split_row(line: str) -> list[str]:
    s = line.strip()
    if s.startswith('|'):
        s = s[1:]
    if s.endswith('|'):
        s = s[:-1]
    # A pipe that belongs to a cell has a backslash in front.
    return [c.strip().replace('\\|', '|') for c in re.split(r'(?<!\\)\|', s)]


def _render_table(block: str) -> str:
    lines = [l for l in block.strip().splitlines() if l.strip()]
    if len(lines) < 2:
        return block
    header = _split_row(lines[0])
    rows = [_split_row(l) for l in lines[2:]]  # skip separator
    if not rows:
        return block

    cols = len(header)
    all_rows = [header] + rows
    widths = [
        max(len(r[i]) if i < len(r) else 0 for r in all_rows)
        for i in range(cols)
    ]
    total_width = sum(widths) + 2 * (cols - 1)

    def fmt(r: list[str]) -> str:
        return "  ".join(
            (r[i] if i < len(r) else "").ljust(widths[i])
            for i in range(cols)
        ).rstrip()

    if total_width <= _MOBILE_CODEBLOCK_WIDTH:
        sep = "  ".join("─" * w for w in widths)
        body = "\n".join([fmt(header), sep] + [fmt(r) for r in rows])
        return f"```\n{body}\n```"

    # Bullet-list fallback for wide tables.
    out = []
    for r in rows:
        if not r:
            continue
        if len(r) < 2:
            out.append(f"- {r[0]}")
            continue
        key = r[0].replace("**", "")
        rest = "; ".join(c for c in r[1:] if c)
        out.append(f"- **{key}**: {rest}" if rest else f"- **{key}**")
    return "\n".join(out)


def _mask_code_blocks(text: str) -> tuple[str, list[str]]:
    """Replace ```...``` regions with placeholders so table regex can't
    match pipe-table syntax that appears inside a code example."""
    chunks: list[str] = []
    out: list[str] = []
    i = 0
    in_fence = False
    fence_start = 0
    for m in _FENCE_RE.finditer(text):
        if not in_fence:
            out.append(text[i:m.start()])
            fence_start = m.start()
            in_fence = True
        else:
            chunks.append(text[fence_start:m.end()])
            out.append(f"\x00FENCE{len(chunks) - 1}\x00")
            i = m.end()
            in_fence = False
    if in_fence:
        # Unclosed fence — leave the rest unmasked; the safety pass will
        # balance it later.
        out.append(text[fence_start:])
    else:
        out.append(text[i:])
    return "".join(out), chunks


def _unmask_code_blocks(text: str, chunks: list[str]) -> str:
    for idx, chunk in enumerate(chunks):
        text = text.replace(f"\x00FENCE{idx}\x00", chunk)
    return text


# --- The rest of what Discord does not draw ---
#
# GitHub's marked blocks: three meanings, and the word says which. Five words,
# because sessions know all five. The app draws the same three
# (app/src/components/remark.ts).
_MARKS = {
    "note": "Result", "tip": "Result",
    "warning": "Watch out", "caution": "Watch out",
    "important": "For you to decide",
}
_MARK_RE = re.compile(r'\[!(\w+)\][ \t]*(.*)$')
_QUOTE_RE = re.compile(r'(?:^[ \t]*>(?!>>).*(?:\n|\Z))+', re.MULTILINE)
_QUOTED_RE = re.compile(r'[ \t]*> ?')
_DEEP_HEADING_RE = re.compile(r'^([ \t]*)#{4,6}[ \t]+(.*?)[ \t]*#*[ \t]*$', re.MULTILINE)


def _bold_heading(m: re.Match) -> str:
    title = m[2].replace("**", "").strip()
    return f"{m[1]}**{title}**" if title else ""


def _convert_plain(text: str) -> str:
    text = _TABLE_RE.sub(lambda m: _render_table(m[0]) + ("\n" if m[0].endswith("\n") else ""), text)
    return _DEEP_HEADING_RE.sub(_bold_heading, text)


def _convert_quote(block: str) -> str:
    lines = [_QUOTED_RE.sub("", line, count=1) for line in block.removesuffix("\n").split("\n")]
    mark = _MARK_RE.match(lines[0])
    if mark and (word := _MARKS.get(mark[1].lower())):
        lines[:1] = [f"**{word}**", *([mark[2]] if mark[2] else [])]
    inner = _convert_plain("\n".join(lines))
    indent = block[:len(block) - len(block.lstrip(" \t"))]
    quoted = "\n".join(f"{indent}> {line}".rstrip() for line in inner.split("\n"))
    return quoted + ("\n" if block.endswith("\n") else "")


def to_discord(text: str) -> str:
    """Everything Discord does not draw, as something it does: tables, marked
    blocks, headings below the third level. Lists inside lists it draws itself.

    The one place for it. The same text comes back when it is done twice, and
    nothing inside a code block changes.
    """
    if not text or not ("|" in text or ">" in text or "####" in text):
        return text
    # Whole code blocks first. An open one runs to the end of the text.
    parts: list[str] = []
    plain: list[str] = []

    def flush() -> None:
        if plain:
            masked, chunks = _mask_code_blocks("\n".join(plain))
            pieces, at = [], 0
            for m in _QUOTE_RE.finditer(masked):
                pieces += [_convert_plain(masked[at:m.start()]), _convert_quote(m[0])]
                at = m.end()
            pieces.append(_convert_plain(masked[at:]))
            parts.append(_unmask_code_blocks("".join(pieces), chunks))
            plain.clear()

    lines, i = text.split("\n"), 0
    while i < len(lines):
        end = fence_end(lines, i)
        if end > i:
            flush()
            parts.append("\n".join(lines[i:end]))
            i = end
        else:
            plain.append(lines[i])
            i += 1
    flush()
    return "\n".join(parts)


def _balance_code_fences(text: str, limit: int) -> str:
    """Bound text to *limit* and ensure ``` fences stay balanced.

    Output is guaranteed to be (a) at most *limit* characters and (b) have
    an even number of ``` markers, so Discord won't reject the embed
    (4096-char hard cap) or render trailing content as monospace.
    """
    out = text[:limit] if len(text) > limit else text
    if out.count("```") % 2 == 0:
        return out
    # Odd fence count: try to make room and append a closer.
    closer = "\n```"
    cut = max(0, limit - len(closer))
    candidate = text[:cut].rstrip() + closer
    if candidate.count("```") % 2 == 0:
        return candidate
    # Pathological — drop the trailing unclosed fence entirely.
    last = out.rfind("```")
    return out[:last].rstrip() if last >= 0 else out


def apply_discord_safety(text: str, limit: int = 4096) -> str:
    """Render Claude-authored text safely for a Discord embed/message.

    - Rewrites what Discord does not draw (``to_discord``)
    - Truncates to *limit* (4096 for embed, 2000 for content)
    - Keeps ``` fences balanced after truncation
    - Marks the cut, with the number of characters dropped

    This is the last-resort net under the chunkers upstream, and it used to
    slice silently: content past the cap simply vanished mid-sentence with no
    sign anything was missing. A cut that announces itself is recoverable —
    the user knows to reach for /log.
    """
    if not text:
        return text
    converted = to_discord(text)
    if len(converted) <= limit:
        return _balance_code_fences(converted, limit)
    marker = f"\n\n-# cut: {len(converted) - limit:,}+ more chars, use /log"
    body = _balance_code_fences(converted, max(0, limit - len(marker)))
    return body + marker


def chunk_message(text: str, limit: int = 4096) -> list[str]:
    """Split text into Discord-safe chunks (4096 for embed description)."""
    chunks = []
    while len(text) > limit:
        chunk, text = cut(text, limit)
        chunks.append(chunk)
    return [*chunks, text] if text or not chunks else chunks
