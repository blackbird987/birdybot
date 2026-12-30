"""Whether a file holds text, by its own bytes, and that text.

A name comes from whoever made the file and can say anything. A leaf without
imports from ``bot``, because files come in and go out through different layers.
"""

from __future__ import annotations

import codecs

SNIFF_BYTES = 64 * 1024
_WIDE = (codecs.BOM_UTF16_LE, codecs.BOM_UTF16_BE)   # what Windows calls "Unicode"


def looks_text(sample: bytes) -> bool:
    """``sample`` is the start of a file, at most ``SNIFF_BYTES`` of it."""
    if b"\x00" in sample:
        return False
    try:
        sample.decode("utf-8")
    except UnicodeDecodeError as e:
        # A multi-byte character cut by the sample's end is still text.
        return e.start >= len(sample) - 3 and len(sample) == SNIFF_BYTES
    return True


def text_of(raw: bytes, *, loose: bool = False) -> str | None:
    """What ``raw`` says, or None when it is no text.

    ``loose`` is for a file that is nearly always text: one in an old encoding
    comes out with some characters replaced instead of being turned away.
    """
    if raw.startswith(_WIDE):
        return raw.decode("utf-16", errors="replace")
    sample = raw[:SNIFF_BYTES]
    if not looks_text(sample) and (not loose or b"\x00" in sample):
        return None
    return raw.decode("utf-8-sig", errors="replace")
