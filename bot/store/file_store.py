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
- A page a session made is the one thing here that is nowhere else: Discord never
  had it. So it is never too old, only too much, and it is a page because it was
  handed over as one (``MadePage``), never because of its bytes or its name.
"""

from __future__ import annotations

import contextlib
import logging
import math
import os
import time
from collections.abc import Sequence
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Literal

from bot.pictures import kind_of
from bot.platform.outgoing import text_to_send, without_keys
from bot.store.event_copies import DAY, Copies, is_id, new_id, open_plain
from bot.textfile import SNIFF_BYTES, looks_text

log = logging.getLogger(__name__)

# Text to read, bytes that are only good for keeping, or a page to open.
Kind = Literal["txt", "bin", "page"]
KINDS: tuple[Kind, ...] = ("txt", "bin", "page")

# Above what Discord takes from the bot, and above the end of a text that was cut.
MAX_BYTES = 27_000_000
KEEP_DAYS = 90
# A guard and not a plan: what comes in is some megabytes a day.
MAX_TOTAL = 2_000_000_000
# Of the pages, which do not count for the one above.
MAX_PAGES = 1_000_000_000
# A page can be 5 MB, and the filter needs a second for that.
PAGE_COPY_SECS = 10.0


@dataclass(frozen=True)
class MadePage:
    """What a session handed over as a page. Who made this looked at it already."""
    html: bytes


@dataclass(frozen=True)
class Kept:
    """What the event log gets to know about a copy."""
    id: str
    kind: Kind
    # The filter took something out. For who sent it, and not for the log.
    hid: bool = False

    def data(self, at: int) -> dict:
        """``at`` is the place of the file in its event."""
        return {"at": at, "id": self.id, "kind": self.kind}


class FileStore(Copies[Kept]):
    _NAME = "Files"

    def _make(self, source: Path | bytes | MadePage) -> Kept | None:
        if isinstance(source, MadePage):
            html = without_keys(source.html)
            kept = self.keep(html, kind="page")
            return kept and replace(kept, hid=html != source.html)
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
        go first. After that Discord still has them, and is asked. Not for a page:
        those go only when there is too much of them."""
        now = time.time() if now is None else now
        files = self._oldest_first(now)
        self._tidy([f for f in files if f[2].suffix != ".page"], now, KEEP_DAYS * DAY, MAX_TOTAL)
        self._tidy([f for f in files if f[2].suffix == ".page"], now, math.inf, MAX_PAGES)

    def _tidy(self, files: list[tuple[float, int, Path]], now: float, oldest: float, most: int) -> None:
        total = sum(size for _, size, _ in files)
        for ts, size, file in files:
            if self._stopping.is_set() or now - ts < DAY:
                break
            if now - ts > oldest or total > most:
                file.unlink(missing_ok=True)
                total -= size


def kind_of_file(data: bytes) -> Kind:
    """By its bytes. Its name can say anything."""
    return "txt" if looks_text(data[:SNIFF_BYTES]) else "bin"


def to_show(data: bytes, kind: Kind) -> bytes:
    return data if kind == "bin" else without_keys(data)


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


async def keep_page(html: bytes) -> Kept | None:
    """The copy of a page, before anybody hears of it: without one there is no page."""
    return (await _store.copy([MadePage(html)], secs=PAGE_COPY_SECS))[0] if _store is not None else None


async def drop(kept: Kept) -> None:
    """For a page whose message was not sent, so that no event names it."""
    if _store is not None:
        await _store.drop_soon([kept.id])
