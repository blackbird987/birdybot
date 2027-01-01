"""What stands in Discord of a message that waited and was cancelled or changed.

What was sent from the app is in the thread as one or more posts of the bot, and
those the bot can edit and delete. What somebody typed in Discord is theirs: a
change of that is posted under it. The message itself is settled before any of
this starts (``bot/engine/steering.py``), so nothing here decides what the session
gets. When Discord refuses, the thread says so, and that shows in the app too.
"""

from __future__ import annotations

import logging
from itertools import zip_longest
from typing import TYPE_CHECKING, Any

import discord

from bot.discord import attachments, late_copies, mirror
from bot.engine.pending import PendingPrompt
from bot.store import event_log

if TYPE_CHECKING:
    from bot.discord.bot import ClaudeBot

log = logging.getLogger(__name__)

STILL_THERE = "That message was cancelled, but I could not remove it from Discord. The session does not get it."
STILL_OLD = "That message was changed, but Discord still shows the old words. The session gets the new ones."


async def cancelled(bot: ClaudeBot, entry: PendingPrompt) -> None:
    """Clean up what came with a message that is not going to its session."""
    attachments.unlink_image_paths(entry.image_paths, site="cancelled")
    own = entry.own
    if own is None or not own.posted_by_bot:
        return
    try:
        if own.client_id and (late := _late(bot)) is not None:
            own.post_ids = await late.take_back(own.client_id)
        if not own.post_ids:
            return
        channel = await _channel(bot, entry)
        with event_log.covered():
            for post in own.post_ids:
                await _delete(channel, post)
    except Exception as exc:
        await _say(bot, entry, STILL_THERE, exc)


async def changed(bot: ClaudeBot, entry: PendingPrompt, now: str, change_id: str) -> None:
    """Show the new words in Discord."""
    own = entry.own
    if own is None:
        return
    try:
        if own.client_id and (late := _late(bot)) is not None:
            posts = await late.new_words(own.client_id, now)
            if posts is None:
                return
            own.post_ids = posts
        channel = await _channel(bot, entry)
        with event_log.covered():
            if own.posted_by_bot:
                await _rewrite(bot, channel, entry, now)
            else:
                posts = [await _post(channel, piece) for piece in mirror.pieces(now, mirror.CHANGED)]
                # These are the owner's words as much as the ones above them.
                bot._store.put_app_send(change_id, entry.channel_id, posts)
    except Exception as exc:
        await _say(bot, entry, STILL_OLD, exc)


async def _rewrite(bot: ClaudeBot, channel: Any, entry: PendingPrompt, now: str) -> None:
    """Which posts hold words is read from the posts: after a change there can be
    words behind the pictures, and a post with only pictures between two with words."""
    own = entry.own
    shown = [post for post in [await _look_up(channel, id_) for id_ in own.post_ids] if post]
    worded = [post for post in shown if post.content]
    texts = mirror.copy_of(now, own.not_here, files=any(post.attachments for post in shown))
    before = list(own.post_ids)
    for post, text in zip_longest(worded, texts):
        if post is None:
            own.post_ids.append(await _post(channel, text))
        elif text is not None:
            await post.edit(content=text, allowed_mentions=discord.AllowedMentions.none())
        elif post.attachments:
            await post.edit(content="")
        else:
            await _delete(channel, str(post.id))
            own.post_ids.remove(str(post.id))
    if own.client_id and own.post_ids != before:
        bot._store.put_app_send(own.client_id, entry.channel_id, own.post_ids)


def _late(bot: ClaudeBot) -> late_copies.LateCopies | None:
    found = getattr(bot, "_late_copies", None)
    return found if isinstance(found, late_copies.LateCopies) else None


async def _channel(bot: ClaudeBot, entry: PendingPrompt) -> Any:
    channel_id = int(entry.channel_id)
    return bot.get_channel(channel_id) or await bot.fetch_channel(channel_id)


async def _look_up(channel: Any, message_id: str) -> Any | None:
    try:
        return await channel.fetch_message(int(message_id))
    except discord.NotFound:
        return None  # somebody deleted it


async def _delete(channel: Any, message_id: str) -> None:
    try:
        await channel.get_partial_message(int(message_id)).delete()
    except discord.NotFound:
        pass  # somebody did that already


async def _post(channel: Any, piece: str) -> str:
    sent = await channel.send(piece, silent=True, allowed_mentions=discord.AllowedMentions.none())
    return str(sent.id)


async def _say(bot: ClaudeBot, entry: PendingPrompt, text: str, exc: Exception) -> None:
    log.warning("The copy of a message in Discord could not be settled (%s)", type(exc).__name__)
    try:
        await bot.messenger.send_text(entry.channel_id, text, silent=True)
    except Exception:
        log.warning("Could not say so either", exc_info=True)
