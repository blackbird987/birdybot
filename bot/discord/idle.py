"""Thread sleep/wake management — idle indicator via 💤 prefix."""

from __future__ import annotations

import asyncio
import logging
from typing import TYPE_CHECKING

import discord

from bot.discord import channels, spawn_colors

if TYPE_CHECKING:
    from bot.discord.bot import ClaudeBot

log = logging.getLogger(__name__)


def _channel_has_running_task(bot: ClaudeBot, channel_id: str) -> bool:
    """Check if any instance is actively running for this channel's session."""
    from bot.claude.types import InstanceStatus

    lookup = bot._forums.thread_to_project(channel_id)
    if not lookup:
        return False
    _, info = lookup
    if not info.session_id:
        return False
    for inst in bot._store.list_instances():
        if inst.session_id == info.session_id and inst.status == InstanceStatus.RUNNING:
            return True
    return False


def _channel_has_armed_watch(bot: ClaudeBot, channel_id: str) -> bool:
    """True while this thread is waiting on a watched job.

    The turn has ended, so nothing else here counts it as busy — but a 💤 on a
    thread the bot is actively polling for is the exact wrong signal, and the
    heartbeat message editing itself under a sleeping title reads as broken.
    """
    try:
        from bot.engine import watches
        return watches.has_armed_watch(bot._store, channel_id)
    except Exception:
        return False


def _channel_has_pending_prompt(channel_id: str) -> bool:
    """True if an interactive Queued embed with live buttons exists.

    Archiving the thread would break those buttons — idle sleep must wait.
    """
    try:
        from bot.engine import pending as pending_mod
        return pending_mod.channel_has_pending(channel_id)
    except Exception:
        return False


def schedule_sleep(bot: ClaudeBot, channel_id: str) -> None:
    """Schedule 💤 after 5 min idle. Cancel any existing timer first.

    Always schedules the timer — the callback (_apply_sleep) re-checks
    whether a task is still running before applying.  We intentionally
    do NOT early-return here because the instance status update is async
    and often still shows RUNNING when this is called from the message
    handler's ``finally`` block.
    """
    cancel_sleep(bot, channel_id)

    gen = bot._sleep_gen.get(channel_id, 0) + 1
    bot._sleep_gen[channel_id] = gen
    loop = asyncio.get_running_loop()
    bot._idle_timers[channel_id] = loop.call_later(
        300,  # 5 min — leaves room for wake edit within 10-min rate limit
        lambda cid=channel_id, g=gen: asyncio.create_task(_apply_sleep(bot, cid, g)),
    )


def cancel_sleep(bot: ClaudeBot, channel_id: str) -> None:
    """Cancel pending sleep timer and invalidate any in-flight callbacks."""
    timer = bot._idle_timers.pop(channel_id, None)
    if timer:
        timer.cancel()
    # Bump generation so stale create_task'd coroutines no-op
    bot._sleep_gen[channel_id] = bot._sleep_gen.get(channel_id, 0) + 1


async def _apply_sleep(bot: ClaudeBot, channel_id: str, gen: int) -> None:
    """Called by timer — set the thread to sleeping."""
    if bot._sleep_gen.get(channel_id) != gen:
        return  # Stale: timer was cancelled or rescheduled
    # Don't sleep if a task is running, OR a pending-prompt embed has live
    # buttons the user might tap (archived threads reject interactions).
    if _channel_has_running_task(bot, channel_id):
        bot._idle_timers.pop(channel_id, None)
        return
    if _channel_has_armed_watch(bot, channel_id):
        bot._idle_timers.pop(channel_id, None)
        return
    if _channel_has_pending_prompt(channel_id):
        bot._idle_timers.pop(channel_id, None)
        return
    bot._idle_timers.pop(channel_id, None)
    try:
        _start_idle_judge(bot, channel_id)
    except Exception:  # never at the cost of the 💤
        log.exception("Could not start the idle judge in %s", channel_id)
    ch = bot.get_channel(int(channel_id))
    await set_thread_sleeping(bot, ch)


_idle_judge_tasks: set[asyncio.Task] = set()


def _start_idle_judge(bot: ClaudeBot, channel_id: str) -> None:
    """Judge what this thread's session committed, in repos that have the judge on."""
    from bot.engine import judge, usage_brake

    lookup = bot._forums.thread_to_project(channel_id)
    if not lookup:
        return
    project, info = lookup
    if not info.session_id or not judge.enabled_for(project.repo_name):
        return
    repo_path = bot._store.list_repos().get(project.repo_name)
    if not repo_path:
        return

    def still_idle() -> bool:
        return not (
            _channel_has_running_task(bot, channel_id)
            or _channel_has_armed_watch(bot, channel_id)
            or _channel_has_pending_prompt(channel_id)
        )

    async def start_repair(prompt: str) -> bool:
        return await bot._replay_to_thread(channel_id, prompt, source="judge_repair")

    ctx = bot._ctx(channel_id, repo_name=project.repo_name, source="judge")
    ctx.maybe_prime_briefing = None

    async def run() -> None:
        # Near the weekly limit this round is skipped. The commits stay unjudged,
        # so the next time the thread goes idle they are looked at.
        if await usage_brake.skip_round(bot._store, f"the idle judge in {channel_id}"):
            return
        await judge.judge_idle_thread(
            ctx,
            session_id=info.session_id,
            repo_name=project.repo_name,
            repo_path=repo_path,
            still_idle=still_idle,
            start_repair=start_repair,
        )

    task = asyncio.create_task(run())
    _idle_judge_tasks.add(task)
    task.add_done_callback(_idle_judge_tasks.discard)


async def set_thread_sleeping(
    bot: ClaudeBot,
    channel: discord.abc.GuildChannel | discord.Thread | None,
) -> None:
    """Add 💤 prefix to thread name (idle > 5 min).

    Thread name edits have a harsh 2-per-10-min rate limit.
    We budget one edit for sleep, one for wake.
    """
    if not isinstance(channel, discord.Thread):
        return
    is_sleeping, topic = channels.parse_thread_name(channel.name)
    if is_sleeping:
        return
    tid = str(channel.id)
    if tid in bot._name_editing:
        return
    bot._name_editing.add(tid)
    try:
        sleeping_base = channels.build_sleeping_thread_name(topic)
        # Re-apply the family color (if any) so the spawn category prefix
        # survives going idle — composes to "🟧 💤 | topic".
        lookup = bot._forums.thread_to_project(tid)
        if lookup is not None:
            forum_project, _info = lookup
            new_name = await spawn_colors.compose_name(
                tid, sleeping_base, forum_project, bot._store,
            )
        else:
            new_name = sleeping_base
        try:
            await channel.edit(name=new_name)
            log.debug("Thread %s now sleeping", channel.id)
        except Exception:
            log.debug("Failed to set thread sleeping", exc_info=True)
    finally:
        bot._name_editing.discard(tid)


async def clear_thread_sleeping(
    bot: ClaudeBot,
    channel: discord.abc.GuildChannel | discord.Thread | None,
) -> None:
    """Remove 💤 prefix from thread name (processing started)."""
    if not isinstance(channel, discord.Thread):
        return
    is_sleeping, topic = channels.parse_thread_name(channel.name)
    if not is_sleeping:
        return
    tid = str(channel.id)
    if tid in bot._name_editing:
        return
    bot._name_editing.add(tid)
    try:
        # Restore the family color (if any) on wake; sleep had replaced it.
        lookup = bot._forums.thread_to_project(tid)
        if lookup is not None:
            forum_project, _info = lookup
            new_name = await spawn_colors.compose_name(
                tid, channels.build_thread_name(topic), forum_project, bot._store,
            )
        else:
            new_name = channels.build_thread_name(topic)
        try:
            await channel.edit(name=new_name)
            log.debug("Thread %s woke up", channel.id)
        except Exception:
            log.debug("Failed to clear thread sleep", exc_info=True)
    finally:
        bot._name_editing.discard(tid)
