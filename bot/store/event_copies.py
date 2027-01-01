"""What the bot's own copies of pictures and of files have in common.

``picture_store`` and ``file_store`` each keep one kind of thing next to the
event log: a folder with one file per copy, named after an id that only the event
knows. Writing one, naming one and taking one away is here, once. What may be
kept, how it is read and what happens to an old one is up to each of them.

Rules that must hold for both:

- A copy never delays or breaks a send. It is made on a thread of its own, it
  gets ``COPY_SECS`` and no longer (who waits for something bigger says how long),
  and whatever goes wrong with it means there is no copy.
- Nobody but the bot's own user can read one, and nobody ever sees half of one.
- Nothing younger than a day is ever taken away.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import os
import re
import secrets
import stat
import threading
import time
from abc import ABC, abstractmethod
from collections.abc import Sequence
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any, Generic, Protocol, TypeVar

log = logging.getLogger(__name__)

COPY_SECS = 2.0
DAY = 86_400.0
SWEEP_EVERY_SECS = 6 * 3600.0

_ID = re.compile(r"[0-9a-f]{32}|e\d{1,18}-\d{1,4}")


class Kept(Protocol):
    """What the event log gets to know about a copy."""
    @property
    def id(self) -> str: ...
    def data(self, at: int) -> dict: ...


K = TypeVar("K", bound=Kept)


def is_id(id_: str) -> bool:
    return bool(_ID.fullmatch(id_))


def new_id() -> str:
    return secrets.token_hex(16)


def fetched_id(event_id: int, at: int) -> str:
    """The id of a copy made after the event was written. The event cannot be
    changed any more, so the name is made of what is known about it."""
    return f"e{event_id}-{at}"


def remove_of_event(folder: Path, event_id: int, ids: Sequence[str]) -> int:
    """Take every copy of one event away, for the purge. Raises when one stays."""
    if not folder.is_dir():
        return 0
    files = {f for id_ in ids if is_id(id_) for f in folder.glob(f"{id_}[.-]*")}
    files.update(folder.glob(f"e{int(event_id)}-*"))
    for file in files:
        file.unlink()
    return len(files)


class Copies(ABC, Generic[K]):
    """One folder of copies. ``_NAME`` is what the log calls them."""

    _NAME = ""

    def __init__(self, folder: Path) -> None:
        self._folder = folder
        self._lock = threading.Lock()
        # One may be tidying up while the other makes a copy.
        self._pool = ThreadPoolExecutor(2, thread_name_prefix=self._NAME.lower())
        self._stopping = threading.Event()
        self._sweep_at = 0.0

    # --- keeping one ---

    @abstractmethod
    def _make(self, source: Any) -> K | None:
        """Keep this one, or None when it is not for this store."""

    async def copy(self, sources: Sequence[Any], *, secs: float | None = None) -> list[K | None]:
        """A copy of each that belongs here. Never raises, and never takes longer
        than ``secs`` (``COPY_SECS``): what is not there by then is not kept."""
        given_up = threading.Event()
        try:
            return await asyncio.wait_for(asyncio.wrap_future(
                self._pool.submit(self._copy, sources, given_up)), COPY_SECS if secs is None else secs)
        except Exception as exc:
            log.warning("%s: no copy was kept (%s)", self._NAME, type(exc).__name__)
            return [None] * len(sources)
        finally:
            # After an answer this says nothing any more.
            given_up.set()

    def _copy(self, sources: Sequence[Any], given_up: threading.Event) -> list[K | None]:
        kept: list[K | None] = []
        for source in sources:
            one = None
            if not given_up.is_set():
                try:
                    one = self._make(source)
                except OSError as exc:
                    log.warning("%s: one could not be kept (%s)", self._NAME, type(exc).__name__)
            kept.append(one)
        if given_up.is_set():
            # Nobody waited, so no event will ever name these.
            self.drop([k.id for k in kept if k])
        else:
            self._sweep_soon()
        return kept

    def _write(self, file: Path, data: bytes, ts: float | None) -> None:
        self._folder.mkdir(mode=0o700, parents=True, exist_ok=True)
        new = file.with_name(f".{secrets.token_hex(8)}.new")
        try:
            with open(os.open(new, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "wb") as out:
                out.write(data)
            if ts is not None:
                os.utime(new, (ts, ts))
            os.replace(new, file)
        except BaseException:
            new.unlink(missing_ok=True)
            raise

    # --- dropping ---

    def drop(self, ids: Sequence[str]) -> None:
        """For copies that no event will name, like those of a send that failed."""
        for id_ in ids:
            if is_id(id_):
                for file in self._folder.glob(f"{id_}[.-]*"):
                    with contextlib.suppress(OSError):
                        file.unlink()

    async def drop_soon(self, ids: Sequence[str]) -> None:
        with contextlib.suppress(Exception):
            await asyncio.wrap_future(self._pool.submit(self.drop, ids))

    # --- keeping it small ---

    @abstractmethod
    def sweep(self, now: float | None = None) -> None:
        """See to what is old, and to what is too much."""

    def _sweep_soon(self) -> None:
        now = time.monotonic()
        if self._stopping.is_set() or (self._sweep_at and now < self._sweep_at):
            return
        self._sweep_at = now + SWEEP_EVERY_SECS
        with contextlib.suppress(RuntimeError):  # stopped in between
            self._pool.submit(self._sweep_safely)

    def _sweep_safely(self) -> None:
        try:
            self.sweep()
        except Exception as exc:
            log.warning("%s: could not tidy up (%s)", self._NAME, type(exc).__name__)

    def _oldest_first(self, now: float) -> list[tuple[float, int, Path]]:
        """When each copy was sent, its size and its file."""
        if not self._folder.is_dir():
            return []
        files: list[tuple[float, int, Path]] = []
        for file in self._folder.iterdir():
            try:
                found = file.stat()
            except FileNotFoundError:
                continue
            if file.name.startswith("."):  # half a copy from before a crash
                if now - found.st_mtime > DAY:
                    file.unlink(missing_ok=True)
            elif stat.S_ISREG(found.st_mode):
                files.append((found.st_mtime, found.st_size, file))
        return sorted(files)

    def stop(self) -> None:
        """Let go of the threads."""
        self._stopping.set()
        self._pool.shutdown(wait=False, cancel_futures=True)


def open_plain(path: Path) -> tuple[int, int] | None:
    """The open file and its size, only for an ordinary one, and never a wait:
    the name may come from a session."""
    fd = os.open(path, os.O_RDONLY | os.O_NONBLOCK | os.O_CLOEXEC)
    found = os.fstat(fd)
    if stat.S_ISREG(found.st_mode):
        return fd, found.st_size
    os.close(fd)
    return None
