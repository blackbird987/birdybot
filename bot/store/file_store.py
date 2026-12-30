"""The bot's own copies of the files it sent: a log, a diff, a transcript.

What ``picture_store`` is for pictures, for everything else. The own app opens a
file from here, so it needs no Discord for it. One folder, ``DATA_DIR/files/``.
Design note: ``docs/design/event-log.md``.

Rules that must hold:

- What ``event_copies`` says of every copy: it never delays or breaks a send.
- A text is kept the way it went out, with the keys taken out of it, and never as
  it is on the disk. It is filtered again when it is read, for a key that was
  stored later.
- The name on the disk says what the bot saw in the file and nothing else. What
  the file is called stays in the event.
- Only what the bot sent. What the owner sent along is not copied here.
"""

from __future__ import annotations

import contextlib
import logging
import os
import time
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from bot.pictures import kind_of
from bot.platform.outgoing import text_to_send, without_keys
from bot.store.event_copies import DAY, Copies, is_id, new_id, open_plain
from bot.textfile import SNIFF_BYTES, looks_text

log = logging.getLogger(__name__)

# Text to read, or bytes that are only good for keeping.
Kind = Literal["txt", "bin"]
KINDS: tuple[Kind, ...] = ("txt", "bin")

# Above what Discord takes from the bot, and above the end of a text that was cut.
MAX_BYTES = 27_000_000
KEEP_DAYS = 90
# A guard and not a plan: what comes in is some megabytes a day.
MAX_TOTAL = 2_000_000_000


@dataclass(frozen=True)
class Kept:
    """What the event log gets to know about a copy."""
    id: str
    kind: Kind

    def data(self, at: int) -> dict:
        """``at`` is the place of the file in its event."""
        return {"at": at, "id": self.id, "kind": self.kind}


class FileStore(Copies[Kept]):
    _NAME = "Files"

    def _make(self, source: Path | bytes) -> Kept | None:
        data, kind = (source, None) if isinstance(source, bytes) else _read(source)
        # A picture is for the other store.
        return self.keep(data, kind=kind) if data is not None and kind_of(data[:64]) is None else None

    def keep(self, data: bytes, *, kind: Kind | None = None, id_: str | None = None,
             ts: float | None = None) -> Kept | None:
        """Write a copy, or None when it is too big. ``kind`` for who knows it
        already. ``ts`` is when it was sent, for one that is only fetched now."""
        if len(data) > MAX_BYTES:
            return None
        kept = Kept(id_ or new_id(), kind or kind_of_file(data))
        self._write(self._folder / f"{kept.id}.{kept.kind}", data, ts)
        return kept

    def read(self, id_: str) -> tuple[bytes, Kind] | None:
        """The file as it may be shown now, or None when there is none."""
        if not is_id(id_):
            return None
        for kind in KINDS:
            with contextlib.suppress(FileNotFoundError):
                return to_show((self._folder / f"{id_}.{kind}").read_bytes(), kind), kind
        return None

    def sweep(self, now: float | None = None) -> None:
        """Take away what is old. When there is too much all the same, the oldest
        go first. After that Discord still has them, and is asked."""
        now = time.time() if now is None else now
        files = self._oldest_first(now)
        total = sum(size for _, size, _ in files)
        for ts, size, file in files:
            if self._stopping.is_set() or now - ts < DAY:
                break
            if now - ts > KEEP_DAYS * DAY or total > MAX_TOTAL:
                file.unlink(missing_ok=True)
                total -= size


def kind_of_file(data: bytes) -> Kind:
    """By its bytes. Its name can say anything."""
    return "txt" if looks_text(data[:SNIFF_BYTES]) else "bin"


def to_show(data: bytes, kind: Kind) -> bytes:
    return without_keys(data) if kind == "txt" else data


def _read(path: Path) -> tuple[bytes | None, Kind | None]:
    """What of this file goes to Discord."""
    if (opened := open_plain(path)) is None:
        return None, None
    fd, size = opened
    try:
        text = text_to_send(path, fd)
        if text is not None:
            return text, "txt"
        if size > MAX_BYTES:
            return None, None
        os.lseek(fd, 0, os.SEEK_SET)
        with open(os.dup(fd), "rb") as file:
            return file.read(MAX_BYTES + 1), "bin"
    finally:
        os.close(fd)


# --- the one the bot writes to -----------------------------------------------

_store: FileStore | None = None


def start(folder: Path) -> None:
    """Keep copies from now on. Only ``bot/app.py`` calls this, with the event
    log: without it there is no event that could name one."""
    global _store
    stop()
    _store = FileStore(folder)


def stop() -> None:
    global _store
    if _store is not None:
        _store.stop()
        _store = None


def current() -> FileStore | None:
    return _store


async def copies(sources: Sequence[tuple[int, Path | bytes]]) -> list[dict]:
    """``data.copies`` for an event: a copy of every source that is no picture.
    ``sources`` has the place of each in the event."""
    if _store is None or not sources:
        return []
    kept = await _store.copy([source for _, source in sources])
    return [one.data(at) for (at, _), one in zip(sources, kept, strict=True) if one]
