"""Regression test for the bot's own copies of pictures (docs/design/event-log.md).

What a picture is (``bot/pictures.py``), and how the copies are kept, read, made
small after 90 days and held under a total. What a send does with them is in
test_event_log.py, and who may see one is in test_app_server.py.

Every picture is made here and every folder is a scratch one.

Run: python scripts/test_picture_store.py
Exit 0 = all pass, exit 1 = failures.
"""

from __future__ import annotations

import _bootstrap  # noqa: F401

import asyncio
import contextlib
import os
import random
import shutil
import stat
import struct
import subprocess
import sys
import tempfile
import threading
import time
import traceback
from pathlib import Path
from unittest.mock import MagicMock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from _app_world import png  # noqa: E402

from bot.pictures import kind_of, size_of  # noqa: E402
from bot.store import event_copies, file_store, picture_store  # noqa: E402
from bot.store.event_copies import DAY, fetched_id  # noqa: E402
from bot.store.file_store import FileStore  # noqa: E402
from bot.store.picture_store import PictureStore  # noqa: E402

TMP = Path(tempfile.mkdtemp(prefix="picture_store_"))
NOW = 1_900_000_000.0
FAILS: list[str] = []


def check(cond: object, label: str, detail: object = "") -> None:
    print(f"  {'PASS' if cond else 'FAIL'}  {label}")
    if not cond:
        FAILS.append(label)
        if detail != "":
            print(f"        got: {str(detail)[:500]}")


@contextlib.contextmanager
def patched(target: object, **values: object):
    old = {name: getattr(target, name) for name in values}
    for name, value in values.items():
        setattr(target, name, value)
    try:
        yield
    finally:
        for name, value in old.items():
            setattr(target, name, value)


@contextlib.contextmanager
def kept_in():
    store = PictureStore(Path(tempfile.mkdtemp(dir=TMP)) / "pictures")
    try:
        yield store, store._folder
    finally:
        store.stop()


def names(folder: Path) -> set[str]:
    return {f.name for f in folder.iterdir()}


def noise(width: int, height: int) -> bytes:
    """A PNG that does not pack well, so it is as large as a photo."""
    import zlib

    def chunk(name: bytes, data: bytes) -> bytes:
        return struct.pack(">I", len(data)) + name + data + struct.pack(">I", zlib.crc32(name + data))

    dice = random.Random(7)
    rows = b"".join(b"\0" + dice.randbytes(3 * width) for _ in range(height))
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(rows, 1)) + chunk(b"IEND", b""))


def jpg(width: int, height: int, turned: int = 0) -> bytes:
    """The parts of a JPEG that say how large it is, and nothing to look at."""
    exif = b""
    if turned:
        tiff = b"MM\0*\0\0\0\x08" + b"\0\x01" + struct.pack(">HHIHH", 0x0112, 3, 1, turned, 0) + b"\0\0\0\0"
        exif = b"\xff\xe1" + struct.pack(">H", len(tiff) + 8) + b"Exif\0\0" + tiff
    frame = b"\xff\xc0" + struct.pack(">HBHHB", 11, 8, height, width, 1) + b"\1\x11\0"
    return b"\xff\xd8" + exif + frame + b"\xff\xd9"


def test_sizes() -> None:
    print("how large a picture is")
    lossless = (36 | 20 << 14).to_bytes(4, "little")
    for label, data, size in (
        ("png", png(37, 21), (37, 21)),
        ("gif", b"GIF89a" + struct.pack("<HH", 37, 21) + b"\0" * 9, (37, 21)),
        ("bmp", b"BM" + b"\0" * 12 + struct.pack("<Iii", 40, 37, 21) + b"\0" * 28, (37, 21)),
        ("bmp from the top down", b"BM" + b"\0" * 12 + struct.pack("<Iii", 40, 37, -21) + b"\0" * 28, (37, 21)),
        ("webp", b"RIFF\x40\0\0\0WEBPVP8 \x10\0\0\0\0\0\0\x9d\x01\x2a" + struct.pack("<HH", 37, 21) + b"\0" * 9, (37, 21)),
        ("webp without loss", b"RIFF\x40\0\0\0WEBPVP8L\x10\0\0\0\x2f" + lossless + b"\0" * 9, (37, 21)),
        ("webp with more in it", b"RIFF\x40\0\0\0WEBPVP8X\x0a\0\0\0\0\0\0\0" + (36).to_bytes(3, "little") + (20).to_bytes(3, "little"), (37, 21)),
        ("jpg", jpg(37, 21), (37, 21)),
        ("jpg of a phone on its side", jpg(37, 21, turned=6), (21, 37)),
        ("jpg of a phone upside down", jpg(37, 21, turned=3), (37, 21)),
        ("nothing wide", png(37, 21)[:16] + b"\0" * 20, None),
        ("no picture", b"only words, and quite a few of them", None),
    ):
        check(size_of(data) == size, label, size_of(data))
    dice, whole = random.Random(3), [png(9, 9), jpg(9, 9, 6), b"RIFF\x40\0\0\0WEBPVP8X" + b"\0" * 30, b"GIF89a" + b"\0" * 9]
    try:
        for _ in range(5000):
            data = bytearray(dice.choice(whole))
            for _ in range(dice.randrange(1, 6)):
                data[dice.randrange(len(data))] = dice.randrange(256)
            size_of(bytes(data[:dice.randrange(len(data) + 1)]))
        check(True, "a broken one is never more than no size")
    except Exception as exc:
        check(False, "a broken one is never more than no size", repr(exc))


def test_reading() -> None:
    print("keeping and reading")
    with kept_in() as (store, folder):
        kept = store.keep(png(4, 3))
        check(kept and store.read(kept.id) == (png(4, 3), "png") and kept.data(2) == {"at": 2, "id": kept.id, "width": 4, "height": 3},
              "a picture comes back as it was", kept)
        check(store.keep(b"<svg/>") is None and store.keep(b"") is None, "what is no picture is not kept")
        with patched(picture_store, MAX_BYTES=10):
            check(store.keep(png(4, 3)) is None, "nor one that is much too large")
        (folder.parent / "outside.png").write_bytes(png(1, 1))
        for id_ in ("../outside", "..", "", "*", kept.id + "/../x", kept.id[:-1] + "?", kept.id.upper(), "e1-2-s", "e1-*"):
            check(store.read(id_) is None, f"no way to another file: {id_[-12:]!r}")
        store.drop(["*", "../outside", ""])
        check(names(folder) == {f"{kept.id}.png"} and (folder.parent / "outside.png").exists(), "nor to remove one")
        (folder / f"{kept.id}.png").write_bytes(b"something else now")
        check(store.read(kept.id) is None, "a file that is no picture any more is not given out")
        store.drop([kept.id])
        check(names(folder) == set() and store.read(kept.id) is None, "dropped is gone")
        check(event_copies.remove_of_event(folder / "nothing", 1, ["x"]) == 0, "a folder that is not there has nothing to remove")


def old_ones(store: PictureStore, *ages: float, data: bytes) -> list[str]:
    return [store.keep(data, id_=fetched_id(n + 1, 0), ts=NOW - age * DAY).id for n, age in enumerate(ages)]


def test_small() -> None:
    print("after 90 days only a small version stays")
    large = noise(1400, 900)
    check(len(large) > 3_000_000, "(a large one)")
    real_which = shutil.which
    for program in ("ffmpeg", "magick"):
        if not real_which(program):
            print(f"  skipped: no {program} here")
            continue
        only = lambda name, program=program: real_which(name) if name in (program, "nice") else None  # noqa: E731
        with kept_in() as (store, folder), patched(shutil, which=only):
            old, young = old_ones(store, 91, 89, data=large)
            store.sweep(NOW)
            data, kind = store.read(old)
            check(kind == "jpg" and size_of(data) == (1024, 658) and len(data) < len(large) / 3 and names(folder) == {f"{old}-s.jpg", f"{young}.png"},
                  f"with {program}: small, and the large one is gone", (kind, size_of(data), len(data), names(folder)))
            check(abs((folder / f"{old}-s.jpg").stat().st_mtime - (NOW - 91 * DAY)) < 2, "and as old as it was")
            check(store.read(young) == (large, "png"), "a younger one is left as it is")
            before = (folder / f"{old}-s.jpg").read_bytes()
            store.sweep(NOW)
            check((folder / f"{old}-s.jpg").read_bytes() == before, "once is enough")
    if real_which("ffmpeg"):
        clear = subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-f", "lavfi", "-i", "color=c=black@0.0:s=1400x900,format=rgba",
                                "-frames:v", "1", "-f", "image2pipe", "-c:v", "png", "pipe:1"], capture_output=True, check=True, timeout=30).stdout
        for program in ("ffmpeg", "magick"):
            if real_which(program):
                only = lambda name, program=program: real_which(name) if name in (program, "nice") else None  # noqa: E731
                with kept_in() as (store, _), patched(picture_store, SMALL_ENOUGH=10), patched(shutil, which=only):
                    small = store._shrink(clear, "png")
                    corner = subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-f", "jpeg_pipe", "-i", "pipe:0", "-vf", "crop=1:1:0:0",
                                             "-f", "rawvideo", "-pix_fmt", "rgb24", "pipe:1"], input=small, capture_output=True, timeout=30).stdout
                    check(corner and min(corner) > 245, f"with {program}: what is see-through becomes white, not black", list(corner))

    print("nothing that can go wrong takes a picture away")
    with kept_in() as (store, folder), patched(shutil, which=lambda _name: None):
        old, = old_ones(store, 91, data=large)
        store.sweep(NOW)
        check(store.read(old) == (large, "png"), "no program for it: the picture stays as it is")
    with kept_in() as (store, folder):
        broken = large[:2_000_000]
        old, tiny = old_ones(store, 91, 92, data=broken)[0], store.keep(png(5, 5), ts=NOW - 95 * DAY).id
        with patched(store, _run=lambda *_a: None):
            store.sweep(NOW)
        check(store.read(old) == (broken, "png") and store._left_whole, "one that cannot be made small stays")
        with patched(store, _shrink=lambda *_a: 1 / 0):
            store.sweep(NOW)
        check(True, "and is not tried again and again")
        check(store.read(tiny) == (png(5, 5), "png"), "a small one is left alone")
    with kept_in() as (store, _):
        enormous = png(2, 2)[:16] + struct.pack(">II", 90_000, 90_000) + large[24:]
        old, = old_ones(store, 91, data=enormous)
        with patched(store, _shrink=lambda *_a: 1 / 0):
            store.sweep(NOW)
        check(store.read(old), "one that says it is enormous is not unpacked")
    with kept_in() as (store, folder):
        new, = old_ones(store, 0.5, data=large)
        (folder / ".left-over.new").write_bytes(b"half")
        (folder / ".busy.new").write_bytes(b"half")
        os.utime(folder / ".left-over.new", (NOW - 2 * DAY,) * 2)
        os.utime(folder / ".busy.new", (NOW - 60,) * 2)
        with patched(picture_store, MAX_TOTAL=1):
            store.sweep(NOW)
        check(names(folder) == {f"{new}.png", ".busy.new"}, "never one of today, and half a copy of a crash is cleared", names(folder))


def test_total() -> None:
    print("too many all the same")
    data = noise(500, 400)
    size = len(data)
    small = b"\xff\xd8\xff\xe0" + b"s" * 1000
    for label, limit, left in (
        ("room enough: nothing happens", 5 * size, {1: "png", 2: "png", 3: "png", 4: "png"}),
        ("the oldest becomes small first", 3 * size + 2000, {1: "small", 2: "png", 3: "png", 4: "png"}),
        ("then the next", size + 4000, {1: "small", 2: "small", 3: "small", 4: "png"}),
        ("and only then one goes", size + 2500, {2: "small", 3: "small", 4: "png"}),
    ):
        with kept_in() as (store, folder), patched(picture_store, MAX_TOTAL=limit), patched(store, _shrink=lambda *_a: small):
            old_ones(store, 40, 30, 20, 0.2, data=data)
            store.sweep(NOW)
            want = {f"e{n}-0" + ("-s.jpg" if kind == "small" else ".png") for n, kind in left.items()}
            check(names(folder) == want, label, names(folder))

    print("on a full disk")
    with kept_in() as (store, folder), patched(picture_store, MAX_TOTAL=2 * size), patched(store, _shrink=lambda *_a: small), \
            patched(store, _write=MagicMock(side_effect=OSError(28, "full"))):
        with patched(store, _write=PictureStore._write.__get__(store)):
            old_ones(store, 100, 30, 20, 0.2, data=data)
        store.sweep(NOW)
        check(names(folder) == {"e3-0.png", "e4-0.png"}, "none can be made small, and the oldest still go", names(folder))

    print("read while it is made small")
    with kept_in() as (store, _), patched(store, _shrink=lambda *_a: small):
        ids = old_ones(store, *range(100, 160), data=data)
        over, missing = threading.Event(), []

        def reads() -> None:
            while not over.is_set():
                missing.extend(id_ for id_ in ids if store.read(id_) is None)

        reader = threading.Thread(target=reads)
        reader.start()
        store.sweep(NOW)
        over.set()
        reader.join()
        check(not missing, "it is there at every moment", len(missing))


def test_files() -> None:
    print("the files the bot sends")
    folder = TMP / "sent-files"
    store = FileStore(folder)
    text = store.keep(b"a log\n", kind="txt", ts=NOW)
    other = store.keep(b"PK\x00\xff", kind="bin", ts=NOW - 2 * DAY)
    check(store.read(text.id) == (b"a log\n", "txt") and store.read(other.id) == (b"PK\x00\xff", "bin"), "come back as they were",
          (store.read(text.id), store.read(other.id)))
    for id_ in ("../outside", "", "*", text.id.upper(), text.id + ".txt"):
        check(store.read(id_) is None, f"no way to another file: {id_[-12:]!r}")
    with patched(file_store, MAX_BYTES=3):
        check(store.keep(b"four", kind="bin") is None, "one that is too large is not kept")
    old = store.keep(b"old", kind="txt", ts=NOW - (file_store.KEEP_DAYS + 1) * DAY)
    store.sweep(NOW)
    check(store.read(old.id) is None and store.read(text.id) and store.read(other.id), "gone after its days", names(folder))
    with patched(file_store, MAX_TOTAL=6):
        store.sweep(NOW)
    check(names(folder) == {f"{text.id}.txt"}, "with too much the oldest goes, and never one of today", names(folder))


KEY = "sk-proj-" + "a1B2c3D4e5F6g7H8" * 3


def test_pages() -> None:
    print("the pages a session made")
    folder = TMP / "made-pages"
    file_store.start(folder)
    try:
        store = file_store.current()

        def hand_over(html: bytes) -> file_store.Kept | None:
            return asyncio.run(file_store.keep_page(html))

        plain = hand_over(b"<p>Looms \xe2\x80\xa6</p>")
        check((plain.kind, plain.hid) == ("page", False) and store.read(plain.id) == (b"<p>Looms \xe2\x80\xa6</p>", "page")
              and set(plain.data(1)) == {"at", "id", "kind"}, "kept as a page because it was handed over as one", plain)
        check(stat.S_IMODE((folder / f"{plain.id}.page").stat().st_mode) == 0o600 and stat.S_IMODE(folder.stat().st_mode) == 0o700,
              "nobody else on the machine can read it")
        keyed = hand_over(f"<p>{KEY}</p>".encode())
        check(keyed.hid and KEY.encode() not in (folder / f"{keyed.id}.page").read_bytes(), "a key is taken out before it is on the disk, and that is known")
        late = store.keep(f"<p>{KEY}</p>".encode(), kind="page")
        check(KEY.encode() not in store.read(late.id)[0], "and once more when it is read")
        check(file_store._store._make(b"<!doctype html><p>x").kind == "txt", "an HTML file that was only sent stays a file")

        began = time.monotonic()
        with patched(file_store, without_keys=lambda raw: (time.sleep(0.4), raw)[1]), patched(event_copies, COPY_SECS=0.1):
            slow = hand_over(b"<p>slow")
            check(slow is not None and file_store.PAGE_COPY_SECS == 10.0, "a page gets longer than a file", time.monotonic() - began)
            with patched(file_store, PAGE_COPY_SECS=0.1):
                before = names(folder)
                check(hand_over(b"<p>too slow") is None, "and not for ever")
            time.sleep(1.0)
            check(names(folder) == before, "one that came too late is not left behind", names(folder) ^ before)

        asyncio.run(file_store.drop(slow))
        check(store.read(slow.id) is None, "one that was never sent goes at once")

        for file in folder.iterdir():
            file.unlink()
        year, week, today = (store.keep(b"x" * 10, kind="page", ts=NOW - age * DAY) for age in (365, 7, 0.5))
        text = store.keep(b"y" * 10, kind="txt", ts=NOW - 5 * DAY)
        store.sweep(NOW)
        check(len(names(folder)) == 4, "a page is never too old", names(folder))
        with patched(file_store, MAX_TOTAL=10):
            store.sweep(NOW)
        check(len(names(folder)) == 4, "and does not count for the other files", names(folder))
        with patched(file_store, MAX_PAGES=20):
            store.sweep(NOW)
        check(store.read(year.id) is None and store.read(week.id) and store.read(text.id), "with too many the oldest page goes", names(folder))
        with patched(file_store, MAX_PAGES=1):
            store.sweep(NOW)
        check(names(folder) == {f"{today.id}.page", f"{text.id}.txt"}, "and never one of today", names(folder))
    finally:
        file_store.stop()
    check(asyncio.run(file_store.keep_page(b"<p>x")) is None, "with no event log there is no page")


def main() -> int:
    try:
        for test in (test_sizes, test_reading, test_small, test_total, test_files, test_pages):
            try:
                test()
            except Exception:
                traceback.print_exc()
                check(False, f"{test.__name__} crashed")
        # A store that stops does not wait for its thread, so that one gets a moment here.
        for thread in threading.enumerate():
            if thread is not threading.main_thread():
                thread.join(2)
        check(threading.active_count() == 1 or all(t.name.startswith("pictures") or t is threading.main_thread() for t in threading.enumerate()),
              "nothing is left running", threading.enumerate())
    finally:
        shutil.rmtree(TMP, ignore_errors=True)
    print(f"\n{len(FAILS)} failure(s)" if FAILS else "\nAll checks passed")
    return 1 if FAILS else 0


if __name__ == "__main__":
    sys.exit(main())
