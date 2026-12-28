"""What a picture is, by its own bytes.

A name or a type comes from whoever sent the file, and both can say anything. So
whatever takes a picture in or gives one out asks here. Only the kinds the Read
tool of a session, Discord and a browser all show.
"""

from __future__ import annotations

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
