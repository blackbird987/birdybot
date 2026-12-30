"""A file the owner adds to a message in the own app, on the road an upload in
Discord takes (``attachments.take_in``, the secret door).

Discord hands over a name that whoever sent it chose, and so does a phone. Here
the first bytes have the last word: a file that is something else than its name
says gets the ending it should have, or is refused.
"""

from __future__ import annotations

import io
import re
import zipfile
from collections.abc import Sequence
from dataclasses import dataclass, field
from pathlib import Path

from bot.app_server.events import file_name
from bot.app_server.inbox import File, FileKind
from bot.discord import attachments as att
from bot.discord.secret_door import is_env_file
from bot.pictures import kind_of
from bot.platform.redact import redact_secrets

# What the app checks a file against before it sends one: the lists of Discord's.
KINDS = (
    FileKind("document", tuple(sorted(att.ATTACH_DOC_EXTS | att.ATTACH_WORD_EXTS)), att.ATTACH_DOC_MAX),
    FileKind("picture", tuple(sorted(att.ATTACH_IMAGE_EXTS)), att.ATTACH_IMAGE_MAX),
    FileKind("text file", tuple(sorted({".env", *att.ATTACH_TEXT_EXTS})), att.ATTACH_TEXT_MAX),
)

_NAME_CHARS = 120
# Nothing that ends a line, a code span or the bold of a line about the file.
_NOT_IN_A_NAME = re.compile(r"[\x00-\x1f\x7f-\x9f\u2028\u2029\u202a-\u202e\u2066-\u2069`*<>|\"]")
_ENDINGS = {"jpg": {".jpg", ".jpeg"}}
_SAYS_WHAT = {
    **dict.fromkeys(att.ATTACH_DOC_EXTS, "a PDF"),
    **dict.fromkeys(att.ATTACH_WORD_EXTS, "a Word document"),
    **dict.fromkeys(att.ATTACH_IMAGE_EXTS, "a picture"),
}


@dataclass
class AppFile:
    """What the road needs of an attachment. The door may still change the name."""

    id: int
    filename: str
    data: bytes = field(repr=False)
    body: str | None = field(default=None, repr=False)   # what it says, for a text or Word file

    @property
    def size(self) -> int:
        return len(self.data)

    async def read(self) -> bytes:
        return self.data

    @property
    def said(self) -> dict:
        """For the log and the app, like an attachment in Discord."""
        is_picture = Path(self.filename).suffix.lower() in att.ATTACH_IMAGE_EXTS
        return {"name": self.filename, "size": self.size, "kind": "picture" if is_picture else "file"}


def _named(raw: str) -> str:
    name = _NOT_IN_A_NAME.sub("", file_name(raw)).strip()
    if len(name) > _NAME_CHARS:
        end = Path(name).suffix[:20]
        name = name[: _NAME_CHARS - len(end)] + end
    return name or "file"


def _is_word(data: bytes) -> bool:
    if not data.startswith(b"PK"):
        return False
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as z:
            return "word/document.xml" in z.namelist()
    except (zipfile.BadZipFile, ValueError, OSError, NotImplementedError):
        return False


def _by_its_bytes(name: str, data: bytes) -> str:
    """``name`` with the ending that ``data`` asks for. Raises ``Unreadable``."""
    end = Path(name).suffix.lower()
    if kind := kind_of(data):
        fits = _ENDINGS.get(kind, {f".{kind}"})
        real = f".{kind}"
    elif data.startswith(b"%PDF-"):
        fits, real = att.ATTACH_DOC_EXTS, ".pdf"
    elif _is_word(data):
        fits, real = att.ATTACH_WORD_EXTS, ".docx"
    elif what := _SAYS_WHAT.get(end):
        raise att.Unreadable(f"{name} is not {what} inside, or it is damaged.")
    else:
        return name
    return name if end in fits else name + real


def taken(files: Sequence[File]) -> list[AppFile]:
    """The files of one message, checked. Raises ``Unreadable`` for the first one
    that can't be used: a message goes as a whole or not at all. Blocking."""
    found = []
    for place, file in enumerate(files):
        name = _by_its_bytes(_named(file.name), file.data)
        end = Path(name).suffix.lower()
        one = AppFile(place, name, file.data)
        if not file.data:
            raise att.Unreadable(f"{name} is empty.")
        if end in att.ATTACH_AUDIO_EXTS:
            raise att.Unreadable(f"{name} is sound. Say it with the microphone instead.")
        # A .env has no ending of its own in the lists. The door takes the keys out of it.
        most = att.ATTACH_TEXT_MAX if is_env_file(name) else next(
            (k.most for k in KINDS if end in k.endings), -1)
        if one.size > most:
            raise att.Unreadable(_plain(att.reject_note(name, end, one.size)))
        if end in att.ATTACH_TEXT_EXTS | att.ATTACH_WORD_EXTS:
            try:
                one.body = att.read_body(name, file.data)
            except att.Unreadable as problem:
                raise att.Unreadable(_plain(str(problem))) from None
        found.append(one)
    return found


def _plain(line: str) -> str:
    return line.replace("**", "")


def for_discord(file: AppFile, sanitized: dict[int, str], consumed: set[int], most: int) -> bytes | str:
    """What of a file goes into the copy in Discord: its bytes, or why it only
    gets a line there. A key that was taken out of the words is not in the copy."""
    if file.id in consumed:
        return "the bot took the keys out of it"
    data = file.data
    if file.body is not None:
        cleaned = redact_secrets(sanitized.get(file.id, file.body))
        if cleaned != file.body:
            if Path(file.filename).suffix.lower() in att.ATTACH_WORD_EXTS:
                return "there was a key in it"
            data = cleaned.encode("utf-8", "replace")
    if len(data) > most:
        return f"at {att.human_size(len(data))} it is too big for Discord"
    return data
