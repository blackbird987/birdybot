"""Text for the app, redacted: a row on one line without markup, or a command as it is."""

from __future__ import annotations

import re
import unicodedata

from bot.engine.repo_desc import clean_text
from bot.engine.waiting import one_line
from bot.platform.redact import redact_secrets

_FENCE = re.compile(r"^[ \t]*(```|~~~).*$", re.M)
_LINE_MARK = re.compile(r"^[ \t]*(#{1,6}\s+|[-*+]\s+|>\s?|-#\s+)", re.M)
# Mentions and times as Discord writes them. Only the rest of the line is text.
_DISCORD = re.compile(r"<(?:[@#][!&]?\d+|a?:\w+:\d+|t:-?\d+(?::\w)?)>")


def _plain(text: str) -> str:
    return clean_text(_DISCORD.sub("", _LINE_MARK.sub("", _FENCE.sub("", text))))


def plain_line(text: str, chars: int) -> str:
    """The start of ``text``. Redacted before anything is cut, always.

    An answer can be hundreds of kilobytes and a row shows a line of it, so the
    filter gets a start that is far longer than the row. Only when so little of
    that is left that the cut itself would show, it gets the whole text.
    """
    head = text[: chars * 20]
    line = _plain(redact_secrets(head))
    if len(head) < len(text) and len(line) < chars * 2:
        line = _plain(redact_secrets(text))
    return one_line(line, chars)


def exact_lines(text: str, chars: int) -> list[str]:
    """Every line as it is written, for what the owner says yes to. Only secrets and
    characters that do not show, or that turn the reading order around, are taken out."""
    def visible(line: str) -> str:
        line = "".join(c for c in line.replace("\t", " ") if unicodedata.category(c) not in ("Cc", "Cf"))
        return line if len(line) <= chars else line[: chars - 1] + "\u2026"

    lines = (visible(line).rstrip() for line in redact_secrets(text).splitlines())
    return [line for line in lines if line]
