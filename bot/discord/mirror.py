"""The Discord copy of what the owner sent from the own app.

The bot posts it, so Discord says the bot wrote it, while the words are the
owner's. Whoever reads a thread's history to learn what the owner asked has to
count these as theirs: by the ids the inbox stored when it posted them, and
never by how a message looks. A session can write any text it likes, the first
line below included.
"""

from __future__ import annotations

from bot.discord.formatter import chunk_message
from bot.platform.redact import redact_secrets

# Discord's small grey text, so it reads as a note and not as their words.
MARKER = "-# Sent from the app"
# Above words that take the place of a message the owner typed in Discord.
CHANGED = "-# Changed from the app, this goes instead"
# The bot's own line above it in a session that was started from a page.
ABOUT = "-# About: "
# The bot's own line about a file that went to the session and is not in the copy.
NOT_HERE = "-# Not in this copy: "
# A piece of an answer, above what the owner said about it. The session wrote that.
PIECE = "-# > "
# One line of it is enough to know which piece it was.
_PIECE_CHARS = 300
_DISCORD_LIMIT = 2000


def pieces(text: str, marker: str = MARKER) -> list[str]:
    """``text`` as the messages to post, the first one marked. Filtered before
    it is cut, so no secret is split over two messages."""
    chunks = chunk_message(redact_secrets(text), _DISCORD_LIMIT - len(marker) - 1)
    # Discord refuses a message of only white space.
    chunks = [c for c in chunks if c.strip()]
    return [f"{marker}\n{chunks[0]}", *chunks[1:]] if chunks else []


def copy_of(text: str, not_here: list[str], *, files: bool) -> list[str]:
    """The whole copy of a message from the app. One without words still says where
    it comes from, above its ``files`` or the lines about those that are ``not_here``."""
    texts = pieces(text) or ([MARKER] if files or not_here else [])
    return with_lines(texts, not_here) if not_here else texts


def with_lines(texts: list[str], lines: list[str]) -> list[str]:
    """``texts`` with the bot's own ``lines`` under the last one."""
    under = "\n".join(lines)
    if texts and len(texts[-1]) + 1 + len(under) <= _DISCORD_LIMIT:
        return [*texts[:-1], f"{texts[-1]}\n{under}".rstrip("\n")]
    return [*texts, *chunk_message(under, _DISCORD_LIMIT)]


def piece(text: str) -> str:
    """A piece of an answer as one line of the bot's own. One line that is always
    shorter than half a message, so that no cut goes through it and leaves a rest
    that reads as the owner's words."""
    line = " ".join(text.replace("```", "").split())
    return PIECE + (f"{line[:_PIECE_CHARS].rstrip()} (it goes on)" if len(line) > _PIECE_CHARS else line)


def words(content: str) -> str:
    """The owner's words in one mirrored message."""
    theirs = content.removeprefix(MARKER).removeprefix(CHANGED)
    return "\n".join(line for line in theirs.split("\n") if not line.startswith((NOT_HERE, PIECE))).strip()


def all_sent_from_app(store) -> dict[int, dict[str, str]]:
    """The same for every thread at once, by its id."""
    found: dict[int, dict[str, str]] = {}
    list_sends = getattr(store, "list_app_sends", None)
    for client_id, record in (list_sends() if list_sends else {}).items():
        thread = str(record.get("thread_id") or "")
        if thread.isdigit():
            found.setdefault(int(thread), {}).update(
                (str(message_id), client_id) for message_id in record.get("message_ids") or [])
    return found


def sent_from_app(store, thread_id: str) -> dict[str, str]:
    """Which messages in a thread hold the owner's words: message id to the id
    of the send it belongs to. Pieces of one long message share that id."""
    list_sends = getattr(store, "list_app_sends", None)
    if list_sends is None:
        return {}
    return {
        str(message_id): client_id
        for client_id, record in list_sends().items()
        if str(record.get("thread_id")) == str(thread_id)
        for message_id in record.get("message_ids") or []
    }
