"""Text for a row in the app: redacted, without markup, on one line."""

from __future__ import annotations

import re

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
