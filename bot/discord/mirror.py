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
_DISCORD_LIMIT = 2000


def pieces(text: str, marker: str = MARKER) -> list[str]:
    """``text`` as the messages to post, the first one marked. Filtered before
    it is cut, so no secret is split over two messages."""
    chunks = chunk_message(redact_secrets(text), _DISCORD_LIMIT - len(marker) - 1)
    # Discord refuses a message of only white space.
    chunks = [c for c in chunks if c.strip()]
    return [f"{marker}\n{chunks[0]}", *chunks[1:]] if chunks else []


def words(content: str) -> str:
    """The owner's words in one mirrored message."""
    return content.removeprefix(MARKER).removeprefix(CHANGED).strip()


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
