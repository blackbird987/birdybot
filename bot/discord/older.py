"""What was said in a thread before the event log was there, read from Discord.

Who wrote a message goes by the id of its author, and by the ids the inbox
stored for what the owner sent from the app (``mirror.sent_from_app``). How a
message looks only tells the bot's own messages apart from each other: an
answer, a note, or a status card that nobody needs to read back. A session can
write any text it likes, so looks never make something the owner's words.

Design note: ``docs/design/app-server.md``.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Iterable, Mapping, Sequence
from pathlib import PurePosixPath
from typing import Any

import discord

from bot.app_server.inbox import OldMessage, OldPicture
from bot.discord import mirror
from bot.pictures import KINDS
from bot.platform.modes import MODE_DISPLAY
from bot.platform.redact import redact_secrets
from bot.store import picture_store

# Longer than anything Discord takes in one message, embeds included.
MAX_CHARS = 12_000

_WRITTEN = frozenset({discord.MessageType.default, discord.MessageType.reply})
# What a run says about itself while it works, and what is left of that after.
_PROGRESS = frozenset(c().value for c in (discord.Color.blurple, discord.Color.gold, discord.Color.red))
# Only on the card of a result (lifecycle's ``meta``), never on a note.
_RUN_FACTS = frozenset({"Duration", "Turns", "Tokens", "Cost"})
# Only under an answer (formatting.action_button_specs).
_ANSWER_BUTTONS = ("branch:", "share:")
_PING = re.compile(r"\A(?:<@!?\d+>\s*)+|(?:\n<@!?\d+>)+\s*\Z")
# Where chunk_message cuts: the next line did not fit in the 2000 any more.
_FULL = 1900
_IMAGE_ENDINGS = frozenset({".jpeg", *(f".{kind}" for kind in KINDS)})


def files(message: Any) -> list[Any]:
    """What is next to a message. A picture is known by its place in here."""
    return [a for a in message.attachments if a.filename]


def cards(message: Any) -> list[Any]:
    """The embeds somebody made. The others are previews of a link."""
    return [e for e in message.embeds if e.type == "rich"]


def _pictures(message: Any, *, own: bool) -> tuple[OldPicture, ...]:
    """By their place: the files first, and then the pictures inside cards."""
    beside = files(message)
    found = [
        OldPicture(at, a.width, a.height) for at, a in enumerate(beside)
        if PurePosixPath(a.filename.lower()).suffix in _IMAGE_ENDINGS and a.size <= picture_store.MAX_BYTES
    ]
    if own:
        found += [OldPicture(at, e.image.width, e.image.height)
                  for at, e in enumerate(cards(message), len(beside)) if e.image and e.image.url]
    return tuple(found)


def _names(message: Any) -> str:
    """The files that can't be seen as a picture."""
    seen = {p.at for p in _pictures(message, own=False)}
    names = ", ".join(a.filename for at, a in enumerate(files(message)) if at not in seen)
    return f"[attached: {names}]" if names else ""


def _is_status(card: Any) -> bool:
    """The card of a run at work: tool lines, and how long it took."""
    return not (card.title or card.fields or (card.author and card.author.name)) and (
        card.color is not None and card.color.value in _PROGRESS)


def _facts_line(line: str) -> bool:
    """The grey line of run facts under an answer (format_inline_meta_line)."""
    return line.startswith("-# ") and any(bit in MODE_DISPLAY.values() for bit in line[3:].split(" · "))


def _custom_ids(message: Any) -> Iterable[str]:
    for row in message.components:
        for item in getattr(row, "children", ()):
            yield str(getattr(item, "custom_id", None) or "")


def _ends_answer(message: Any) -> bool:
    lines = _PING.sub("", message.content).rstrip().splitlines()
    return bool(lines) and _facts_line(lines[-1]) or any(
        id_.startswith(_ANSWER_BUTTONS) for id_ in _custom_ids(message))


def _runs_on(message: Any, following: Any) -> bool:
    """Whether the second one is where a long text went on."""
    first_line = following.content.partition("\n")[0]
    return len(message.content) + len(first_line) >= _FULL


def _answers(messages: Sequence[Any], mine: Callable[[Any], bool]) -> set[int]:
    """The ids of the plain messages that hold an answer, whole or in pieces.

    An answer comes right after the card of its run and ends with the line of
    run facts, or with the buttons of a result. Older ones have neither, so for
    those the place after the card has to do.
    """
    found: set[int] = set()
    for i, message in enumerate(messages):
        if not mine(message) or not message.content or cards(message):
            continue
        before = messages[i - 1] if i else None
        if _ends_answer(message):
            found.add(message.id)
            while before is not None and mine(before) and before.content and not cards(before) and (
                    before.id not in found and _runs_on(before, messages[i])):
                found.add(before.id)
                i -= 1
                before = messages[i - 1] if i else None
        elif before is not None and mine(before) and (
                any(map(_is_status, cards(before)))
                or (before.id in found and not _ends_answer(before) and _runs_on(before, message))):
            found.add(message.id)
    return found


def _card_text(card: Any) -> str:
    """Its title, its text and its paragraphs. The small facts side by side are
    figures of the run."""
    parts = [f"**{card.title}**" if card.title else "", card.description or ""]
    parts += [f"**{f.name}**\n{f.value}" for f in card.fields if not f.inline and f.name != "Stats"]
    return "\n\n".join(p for p in parts if p.strip())


def _clean(text: str) -> str:
    # Filtered before it is cut, so half a key never gets past the filter.
    return redact_secrets(text.strip())[:MAX_CHARS]


def read(messages: Sequence[Any], *, me: int, is_owner: Callable[[int], bool],
         from_app: Mapping[str, str]) -> list[OldMessage]:
    """The messages worth showing, in the order they came in (oldest first)."""

    def mine(message: Any) -> bool:
        return (message.author.id == me and message.type in _WRITTEN and str(message.id) not in from_app)

    answers = _answers(messages, mine)
    found = []
    for message in messages:
        if message.type not in _WRITTEN:
            continue
        own = mine(message)
        if own:
            shown = [c for c in cards(message) if not _is_status(c)]
            lines = _PING.sub("", message.content).rstrip().splitlines()
            if message.id in answers and lines and _facts_line(lines[-1]):
                lines.pop()
            text = "\n\n".join(filter(None, ["\n".join(lines), *map(_card_text, shown), _names(message)]))
            is_answer = message.id in answers or any(
                f.name in _RUN_FACTS and f.inline for c in shown for f in c.fields)
            who = "session" if is_answer else "bot"
        else:
            # What stands in a card next to somebody's words is a link's preview
            # or another program's: only the words are theirs.
            sent_here = str(message.id) in from_app
            who = "owner" if sent_here or is_owner(message.author.id) else "guest"
            words = mirror.words(message.content) if sent_here else message.content
            text = "\n\n".join(filter(None, [words, _names(message)]))
        pictures = _pictures(message, own=own)
        text = _clean(text)
        if text or pictures:
            found.append(OldMessage(str(message.id), message.created_at.timestamp(), who, text, pictures))
    return found
