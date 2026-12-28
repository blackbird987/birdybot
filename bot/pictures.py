"""What a picture is, by its own bytes.

A name or a type comes from whoever sent the file, and both can say anything. So
whatever takes a picture in, keeps one or gives one out asks here. Only the kinds the Read
tool of a session, Discord and a browser all show.
"""

from __future__ import annotations

import struct
from typing import Literal, get_args

Kind = Literal["png", "jpg", "gif", "webp", "bmp"]
KINDS: tuple[Kind, ...] = get_args(Kind)
TYPES: dict[Kind, str] = {
    "png": "image/png", "jpg": "image/jpeg", "gif": "image/gif", "webp": "image/webp", "bmp": "image/bmp",
}


def kind_of(data: bytes) -> Kind | None:
    """The kind ``data`` starts as, or None when it is no picture we know."""
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return "png"
    if data.startswith(b"\xff\xd8\xff"):
        return "jpg"
    if data.startswith((b"GIF87a", b"GIF89a")):
        return "gif"
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "webp"
    # Two letters are not much to go by, so the size of its header counts too.
    if data[:2] == b"BM" and data[14:18] in (b"\x0c\0\0\0", b"\x28\0\0\0", b"\x6c\0\0\0", b"\x7c\0\0\0"):
        return "bmp"
    return None


def size_of(data: bytes) -> tuple[int, int] | None:
    """Width and height as they are shown, or None when the bytes do not say.

    Only the head of the file is read and nothing is decoded, so this is safe on
    a picture nobody has looked at yet.
    """
    if (kind := kind_of(data)) is None:
        return None
    try:
        width, height = _SIZES[kind](data)
    except (struct.error, IndexError):
        return None
    return (width, height) if 0 < width <= MAX_SIDE and 0 < height <= MAX_SIDE else None


# Nothing real is wider, and a made-up number must not stretch a page.
MAX_SIDE = 100_000


def _png(data: bytes) -> tuple[int, int]:
    return struct.unpack_from(">II", data, 16)


def _gif(data: bytes) -> tuple[int, int]:
    return struct.unpack_from("<HH", data, 6)


def _bmp(data: bytes) -> tuple[int, int]:
    if data[14] == 12:
        return struct.unpack_from("<HH", data, 18)
    width, height = struct.unpack_from("<ii", data, 18)
    return width, abs(height)  # below zero: the rows go from top to bottom


def _webp(data: bytes) -> tuple[int, int]:
    form = data[12:16]
    if form == b"VP8X":
        return (int.from_bytes(data[24:27], "little") + 1, int.from_bytes(data[27:30], "little") + 1)
    if form == b"VP8L":
        bits = struct.unpack_from("<I", data, 21)[0]
        return (bits & 0x3FFF) + 1, (bits >> 14 & 0x3FFF) + 1
    width, height = struct.unpack_from("<HH", data, 26)
    return width & 0x3FFF, height & 0x3FFF


def _jpg(data: bytes) -> tuple[int, int]:
    """From the first frame, turned the way the camera says it was held."""
    at, turned = 2, False
    for _ in range(1000):  # parts before the picture: a real one has a few dozen at most
        while data[at] == 0xFF:
            at += 1
        marker, length = data[at], struct.unpack_from(">H", data, at + 1)[0]
        if marker == 0xE1 and data[at + 3 : at + 9] == b"Exif\0\0":
            turned = turned or _on_its_side(data[at + 9 : at + 1 + length])
        elif 0xC0 <= marker <= 0xCF and marker not in (0xC4, 0xC8, 0xCC):
            height, width = struct.unpack_from(">HH", data, at + 4)
            return (height, width) if turned else (width, height)
        elif marker == 0xDA:  # the picture itself, and no frame before it
            break
        at += 1 + length
    return 0, 0


def _on_its_side(exif: bytes) -> bool:
    order = {b"II": "<", b"MM": ">"}.get(exif[:2])
    if order is None:
        return False
    try:
        start = struct.unpack_from(order + "I", exif, 4)[0]
        for n in range(struct.unpack_from(order + "H", exif, start)[0]):
            tag, _, _, value = struct.unpack_from(order + "HHIH", exif, start + 2 + 12 * n)
            if tag == 0x0112:
                return 5 <= value <= 8
    except struct.error:
        pass
    return False


_SIZES = {"png": _png, "jpg": _jpg, "gif": _gif, "webp": _webp, "bmp": _bmp}
