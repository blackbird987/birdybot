"""What can be done about a message that waits, and about the turn it waits for.

One place for Discord's Steer and Cancel and for the same in the own app: send it
now, cancel it, change it, and stop what runs to make room. Neither side keeps a
rule of its own. See ``docs/design/kill-steer.md``, "Steering".

How it fits together:

* A message that finds the thread's lock taken gets an entry
  (``bot/engine/pending.py``) and waits for the lock. The coroutine that waits is
  also the one that runs it, whatever happened to the entry in between. Nothing
  runs a message in its place, so nothing can run it twice.
* Sent now: the entry goes to the front of the line, the turn that has the lock is
  marked as interrupted, and its run is stopped. Between two runs of a chain there
  is nothing to stop, and then the mark does it.
* The lock starts an entry in the same step in which it hands itself over. Until
  then a tap can cancel or change it, from then on every tap is ``stale``.
"""

from __future__ import annotations

import asyncio
import itertools
import logging
from collections.abc import AsyncIterator, Coroutine
from contextlib import asynccontextmanager
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, NamedTuple

from bot.claude.types import InstanceOrigin, InstanceStatus, KillOutcome, RunResult
from bot.engine import fresh_start, lifecycle, live_state, pending
from bot.engine.branch_actions import branches_in_flight
from bot.engine.cmd_state import _channel_locks, _get_channel_lock
from bot.engine.pending import STEER_HEADER, PendingPrompt
from bot.engine.resolver import _resolver_in_flight
from bot.engine.turn_lock import CANCELLED, HELD, WAITING, Holder, TurnLock
from bot.platform.base import HUMAN_SOURCES, RequestContext
from bot.platform.formatting import queued_button_specs
from bot.platform.recording import only_now
from bot.store import event_log

log = logging.getLogger(__name__)

QUEUED_TEXT = "Queued, will run after the current task."
STILL_BUSY_TEXT = (
    "I stopped what was running, but the session has not let go of this thread yet. "
    "Your message goes as soon as it does."
)
NO_STEER_TEXT = "Steer isn't supported by the current provider."
# What a tap that comes too late is told, by what became of the message.
_TOO_LATE = {
    "started": "That message has started already, so nothing was done.",
    "cancelled": "That message was cancelled already.",
    "held": "Its words are being changed right now.",
    "changed": "That message was changed in the meantime. Look at it again.",
}
GONE_TEXT = "That message is not waiting any more. Nothing was done."

# How long a run that had to be cleared by force gets to let go of the thread.
_LET_GO_SECS = 2.0

_order = itertools.count(1)
_tasks: set[asyncio.Task] = set()


class Bot(NamedTuple):
    """The parts of the bot that a tap needs."""
    store: Any
    runner: Any
    messenger: Any


@dataclass
class Turn:
    """What a turn starts with once the thread is its own."""
    # False: it was cancelled while it waited, so there is nothing to do.
    runs: bool
    prompt: str
    # The prompt is exactly what was sent, with nothing of the bot around it.
    plain: bool = True


class Answer(NamedTuple):
    """What became of a tap on a waiting message."""
    done: bool
    # When not: "gone", "started", "cancelled" or "held" (what it is by now), or
    # "refused", with the reason for a person in ``why``.
    state: str = ""
    why: str = ""
    entry: PendingPrompt | None = None
    # What stops the run it waited for, when that takes a while.
    stopping: asyncio.Future | None = None


class Interrupt(NamedTuple):
    """Whether what runs in a thread may be interrupted."""
    allowed: bool
    why: str = ""                 # not allowed: the reason, for a person
    lost: tuple[str, ...] = ()    # allowed: what ends with it, a line each


def _in_background(work: Coroutine) -> None:
    task = asyncio.create_task(work)
    _tasks.add(task)
    task.add_done_callback(_done)


def _done(task: asyncio.Task) -> None:
    _tasks.discard(task)
    if not task.cancelled() and task.exception() is not None:
        log.error("Steering: a step in the background failed", exc_info=task.exception())


# --- Waiting ---------------------------------------------------------------


@asynccontextmanager
async def turn(
    ctx: RequestContext, prompt: str = "", *,
    callback_action: str | None = None,
    callback_instance_id: str | None = None,
    callback_source_msg_id: str | None = None,
) -> AsyncIterator[Turn]:
    """Wait for the thread and have it for the length of the block.

    When something else has it, the message gets an entry first, with no await
    since the look at the lock. ``callback_action`` makes it a button press
    instead of a prompt.
    """
    lock = _get_channel_lock(ctx.channel_id)
    entry = None
    if lock.locked():
        entry = _join(ctx, prompt, callback_action, callback_instance_id, callback_source_msg_id)
        if ctx.interrupt_now:
            _in_background(_make_room(Bot(ctx.store, ctx.runner, ctx.messenger), entry))
    await lock.acquire(entry)
    try:
        if lock.holder is not None:
            lock.holder.source = ctx.source
        yield await _begin(ctx, lock, entry, prompt)
    finally:
        lock.release()


def _join(ctx: RequestContext, prompt: str, callback_action: str | None,
          callback_instance_id: str | None, callback_source_msg_id: str | None) -> PendingPrompt:
    own = ctx.own
    if own is not None and own.prompt != prompt:
        own.fixed = True  # something else is in the prompt too
    entry = pending.register(
        channel_id=ctx.channel_id,
        session_id=ctx.session_id,
        prompt_text=prompt if callback_action is None else "",
        active_instance_id=ctx.runner.active_instance_for_session(ctx.session_id),
        own=own if callback_action is None else None,
        image_paths=list(ctx.pending_image_paths),
        platform=ctx.platform,
        repo_name=ctx.repo_name,
        user_id=ctx.user_id,
        user_name=ctx.user_name,
        is_owner=ctx.is_owner,
        callback_action=callback_action,
        callback_instance_id=callback_instance_id,
        callback_source_msg_id=callback_source_msg_id,
        source=ctx.source,
        continues=ctx.cut_off_id,
    )
    _in_background(_post_card(ctx, entry))
    return entry


async def _make_room(bot: Bot, entry: PendingPrompt) -> None:
    """For a message that was sent to interrupt. When it may not, it waits like any
    other, and the thread says why."""
    answer = await send_now(bot, entry.id)
    if answer.why:
        await bot.messenger.send_text(entry.channel_id, answer.why, silent=True)


async def _post_card(ctx: RequestContext, entry: PendingPrompt) -> None:
    """The "Queued" card in Discord. The message waits with or without it."""
    try:
        with only_now():
            msg_id = await ctx.messenger.send_text(
                ctx.channel_id, QUEUED_TEXT,
                buttons=queued_button_specs(entry.id, bool(ctx.runner.provider.supports_steer)),
                silent=True,
            )
    except Exception:
        log.warning("Could not post the queued card in %s", ctx.channel_id, exc_info=True)
        return
    if not msg_id:
        return
    entry.message_id = str(msg_id)
    if pending.get(entry.id) is entry and entry.state in (WAITING, HELD):
        pending.changed()
    else:  # it started or was cancelled while the card was on its way
        await drop_card(ctx.messenger, entry)


async def drop_card(messenger: Any, entry: PendingPrompt) -> None:
    card, entry.message_id = entry.message_id, ""
    if not card:
        return
    try:
        await messenger.delete_message(entry.channel_id, card)
    except Exception:
        log.debug("Could not delete the queued card in %s", entry.channel_id, exc_info=True)


async def _begin(ctx: RequestContext, lock: TurnLock, entry: PendingPrompt | None,
                 prompt: str) -> Turn:
    """The thread is ours: what to run, from the entry and not from what was sent."""
    if entry is not None:
        if entry.state == CANCELLED:
            return Turn(False, "")
        await drop_card(ctx.messenger, entry)
        pending.clear(entry.id)
        if ctx.catch_up is not None:
            ctx.catch_up()
        if entry.steered:
            ctx.by_person = True  # whoever wrote it, a person started it now
        if entry.callback_action is not None:
            return Turn(True, "")
        prompt, ctx.pending_image_paths = entry.prompt_text, list(entry.image_paths)
    parts = [STEER_HEADER] if entry is not None and entry.steered else []
    unheard, lock.unheard = lock.unheard, []
    for words, paths in unheard:
        parts.append(words)
        ctx.pending_image_paths = [*paths, *ctx.pending_image_paths]
    return Turn(True, "\n\n".join([*parts, prompt]), plain=not parts)


# --- What a tap does -------------------------------------------------------


def _waiting(entry_id: str, *states: str) -> tuple[PendingPrompt | None, Answer]:
    entry = pending.get(entry_id)
    if entry is None:
        return None, Answer(False, pending.how_it_ended(entry_id) or "gone")
    if entry.state not in states:
        return None, Answer(False, entry.state, entry=entry)
    return entry, Answer(True, entry=entry)


def too_late(answer: Answer) -> str:
    """Why a tap did nothing, for a person."""
    return answer.why or _TOO_LATE.get(answer.state, GONE_TEXT)


async def send_now(bot: Bot, entry_id: str) -> Answer:
    """Put a waiting message in front and stop what it waits for."""
    answer = put_first(bot, entry_id)
    if answer.stopping is not None:
        # Not cancelled along with one of the taps that wait for it.
        await asyncio.shield(answer.stopping)
    return answer


def put_first(bot: Bot, entry_id: str) -> Answer:
    """``send_now`` up to where something has to be waited for."""
    entry, answer = _waiting(entry_id, WAITING)
    if entry is None or entry.steered:
        return answer  # gone, or a second tap
    can = may_interrupt(bot, entry.channel_id, entry.session_id)
    if not can.allowed:
        return Answer(False, "refused", can.why, entry)
    entry.steered, entry.first = True, next(_order)
    lock = _get_channel_lock(entry.channel_id)
    holder = lock.holder
    if holder is not None:
        holder.interrupted = True
    pending.changed()
    if holder is None:
        return answer
    if holder.stopping is None:
        holder.stopping = asyncio.ensure_future(_stop(bot, entry, lock, holder))
    return answer._replace(stopping=holder.stopping)


async def cancel(bot: Bot, entry_id: str, *, actor: str = "owner") -> Answer:
    """Take a waiting message out of the line. What came with it is the caller's
    to clean up (``bot/discord/copies.py``)."""
    answer = take_back(entry_id, actor=actor)
    if answer.done and answer.entry is not None:
        await drop_card(bot.messenger, answer.entry)
    return answer


def take_back(entry_id: str, *, actor: str = "owner") -> Answer:
    """``cancel`` up to where something has to be waited for."""
    entry, answer = _waiting(entry_id, WAITING, HELD)
    if entry is None:
        return answer
    entry.state = CANCELLED
    pending.clear(entry.id)
    _get_channel_lock(entry.channel_id).poke()  # it may be all that was in line
    _log("cancelled", entry, "", actor)
    return answer


def _log(kind: str, entry: PendingPrompt, words: str, actor: str) -> None:
    """What became of words that are in the log as they were sent."""
    own = entry.own
    if own is None or not (own.post_ids or own.client_id):
        return  # a button, or the bot's own: there are no words to be wrong
    event_log.record(
        kind, entry.channel_id, words, actor=actor,
        source=entry.source if entry.source in HUMAN_SOURCES else "user_message",
        message_id=own.post_ids[0] if own.post_ids else None,
        data={"client_id": own.client_id} if own.client_id else {})


def can_change(entry: PendingPrompt) -> bool:
    """Only what the owner said, and only when it can be taken out of the prompt."""
    return entry.is_owner and entry.own is not None and not entry.own.fixed


def hold(entry_id: str, revision: int) -> Answer:
    """Keep a waiting message back while its words are being changed. It keeps its
    place, and others go by when its turn comes first."""
    entry, answer = _waiting(entry_id, WAITING)
    if entry is None:
        return answer
    if entry.revision != revision:
        return Answer(False, "changed", entry=entry)
    if not can_change(entry):
        return Answer(False, "refused", "Only your own words can be changed.", entry)
    entry.state = HELD
    pending.changed()
    return answer


def change(entry_id: str, words: str | None, tweets: str = "") -> Answer:
    """End a ``hold``: with these words, or with the old ones for None. ``tweets``
    is what the links in the new words stand for."""
    entry, answer = _waiting(entry_id, HELD)
    if entry is None:
        return answer
    if words is not None and entry.own is not None:
        own = entry.own
        # The tweets of the old words are first in ``before`` or behind a note on a
        # merge. The new ones take their place.
        rest = own.before.replace(own.tweets, "", 1) if own.tweets else own.before
        own.before, own.tweets = tweets + rest, tweets
        if not own.words and own.after and not own.after.startswith("\n"):
            own.after = f"\n\n{own.after}"  # there were only files until now
        own.words, own.marked = words, ""
        entry.prompt_text = own.prompt
        entry.source = "user_message"  # a suggested reply with other words is theirs
        entry.revision += 1
        _log("changed", entry, words, "owner")
    entry.state = WAITING
    pending.changed()
    _get_channel_lock(entry.channel_id).poke()
    return answer


# --- What runs, and stopping it --------------------------------------------


def runs_in(bot: Bot, thread_id: str, session_id: str | None) -> list[str]:
    """The runs that have this thread, by thread first: a judge, a plan check and
    a build can each have a session of their own."""
    runner, thread_id = bot.runner, str(thread_id)
    tracked = runner.tracked_ids
    found = [e.instance_id for e in live_state.snapshot(runner) if e.thread_id == thread_id]
    for more in (runner.active_instance_for_channel(thread_id),
                 runner.active_instance_for_session(session_id)):
        if more and more not in found:
            found.append(more)
    return [i for i in found if i in tracked and _origin(bot, i) not in lifecycle.BESIDE_THE_LOCK]


def _origin(bot: Bot, instance_id: str) -> InstanceOrigin | None:
    inst = bot.store.get_instance(instance_id)
    return inst.origin if inst else None


def may_interrupt(bot: Bot, thread_id: str, session_id: str | None) -> Interrupt:
    """Whether a message may stop what this thread is doing, and what that breaks.

    A release and a merge are not stopped halfway: they change what is shared,
    and half of one is worse than a message that waits.
    """
    if not bot.runner.provider.supports_steer:
        return Interrupt(False, NO_STEER_TEXT)
    store, thread_id = bot.store, str(thread_id)
    runs = [inst for inst in map(store.get_instance, runs_in(bot, thread_id, session_id)) if inst]
    sessions = {s for s in (session_id, *(i.session_id for i in runs)) if s}
    steps = next(filter(None, map(store.get_autopilot_chain, sessions)), None)
    step = steps[0] if steps else ""
    origins = {inst.origin for inst in runs}

    if step == "release" or origins & {InstanceOrigin.RELEASE, InstanceOrigin.DONE}:
        return Interrupt(False, "It is finishing up and may be making a release. "
                                "That is not stopped halfway, so your message waits until it is done.")
    if step == "merge" or _merges(bot, thread_id, sessions):
        return Interrupt(False, "It is merging. That is not stopped halfway, "
                                "so your message waits until it is done.")
    lost = []
    if steps:
        name, _ = store.get_chain_kwargs(next(s for s in sessions if store.get_autopilot_chain(s)))
        lost.append(f"{name} ends at {step.replace('_', ' ')} and does not go on by itself.")
    if any(thread_id in inst.spawn_dispatched_thread_ids and not inst.spawn_wave_released
           for inst in store.list_instances(all_=True)):
        lost.append("Another session waits for this one, and gets what it does after your message instead.")
    lock = _channel_locks.get(thread_id)
    if lock is not None and lock.holder is not None and lock.holder.source == "wake":
        lost.append("The check it is doing now is not done again.")
    return Interrupt(True, lost=tuple(lost))


def _merges(bot: Bot, thread_id: str, sessions: set[str]) -> bool:
    waiting = bot.store.get_pending_merge_by_channel(thread_id)
    if waiting and _resolver_in_flight(bot, waiting[0]):
        return True
    in_flight = branches_in_flight()
    now = fresh_start.current(bot.store)
    return bool(in_flight) and any(
        now(inst.session_id) in sessions and (inst.repo_name or "", inst.branch or "") in in_flight
        for inst in bot.store.list_instances(all_=True))


async def _stop(bot: Bot, entry: PendingPrompt, lock: TurnLock, holder: Holder) -> None:
    """Stop what has the thread. Always as a steer: it is what keeps the run from
    being started again on the other account, and its card quiet."""
    if lock.holder is not holder:
        return  # it ended by itself, and what has the thread now is not to blame
    forced = False
    for instance_id in runs_in(bot, entry.channel_id, entry.session_id):
        try:
            outcome = await bot.runner.kill_and_wait(instance_id, reason="steer")
        except Exception:
            log.exception("Steering: could not stop %s", instance_id)
            continue
        if outcome == KillOutcome.FORCE_CLEARED:
            forced = True
            # Its own ending never ran, so nobody else writes this down.
            stuck = bot.store.get_instance(instance_id)
            if stuck and stuck.status == InstanceStatus.RUNNING:
                stuck.status = InstanceStatus.KILLED
                stuck.finished_at = datetime.now(timezone.utc).isoformat()
                bot.store.update_instance(stuck, critical=True)
    if not forced:
        return
    ends = asyncio.get_running_loop().time() + _LET_GO_SECS
    while lock.holder is holder and asyncio.get_running_loop().time() < ends:
        await asyncio.sleep(0.05)
    if lock.holder is holder:
        await bot.messenger.send_text(entry.channel_id, STILL_BUSY_TEXT, silent=True)


# --- The turn that makes room ----------------------------------------------


def keep_unheard(ctx: RequestContext, inst: Any, prompt: str, result: RunResult) -> None:
    """Keep what a person said to a turn that was interrupted before the session
    heard it. The message that interrupts takes it along, so nothing is lost."""
    if (result.killed_intentionally and result.kill_reason == "steer"
            and not inst.live_session_id and ctx.source in HUMAN_SOURCES | {"replay"}):
        words = prompt.removeprefix(STEER_HEADER).lstrip("\n")
        _get_channel_lock(ctx.channel_id).unheard.append((words, list(ctx.pending_image_paths)))
