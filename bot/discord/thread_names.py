"""Writing a session thread's name in Discord: the sleep mark, a title, the
family color and the name the owner gave it.

Every one of them goes through ``write``, for two reasons:

- **A name of the owner's wins.** It is looked up at the last moment, right
  before the edit, so a title or a sleep mark that was on its way carries it too.
- **Discord takes two name edits per thread in ten minutes** and discord.py
  answers the third by sleeping until it may, 127 seconds were seen. So the edits
  are counted here, one count per thread whatever the edit is for. Without room
  nothing waits: a rename and a sleep mark are tried again on the minute
  (``settle``, from the tick in app_closing.py), a title at the next turn.

``name_due`` on the owner's mark says that Discord does not have the name yet,
so that holds through a restart. The counts and the late sleep marks do not.
"""

from __future__ import annotations

import asyncio
import logging
import time
from typing import TYPE_CHECKING

import discord

from bot.discord import channels, spawn_colors
from bot.engine import owner_marks

if TYPE_CHECKING:
    from bot.discord.bot import ClaudeBot
    from bot.discord.forums import ForumProject

log = logging.getLogger(__name__)

EDITS = 2
PER_SECS = 600
# For one edit from the tick: longer only means Discord told it to wait.
GIVE_UP_SECS = 60

_edits: dict[str, list[float]] = {}   # thread -> when its last edits were sent
_late: dict[str, bool] = {}           # thread -> asleep or not, which Discord does not show yet


def has_room(thread_id: str) -> bool:
    recent = [at for at in _edits.get(thread_id, ()) if time.time() - at < PER_SECS]
    if recent:
        _edits[thread_id] = recent
    else:
        _edits.pop(thread_id, None)
    return len(recent) < EDITS


def count_edit(thread_id: str) -> None:
    """Right before an edit is sent, also one that fails: Discord counts those."""
    _edits[thread_id] = [*_edits.get(thread_id, ())[-EDITS:], time.time()]


async def compose(store, project: ForumProject | None, thread_id: str, topic: str, *, sleeping: bool) -> str:  # noqa: ANN001
    """The whole name as Discord should show it."""
    topic = owner_marks.of(store, thread_id).name or topic
    build = channels.build_sleeping_thread_name if sleeping else channels.build_thread_name
    if project is None:
        return build(topic)
    return await spawn_colors.compose_name(thread_id, build(topic), project, store)


async def write(bot: ClaudeBot, thread: discord.Thread, *, topic: str | None = None,
                sleeping: bool | None = None, stay_archived: bool = False) -> bool:
    """Bring the name in Discord up to date. ``topic`` and ``sleeping`` are what
    changes, the rest stays as it is there. False when it can't be done now."""
    tid, store = str(thread.id), bot._store
    if tid in bot._name_editing:
        _note_late(tid, sleeping)
        return False
    bot._name_editing.add(tid)
    asleep, shown = channels.parse_thread_name(thread.name)
    want = _late.pop(tid, asleep) if sleeping is None else sleeping
    _late.pop(tid, None)
    try:
        lookup = bot._forums.thread_to_project(tid)
        owners = owner_marks.of(store, tid).name
        name = await compose(store, lookup[0] if lookup else None, tid, topic or shown, sleeping=want)
        if name != thread.name:
            if not has_room(tid):
                _note_late(tid, want if want != asleep else None)
                return False
            count_edit(tid)
            if stay_archived:
                await bot._forums._rename_thread_keeping_sleep(thread, name)
            else:
                await thread.edit(name=name)
    except BaseException:   # also one that was given up on, which is a CancelledError
        if tid not in _late:   # what was asked for during the edit is newer
            _note_late(tid, want if want != asleep else None)
        raise
    finally:
        bot._name_editing.discard(tid)
    marks = owner_marks.of(store, tid)
    if marks.name_due is not None and marks.name == owners:
        owner_marks.put(store, tid, name_due=None)
    return True


def _note_late(tid: str, sleeping: bool | None) -> None:
    if sleeping is not None:
        _late[tid] = sleeping


async def settle(bot: ClaudeBot) -> None:
    """Everything Discord does not show yet and has room for. Only the newest name
    of a thread is ever sent, however often it was changed."""
    store = bot._store
    due = [tid for tid, marks in owner_marks.read(store).items() if marks.name and marks.name_due is not None]
    for tid in dict.fromkeys([*due, *_late]):
        if not has_room(tid) or tid in bot._name_editing:
            continue
        try:
            thread = await bot._forums._get_or_fetch(int(tid))
            if not isinstance(thread, discord.Thread):
                _late.pop(tid, None)
                owner_marks.put(store, tid, name_due=None)
                continue
            if thread.archived and tid not in due:
                _late.pop(tid, None)   # a post that is put away needs no sleep mark
                continue
            async with asyncio.timeout(GIVE_UP_SECS):
                await write(bot, thread, stay_archived=True)
        except Exception as exc:
            log.warning("Could not bring the name of thread %s up to date (%s)", tid, type(exc).__name__)
