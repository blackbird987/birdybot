"""The bot's own copies of the pictures in a conversation.

The event log says that a picture was there and never where. The copy is what
the own app shows, so it does not need Discord for it. One folder,
``DATA_DIR/pictures/``, one file per picture, named after an id that only the
event knows. Design note: ``docs/design/event-log.md``.

Rules that must hold:

- A copy never delays or breaks a send. It is made on a thread of its own, it
  gets ``COPY_SECS`` and no longer, and whatever goes wrong with it means there
  is no copy.
- Only what is a picture by its first bytes is kept, never another file.
- A picture is read whole and under the same lock a small version is put in its
  place with, so nobody ever gets half a file or a name that is just gone.
- Nothing younger than a day is ever taken away.
- A text filter cannot look into a picture. Taking one out is done by hand,
  with ``scripts/event_log_purge.py``.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import os
import re
import secrets
import shutil
import stat
import subprocess
import threading
import time
from collections.abc import Sequence
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path

from bot.pictures import KINDS, Kind, kind_of, size_of

log = logging.getLogger(__name__)

# Above what Discord takes from the bot, so a picture is not left out for its size.
MAX_BYTES = 25_000_000
COPY_SECS = 2.0
DAY = 86_400.0
# A phone and a browser still show it well at this size.
WHOLE_DAYS = 90
SMALL_SIDE = 1024
# Making this one smaller gains nothing worth the loss.
SMALL_ENOUGH = 200_000
# A guard and not a plan: about 40 MB a day comes in, so 90 days are half of it.
MAX_TOTAL = 8_000_000_000
SWEEP_EVERY_SECS = 6 * 3600.0
SHRINK_SECS = 30.0
# A small file can say it is enormous, and making it small means unpacking it.
MAX_PIXELS = 60_000_000

_ID = re.compile(r"[0-9a-f]{32}|e\d{1,18}-\d{1,4}")
_SMALL = "-s.jpg"
_DEMUXERS: dict[Kind, str] = {
    "png": "png_pipe", "jpg": "jpeg_pipe", "gif": "gif", "webp": "webp_pipe", "bmp": "bmp_pipe",
}


@dataclass(frozen=True)
class Kept:
    """What the event log gets to know about a copy."""
    id: str
    width: int | None
    height: int | None

    def data(self, at: int) -> dict:
        """``at`` is the place of the picture in its event."""
        size = {"width": self.width, "height": self.height} if self.width else {}
        return {"at": at, "id": self.id, **size}


def fetched_id(event_id: int, at: int) -> str:
    """The id of a copy made after the event was written. The event cannot be
    changed any more, so the name is made of what is known about it."""
    return f"e{event_id}-{at}"


def remove_of_event(folder: Path, event_id: int, ids: Sequence[str]) -> int:
    """Take every copy of one event away, for the purge. Raises when one stays."""
    if not folder.is_dir():
        return 0
    files = [f for id_ in ids if _ID.fullmatch(id_) for f in folder.glob(f"{id_}[.-]*")]
    files += folder.glob(f"e{int(event_id)}-*")
    for file in files:
        file.unlink()
    return len(files)


class PictureStore:
    def __init__(self, folder: Path) -> None:
        self._folder = folder
        self._lock = threading.Lock()
        # One may be making old pictures smaller while the other makes a copy.
        self._pool = ThreadPoolExecutor(2, thread_name_prefix="pictures")
        self._stopping = threading.Event()
        self._shrinking: subprocess.Popen | None = None
        self._sweep_at = 0.0
        self._left_whole: set[str] = set()

    # --- keeping one ---

    async def copy(self, sources: Sequence[Path | bytes]) -> list[Kept | None]:
        """A copy of each that is a picture. Never raises, and never takes
        longer than ``COPY_SECS``: what is not there by then is not kept."""
        given_up = threading.Event()
        try:
            return await asyncio.wait_for(asyncio.wrap_future(
                self._pool.submit(self._copy, sources, given_up)), COPY_SECS)
        except Exception as exc:
            log.warning("Pictures: no copy was kept (%s)", type(exc).__name__)
            return [None] * len(sources)
        finally:
            # After an answer this says nothing any more.
            given_up.set()

    def _copy(self, sources: Sequence[Path | bytes], given_up: threading.Event) -> list[Kept | None]:
        kept: list[Kept | None] = []
        for source in sources:
            one = None
            if not given_up.is_set():
                try:
                    data = source if isinstance(source, bytes) else _read_picture(source)
                    one = self.keep(data) if data else None
                except OSError as exc:
                    log.warning("Pictures: one could not be kept (%s)", type(exc).__name__)
            kept.append(one)
        if given_up.is_set():
            # Nobody waited, so no event will ever name these.
            self.drop([k.id for k in kept if k])
        else:
            self._sweep_soon()
        return kept

    def keep(self, data: bytes, *, id_: str | None = None, ts: float | None = None) -> Kept | None:
        """Write a copy, or None when it is no picture. ``ts`` is when it was
        sent, for one that is only fetched now."""
        kind = kind_of(data)
        if kind is None or len(data) > MAX_BYTES:
            return None
        id_ = id_ or secrets.token_hex(16)
        self._write(self._folder / f"{id_}.{kind}", data, ts)
        return Kept(id_, *(size_of(data) or (None, None)))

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

    # --- reading and dropping ---

    def read(self, id_: str) -> tuple[bytes, Kind] | None:
        """The picture, or its small version, or None when there is none."""
        if not _ID.fullmatch(id_):
            return None
        with self._lock:
            for name in (*(f"{id_}.{kind}" for kind in KINDS), id_ + _SMALL):
                with contextlib.suppress(FileNotFoundError):
                    data = (self._folder / name).read_bytes()
                    if kind := kind_of(data):
                        return data, kind
        return None

    def drop(self, ids: Sequence[str]) -> None:
        """For copies that no event will name, like those of a send that failed."""
        for id_ in ids:
            if _ID.fullmatch(id_):
                for file in self._folder.glob(f"{id_}[.-]*"):
                    with contextlib.suppress(OSError):
                        file.unlink()

    async def drop_soon(self, ids: Sequence[str]) -> None:
        with contextlib.suppress(Exception):
            await asyncio.wrap_future(self._pool.submit(self.drop, ids))

    # --- keeping it small ---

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
            log.warning("Pictures: could not tidy up (%s)", type(exc).__name__)

    def sweep(self, now: float | None = None) -> None:
        """Make old pictures small. When there are too many all the same, the
        oldest go first: small at first and then altogether."""
        now = time.time() if now is None else now
        if not self._folder.is_dir():
            return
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
        files.sort()
        total = sum(size for _, size, _ in files)
        left: list[tuple[int, Path]] = []
        failed = 0
        for ts, size, file in files:
            if self._stopping.is_set() or now - ts < DAY:
                break
            if now - ts > WHOLE_DAYS * DAY or total > MAX_TOTAL:
                try:
                    file, smaller = self._make_small(file, size)
                except OSError:  # a full disk, and then the deleting below is what helps
                    failed += 1
                else:
                    total -= size - smaller
                    size = smaller
            left.append((size, file))
        if failed:
            log.warning("Pictures: %d could not be made small", failed)
        for size, file in left:
            if total <= MAX_TOTAL or self._stopping.is_set():
                break
            with self._lock:
                file.unlink(missing_ok=True)
            total -= size

    def _make_small(self, file: Path, size: int) -> tuple[Path, int]:
        """The file that is there afterwards, and its size."""
        if size <= SMALL_ENOUGH or file.name.endswith(_SMALL) or file.name in self._left_whole:
            return file, size
        data = file.read_bytes()
        kind, (width, height) = kind_of(data), size_of(data) or (0, 0)
        small = self._shrink(data, kind) if kind and 0 < width * height <= MAX_PIXELS else None
        if small is None or len(small) >= size:
            if not self._stopping.is_set():
                self._left_whole.add(file.name)  # tried once per run of the bot
            return file, size
        new = file.with_name(file.stem + _SMALL)
        self._write(new, small, file.stat().st_mtime)
        with self._lock:
            file.unlink(missing_ok=True)
        return new, len(small)

    def _shrink(self, data: bytes, kind: Kind) -> bytes | None:
        """A small JPEG of it with whatever program is there, or None.

        Each is told which kind it gets, so a file cannot pick its own reader,
        and neither gets a name or an address to open.
        """
        side = SMALL_SIDE
        # On white, because a JPEG has no see-through and black would eat the text.
        on_white = (f"scale=w='min({side},iw)':h='min({side},ih)':force_original_aspect_ratio=decrease,"
                    "format=rgba,split[a][b];[a]lutrgb=r=255:g=255:b=255:a=255[w];[w][b]overlay=format=rgb")
        for command in (
            ["ffmpeg", "-nostdin", "-v", "error", "-protocol_whitelist", "pipe", "-f", _DEMUXERS[kind],
             "-i", "pipe:0", "-frames:v", "1", "-filter_complex", on_white, "-q:v", "4",
             "-f", "mjpeg", "pipe:1"],
            ["magick", "-limit", "memory", "512MiB", "-limit", "disk", "0", f"{kind}:-[0]",
             "-auto-orient", "-resize", f"{side}x{side}>", "-background", "white", "-alpha", "remove",
             "-strip", "-quality", "82", "jpg:-"],
        ):
            if self._stopping.is_set():
                return None
            if shutil.which(command[0]) and (small := self._run(command, data)):
                return small
        return None

    def _run(self, command: list[str], data: bytes) -> bytes | None:
        quiet = ["nice", "-n", "19"] if shutil.which("nice") else []
        with subprocess.Popen(quiet + command, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                              stderr=subprocess.DEVNULL) as process:
            self._shrinking = process
            try:
                out, _ = process.communicate(data, timeout=SHRINK_SECS)
            except (subprocess.TimeoutExpired, OSError):
                process.kill()
                return None
            finally:
                self._shrinking = None
        return out if process.returncode == 0 and kind_of(out) == "jpg" else None

    def stop(self) -> None:
        """Let go of the threads. A picture that is being made smaller stays whole."""
        self._stopping.set()
        if process := self._shrinking:
            with contextlib.suppress(OSError):
                process.kill()
        self._pool.shutdown(wait=False, cancel_futures=True)


def _read_picture(path: Path) -> bytes | None:
    """The bytes when it is a picture. Only an ordinary file, and never a wait:
    the name may come from a session."""
    with open(os.open(path, os.O_RDONLY | os.O_NONBLOCK | os.O_CLOEXEC), "rb") as file:
        found = os.fstat(file.fileno())
        if not stat.S_ISREG(found.st_mode) or found.st_size > MAX_BYTES:
            return None
        head = file.read(64)
        return head + file.read(MAX_BYTES) if kind_of(head) else None


# --- the one the bot writes to -----------------------------------------------

_store: PictureStore | None = None


def start(folder: Path) -> None:
    """Keep copies from now on. Only ``bot/app.py`` calls this, with the event
    log: without it there is no event that could name one."""
    global _store
    stop()
    _store = PictureStore(folder)


def stop() -> None:
    global _store
    if _store is not None:
        _store.stop()
        _store = None


def current() -> PictureStore | None:
    return _store


async def copies(sources: Sequence[tuple[int, Path | bytes]]) -> list[dict]:
    """``data.pictures`` for an event: a copy of every source that is a picture.
    ``sources`` has the place of each in the event."""
    if _store is None or not sources:
        return []
    kept = await _store.copy([source for _, source in sources])
    return [one.data(at) for (at, _), one in zip(sources, kept, strict=True) if one]


async def forget(pictures: Sequence[dict]) -> None:
    """The event these were for is not going to be written."""
    if _store is not None and pictures:
        await _store.drop_soon([p["id"] for p in pictures])
