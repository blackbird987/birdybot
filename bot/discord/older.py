"""What was said in a thread before the event log was there, as the app shows it.

It takes messages of Discord, or the same out of the bot's own copy
(``older_form.message``), and the rules are the same for both.

Who wrote a message goes by the id of its author, and by the ids the inbox
stored for what the owner sent from the app (``mirror.sent_from_app``). How a
message looks only tells the bot's own messages apart from each other: an
answer, a note, or a status card that nobody needs to read back. A session can
write any text it likes, so looks never make something the owner's words.

Design notes: ``docs/design/app-server.md``, ``docs/design/older-copy.md``.
"""

from __future__ import annotations

import re
from bisect import bisect_left
from collections.abc import Callable, Collection, Iterable, Mapping, Sequence
from pathlib import PurePosixPath
from typing import Any

import discord

from bot.app_server.inbox import OldMessage, OldPage, OldPicture
from bot.discord import mirror
from bot.pictures import KINDS
from bot.platform.modes import MODE_DISPLAY
from bot.platform.redact import redact_secrets
from bot.store import picture_store

# Longer than anything Discord takes in one message, embeds included.
MAX_CHARS = 12_000
# How many the app gets at once. More only when one long text would be cut otherwise.
SHOWN = 50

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
    return _lengths(message)[0] + _lengths(following)[1] >= _FULL


def _lengths(message: Any) -> tuple[int, int]:
    """Of the text and of its first line, as they were sent. A stored message has
    them with it when a key was taken out, since that makes a text shorter."""
    kept = getattr(message, "lengths", None)
    return kept or (len(message.content), len(message.content.partition("\n")[0]))


def _together(first: Any, second: Any, mine: Callable[[Any], bool]) -> bool:
    """Whether what the second one is can only be told next to the first: it
    comes right after the card of a run, or goes on with a long text."""
    if not (mine(first) and _plain(second, mine)):
        return False
    return any(map(_is_status, cards(first))) or (
        _plain(first, mine) and not _ends_answer(first) and _runs_on(first, second))


def _plain(message: Any, mine: Callable[[Any], bool]) -> bool:
    return bool(mine(message) and message.content and not cards(message))


def _answers(messages: Sequence[Any], mine: Callable[[Any], bool]) -> set[int]:
    """The ids of the plain messages that hold an answer, whole or in pieces.

    An answer comes right after the card of its run and ends with the line of
    run facts, or with the buttons of a result. Older ones have neither, so for
    those the place after the card has to do.

    What a message is may depend on another one only where ``_together`` says so.
    ``page`` cuts by that.
    """
    found: set[int] = set()
    for i, message in enumerate(messages):
        if not _plain(message, mine):
            continue
        if _ends_answer(message):
            found.add(message.id)
            while i and messages[i - 1].id not in found and _plain(messages[i - 1], mine) and (
                    _together(messages[i - 1], messages[i], mine)):
                i -= 1
                found.add(messages[i].id)
        elif i and _together(messages[i - 1], message, mine) and (
                messages[i - 1].id in found or not _plain(messages[i - 1], mine)):
            found.add(message.id)
    return found


def _card_text(card: Any) -> str:
    """Its title, its text and its paragraphs. The small facts side by side are
    figures of the run."""
    parts = [f"**{card.title}**" if card.title else "", card.description or ""]
    parts += [f"**{f.name}**\n{f.value}" for f in card.fields if not f.inline and f.name != "Stats"]
    return "\n\n".join(p for p in parts if p.strip())


def _clean(text: str, as_kept: bool = False) -> str:
    # Filtered before it is cut, so half a key never gets past the filter.
    text = text.strip()
    return (text if as_kept else redact_secrets(text))[:MAX_CHARS]


def _mine(me: int, from_app: Mapping[str, str]) -> Callable[[Any], bool]:
    def mine(message: Any) -> bool:
        return (message.author.id == me and message.type in _WRITTEN and str(message.id) not in from_app)
    return mine


def read(messages: Sequence[Any], *, me: int, is_owner: Callable[[int], bool],
         from_app: Mapping[str, str], go_on: Callable[[], None] | None = None,
         as_kept: bool = False) -> list[OldMessage]:
    """The messages worth showing, in the order they came in (oldest first).
    ``as_kept`` leaves the filter out, for a look that nobody hears about."""
    mine = _mine(me, from_app)
    answers = _answers(messages, mine)
    found = []
    for message in messages:
        if go_on is not None:
            go_on()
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
        text = _clean(text, as_kept)
        if text or pictures:
            found.append(OldMessage(str(message.id), message.created_at.timestamp(), who, text, pictures))
    return found


def _cuts(messages: Sequence[Any], mine: Callable[[Any], bool], *, above: bool, below: bool) -> list[int]:
    """The places where nothing is cut through. An end counts when there is nothing
    on that side that was not read (``above``, ``below``)."""
    clean = [i for i in range(1, len(messages)) if not _together(messages[i - 1], messages[i], mine)]
    return [*([] if above else [0]), *clean, *([] if below else [len(messages)])]


def whole(messages: Sequence[Any], first: int, last: int, *, above: bool, below: bool, me: int,
          from_app: Mapping[str, str]) -> slice | None:
    """The smallest part that says what the messages from ``first`` to ``last`` are,
    or None when that takes more of them than were read."""
    cuts = _cuts(messages, _mine(me, from_app), above=above, below=below)
    low = max((i for i in cuts if i < len(messages) and messages[i].id <= first), default=None)
    high = min((i for i in cuts if i and messages[i - 1].id >= last), default=None)
    return None if low is None or high is None else slice(low, high)


def page(messages: Sequence[Any], *, more: bool, me: int, is_owner: Callable[[int], bool],
         from_app: Mapping[str, str], purged: Collection[int] = ()) -> OldPage:
    """The end of what was read (oldest first), cut where nothing is cut through.

    ``more``: there are messages before these. What the first one is can't be
    told then, because the one before it was not read, so the page begins later.
    The cursor is where the page begins, so the next one ends right before it. It
    always goes down, and is None only when nothing comes before.
    """
    if not messages:
        return OldPage()
    left = [m for m in messages if m.id not in purged]
    if not left:
        return OldPage((), messages[0].id if more else None)
    mine = _mine(me, from_app)
    shown = read(left, me=me, is_owner=is_owner, from_app=from_app)
    clean = _cuts(left, mine, above=more, below=True)
    ids = [int(m.id) for m in shown]    # in the order they came in, so they only go up

    def count(at: int) -> int:
        return len(ids) - bisect_left(ids, left[at].id)

    # The oldest place that keeps it short. Else the next one before that, and with
    # one text longer than all that was read there is no such place.
    start = next((i for i in clean if 0 < count(i) <= SHOWN), None)
    if start is None:
        start = next((i for i in reversed(clean) if count(i)), clean[0] if clean else 0)
    found = tuple(shown[len(ids) - count(start):])
    return OldPage(found, left[start].id if more or start else None)


def piece(messages: Sequence[Any], *, at: int | None, above: bool, below: bool, me: int,
          is_owner: Callable[[int], bool], from_app: Mapping[str, str], purged: Collection[int] = ()) -> OldPage:
    """What was read around the message ``at``, cut at both ends where nothing is cut
    through. Without ``at``: from the first one on, which is where a page before it
    ended. ``above`` and ``below``: there are messages on that side that were not read.
    """
    left = [m for m in messages if m.id not in purged]
    if not left:
        return OldPage((), messages[0].id if messages and above else None, messages[-1].id if messages and below else None)
    mine = _mine(me, from_app)
    shown = read(left, me=me, is_owner=is_owner, from_app=from_app)
    ids = [int(m.id) for m in shown]
    asked = {int(m.id) for m in shown if m.who in ("owner", "guest")}
    clean = _cuts(left, mine, above=above, below=below)

    def count(low: int, high: int) -> int:
        end = len(ids) if high == len(left) else bisect_left(ids, left[high].id)
        return end - bisect_left(ids, left[low].id)

    start, here, most = 0, 0, SHOWN
    if at is not None:
        here = min(bisect_left(left, at, key=lambda m: m.id), len(left) - 1)
        most = SHOWN // 2
        before = [i for i in clean if i <= here]
        near = [i for i in before if count(i, here) <= most]
        # From where somebody asked something, so that an answer has its question.
        start = next((i for i in near if i < here and left[i].id in asked), next(iter(near), before[-1] if before else 0))
    ends = [i for i in clean if i > here]
    end = next((i for i in reversed(ends) if 0 < count(here, i) <= most), None)
    if end is None:
        end = next((i for i in ends if count(here, i)), ends[-1] if ends else len(left))
    first = bisect_left(ids, left[start].id)
    return OldPage(tuple(shown[first : first + count(start, end)]), left[start].id if above or start else None,
                   left[end - 1].id if below or end < len(left) else None)
