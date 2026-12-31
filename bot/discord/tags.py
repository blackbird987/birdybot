"""Forum tag management — apply status/mode tags to threads."""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING

import discord

from bot.discord import channels
from bot.engine import fresh_start, nothing_new
from bot.platform.formatting import MODE_DISPLAY

if TYPE_CHECKING:
    from bot.discord.bot import ClaudeBot
    from bot.discord.forums import ThreadInfo

log = logging.getLogger(__name__)


def _thread_mode(bot: ClaudeBot, info: ThreadInfo | None) -> str:
    """Resolve the user-controlled thread mode, falling back to the global default.

    Forum mode tags reflect the thread's persisted mode setting, not the mode
    of whichever chain step happened to run last.
    """
    if info and info.mode:
        return info.mode
    return bot._store.mode


async def apply_thread_tags(
    thread: discord.Thread, status: str, origin: str = "bot",
    mode: str | None = None, *, merged: bool = False,
) -> None:
    """Apply forum tags to a thread based on status + mode. Fire-and-forget safe."""
    try:
        if not isinstance(thread.parent, discord.ForumChannel):
            return
        forum = thread.parent
        tag_map = {t.name: t for t in forum.available_tags}
        if not tag_map or (merged and "merged" not in tag_map):
            tag_map = await channels.ensure_forum_tags(forum)

        desired_tags = []
        if merged and "merged" in tag_map:
            desired_tags.append(tag_map["merged"])
        elif status == "completed" and "completed" in tag_map:
            desired_tags.append(tag_map["completed"])
        elif status == "failed" and "failed" in tag_map:
            desired_tags.append(tag_map["failed"])
        elif status == "running" and "active" in tag_map:
            desired_tags.append(tag_map["active"])

        if origin == "cli" and "cli" in tag_map:
            desired_tags.append(tag_map["cli"])

        if mode and mode in tag_map:
            desired_tags.append(tag_map[mode])

        if desired_tags:
            await thread.edit(applied_tags=desired_tags[:5])
    except Exception:
        log.debug("Failed to apply tags to thread %s", thread.id, exc_info=True)


async def try_apply_tags_after_run(bot: ClaudeBot, channel_id: str) -> None:
    """Check latest instance status and apply tags to the thread.

    Always clears the 'active' tag — either by replacing with completion
    tags, or as a standalone fallback if no instance is found. Also runs
    a spawn-color release check when a family member transitions to a
    terminal status.
    """
    ch = bot.get_channel(int(channel_id))
    if not ch or not isinstance(ch, discord.Thread):
        return
    lookup = bot._forums.thread_to_project(channel_id)
    if not lookup:
        return
    forum_project, info = lookup

    # A thread waiting on a watched job is genuinely busy — the turn ended, but
    # the bot will resume it the moment the job finishes. Clearing "active"
    # here would tag it completed and make a working thread look finished.
    from bot.engine import watches as watches_mod
    if watches_mod.has_armed_watch(bot._store, channel_id):
        await set_thread_active_tag(bot, ch, True)
        return

    mode = _thread_mode(bot, info)
    new_status: str | None = None
    # The newest run of this session. A check that found nothing new leaves the
    # thread with the tag it had, so that one looks further back.
    runs = bot._store.list_instances(all_=True) if info.session_id else []
    now = fresh_start.current(bot._store)
    recent = [i for i in runs[:5] if now(i.session_id) == info.session_id]
    if recent and recent[0].nothing_new:
        recent = [i for i in runs if now(i.session_id) == info.session_id]
    if inst := nothing_new.newest_with_news(recent):
        new_status = "running" if inst.goes_on_by_itself else inst.status.value
        await apply_thread_tags(ch, new_status, info.origin, mode=mode)
    if new_status is None:
        # No matching instance — still clear "active" tag as fallback
        await set_thread_active_tag(bot, ch, False)

    # Spawn-color release: when a thread reaches a terminal status, check if
    # its entire family is now idle and release the slot back to the pool.
    # The historical color stays on thread names; we only free the index.
    if new_status in ("completed", "failed", "killed"):
        from bot.discord import spawn_colors

        def _is_active(tid: str) -> bool:
            sublookup = bot._forums.thread_to_project(tid)
            if not sublookup:
                return False
            _, sub_info = sublookup
            if not sub_info.session_id:
                return False
            for sub_inst in bot._store.list_instances():
                if now(sub_inst.session_id) == sub_info.session_id:
                    return sub_inst.goes_on_by_itself or sub_inst.status.value in ("queued", "running")
            return False

        try:
            await spawn_colors.release_if_empty(
                channel_id, _is_active, forum_project, bot._store, bot._forums,
            )
        except Exception:
            log.debug(
                "Spawn-color release check failed for thread %s",
                channel_id, exc_info=True,
            )


async def set_thread_near_limit_tag(
    bot: ClaudeBot,
    channel_or_id: "discord.abc.GuildChannel | discord.Thread | str | None",
    apply: bool,
) -> None:
    """Add or remove the `near-limit` forum tag on a thread.

    Fire-and-forget safe; silently no-ops on wrong channel type, missing
    permission, or tag cap exhaustion.
    """
    if isinstance(channel_or_id, str):
        channel = bot.get_channel(int(channel_or_id))
    else:
        channel = channel_or_id
    if not isinstance(channel, discord.Thread):
        return
    if not isinstance(channel.parent, discord.ForumChannel):
        return
    try:
        tag_map = {t.name: t for t in channel.parent.available_tags}
        if "near-limit" not in tag_map:
            tag_map = await channels.ensure_forum_tags(channel.parent)
        tag = tag_map.get("near-limit")
        if not tag:
            return

        current = list(channel.applied_tags)
        if apply and tag not in current:
            current.append(tag)
        elif not apply and tag in current:
            current.remove(tag)
        else:
            return  # no change needed

        await channel.edit(applied_tags=current[:5])
        log.debug("Set near-limit=%s on thread %s", apply, channel.id)
    except Exception:
        log.debug(
            "Failed to toggle near-limit on thread %s",
            getattr(channel, "id", "?"), exc_info=True,
        )


async def set_thread_active_tag(
    bot: ClaudeBot,
    channel: discord.abc.GuildChannel | discord.Thread | None,
    active: bool,
) -> None:
    """Add or remove the 'active' forum tag on a thread.

    Tag-only edits use Discord's normal rate limit (~5/5s), not the
    harsh 2-per-10-min thread name rate limit. Fire-and-forget safe.
    """
    if not isinstance(channel, discord.Thread):
        return
    if not isinstance(channel.parent, discord.ForumChannel):
        return
    try:
        tag_map = {t.name: t for t in channel.parent.available_tags}
        if not tag_map:
            tag_map = await channels.ensure_forum_tags(channel.parent)
        active_tag = tag_map.get("active")
        if not active_tag:
            return

        original_tags = list(channel.applied_tags)
        current_tags = list(original_tags)
        if active:
            if active_tag not in current_tags:
                current_tags.append(active_tag)
            # Also set mode tag
            lookup = bot._forums.thread_to_project(str(channel.id))
            info = lookup[1] if lookup else None
            mode = _thread_mode(bot, info)
            mode_tag = tag_map.get(mode)
            # Remove other mode tags, add current
            for m in MODE_DISPLAY:
                mt = tag_map.get(m)
                if mt and mt in current_tags:
                    current_tags.remove(mt)
            if mode_tag and mode_tag not in current_tags:
                current_tags.append(mode_tag)
        else:
            if active_tag in current_tags:
                current_tags.remove(active_tag)

        if current_tags != original_tags:
            await channel.edit(applied_tags=current_tags[:5])
            log.debug("Set thread %s active=%s", channel.id, active)
    except Exception:
        log.debug("Failed to set active tag on thread %s", channel.id, exc_info=True)
