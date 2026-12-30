"""What of a file leaves the bot: its text with the keys hidden, or its bytes.

Once, for Discord's upload and for the bot's own copy of that file
(``bot/store/file_store.py``), so both hold the same.
"""

from __future__ import annotations

import os
from pathlib import Path

from bot.platform.redact import redact_secrets
from bot.textfile import SNIFF_BYTES, looks_text

# Sent as filtered text. Anything else is sniffed: a file whose start decodes as
# UTF-8 is text too, the rest (pictures, archives) goes as is.
_TEXT_SUFFIXES = frozenset({
    ".md", ".txt", ".log", ".diff", ".patch", ".json", ".html", ".csv",
    ".jsonl", ".yaml", ".yml", ".toml", ".env", ".py", ".sh", ".xml",
})
_BINARY_SUFFIXES = frozenset({
    ".png", ".jpg", ".jpeg", ".gif", ".webp", ".bmp", ".mp4", ".mov", ".webm",
    ".mp3", ".wav", ".ogg", ".zip", ".gz", ".tar", ".7z", ".pdf", ".ico",
})
# Past this a text file is cut, never sent unfiltered. Discord refuses larger
# uploads anyway.
TEXT_MAX = 25 * 1024 * 1024


def without_keys(raw: bytes) -> bytes:
    """Text, with what must stay hidden taken out."""
    return redact_secrets(raw.decode("utf-8", errors="surrogateescape")).encode("utf-8", errors="surrogateescape")


def text_to_send(path: Path, source: int | None = None) -> bytes | None:
    """The filtered text of a file, or None for one that goes as it is. Raises
    ``OSError`` when it cannot be read. The file on disk is never modified: it is
    the bot's own record of what the session wrote. ``source``: the same file,
    already open, for a caller that looked at it first. It stays open."""
    suffix = path.suffix.lower()
    if suffix in _BINARY_SUFFIXES:
        return None
    with open(path if source is None else os.dup(source), "rb") as file:
        raw = file.read(TEXT_MAX + 1)
    if suffix not in _TEXT_SUFFIXES and not looks_text(raw[:SNIFF_BYTES]):
        return None
    cleaned = without_keys(raw[:TEXT_MAX])
    if len(raw) > TEXT_MAX:
        cleaned += b"\n[cut here by the bot: the file is larger than 25 MB]\n"
    return cleaned
