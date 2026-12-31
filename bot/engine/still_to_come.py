"""What of a session is still to come, although its last answer is there.

A session that ends its first answer with a chain, a timer or a watch has a run
that says "completed" while the work itself has not begun. The spawn wave
(``bot/discord/orchestrator.py``) asks here before it calls such a child done.

Read from where each thing lives and never stored, so it cannot get out of step
with it. ``bot/app_server/capture.py`` and ``resting.py`` answer a near question
for the app, from a copy that is taken on the loop. They stay apart from this and
have to give the same answer. See ``docs/design/spawn-wave-join.md``.
"""

from __future__ import annotations

import json
import logging
from datetime import datetime, timezone
from pathlib import Path
from typing import NamedTuple

from bot import config, reboot_requests, replay_queue
from bot.claude.types import CHAIN_ONLY_ORIGINS, InstanceStatus
from bot.engine import peer_questions, usage_brake, waiting, watches
from bot.engine.cmd_state import _channel_locks
from bot.engine.directives.chain import _chain_drainers, _pending_chains
from bot.engine.lifecycle import cooldown_retry_rank
from bot.textutil import parse_iso_utc

log = logging.getLogger(__name__)


class Coming(NamedTuple):
    """One thing that a session still has ahead of it."""
    label: str                    # for a person: "Chain (ship) at verify"
    at: datetime | None = None    # when it goes on, where that is known
    owner: bool = False           # nothing but the owner ends this wait
    # It waits for room, a usage limit or the weekly brake. How long that takes
    # says nothing about the child, so a wave's clocks stand still.
    holds: bool = False
    # It goes on by itself at a time that is known, or is at work now.
    live: bool = False

    @property
    def words(self) -> str:
        if self.at is None or self.at <= datetime.now(timezone.utc):
            return self.label
        return f"{self.label} (until {self.at:%d %b %H:%M} UTC)"


def at_work(thread_id: str, session_id: str | None) -> bool:
    """Is a turn or a chain of this thread in hand in this process right now?

    A chain has no process between two of its steps. Asked from memory, because
    a stored "running" outlives the process that wrote it.
    """
    lock = _channel_locks.get(str(thread_id))
    return session_id in _chain_drainers or (lock is not None and lock.locked())


def waits_for_restart(runner, session_id: str | None) -> bool:
    """Did a chain that is stored as running stop here for the restart of the bot?

    A bot that is on its way to a restart starts no further step, lets go of the
    chain and leaves it stored as "running", and the next one goes on with it
    (``cut_off.goes_on``). So only while the restart is on: a "running" that a
    crash or a restart that was called off left behind is nobody's. A restart
    that is merely put off stops no chain and says nothing here.

    Asked at every look and never stored. The app asks it as well (``capture.py``).
    """
    return runner is not None and runner.is_draining and not _in_hand(session_id)


def _in_hand(session_id: str | None) -> bool:
    # While a chain is put together it is neither queued nor stored: the drainer
    # is the only one that knows of it.
    return session_id in _pending_chains or session_id in _chain_drainers


def of_session(store, runner, thread_id: str, session_id: str | None) -> list[Coming]:
    """Everything this thread's session still has ahead of it, the most telling first."""
    thread_id = str(thread_id)
    return [
        *_chain(store, runner, session_id),
        *_planned_retries(store, thread_id),
        *_queued(thread_id),
        *_restart(runner, thread_id),
        *_watches(store, thread_id),
        *_timers(store, thread_id),
        *_question(store, thread_id),
    ]


def _chain(store, runner, session_id: str | None) -> list[Coming]:
    if not session_id:
        return []
    in_hand = _in_hand(session_id)
    steps = store.get_autopilot_chain(session_id)
    meta = store.get_autopilot_chain_meta(session_id) or {}
    name, _ = store.get_chain_kwargs(session_id)
    where = f"{name} at {steps[0].replace('_', ' ')}" if steps else ""
    if steps and meta.get("status") == "running":
        return [Coming(where, live=in_hand or waits_for_restart(runner, session_id))]
    if in_hand:
        # Also the moment after the last step, until the runner lets go of it.
        return [Coming("its chain, which is starting or just ending", live=True)]
    if not steps:
        return []
    if store.waits_for_limit(session_id):
        run = store.get_instance(meta["stopped_run"])
        return [Coming(f"{where}, waiting for a usage limit",
                       at=parse_iso_utc(run.cooldown_retry_at), holds=True)]
    reason = meta.get("reason") or ""
    # In the owner's own list this one says "your answer".
    why = ("needs the owner's answer" if reason == "needs_input"
           else waiting.CHAIN_REASONS.get(reason, "it is paused"))
    return [Coming(f"{where} ({why})", owner=True)]


def _planned_retries(store, thread_id: str) -> list[Coming]:
    """Runs of this thread that a usage limit stopped and that start again by
    themselves. By thread: one that never started has no session.

    Leaves out what the retry loop would drop: a nudge, a plan check without its
    chain, and a run that its session has finished another one after. One that a
    chain waits for is told there.
    """
    runs = store.list_instances(all_=True)
    coming = []
    for run in runs:
        if not run.cooldown_retry_at or str(run.cooldown_channel_id) != thread_id:
            continue
        if store.chain_waiting_for(run.id) or run.origin in CHAIN_ONLY_ORIGINS:
            continue
        if cooldown_retry_rank(run) is None or any(
            run.session_id and later.session_id == run.session_id
            and later.status == InstanceStatus.COMPLETED
            and (later.created_at or "") > (run.created_at or "") for later in runs
        ):
            continue
        coming.append(Coming("its last run, waiting for a usage limit",
                             at=parse_iso_utc(run.cooldown_retry_at), holds=True))
    return coming


def _queued(thread_id: str) -> list[Coming]:
    """Turns in the queue file. What the weekly brake decides on is the state
    "held" of a child, and not repeated here."""
    try:
        entries = [e for e in replay_queue.read_queue()
                   if str(e.get("channel_id")) == thread_id
                   and not replay_queue.waits_for_brake(e)]
    except OSError:
        log.exception("Usage queue: could not read what waits for %s", thread_id)
        return []
    coming = []
    for entry in entries:
        at = parse_iso_utc(entry.get("run_at"))
        if entry.get("status") == "awaiting_choice":
            coming.append(Coming("a message with a choice still to make", owner=True))
        elif replay_queue.is_drain(entry):
            coming.append(Coming("a turn that goes on after the restart of the bot", live=True))
        else:
            coming.append(Coming("a turn, waiting for a usage limit", at=at, holds=True))
    # One that goes on by itself says more than one that asks.
    return sorted(coming, key=lambda c: c.owner)


def _restart(runner, thread_id: str) -> list[Coming]:
    """A restart of the bot that this session asked for, with work to do after it.

    Queued on the runner, put off until the others are done, or on its way: the
    note of a restart stays until its resume went out.
    """
    asked = [reboot_requests.put_off(), _read(config.REBOOT_MSG_FILE)]
    if runner is not None:
        asked += runner.pending_reboots()
    if any(reboot_requests.wants_work_after(request, thread_id) for request in asked):
        return [Coming("its work after the restart of the bot that it asked for", live=True)]
    return []


def _read(path: Path) -> dict:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _watches(store, thread_id: str) -> list[Coming]:
    now = datetime.now(timezone.utc)
    coming = []
    for watch in store.list_watches():
        if str(watch.channel_id) != thread_id:
            continue
        ends = parse_iso_utc(watch.timeout_at)
        coming.append(Coming(
            f"it watches {watches.label_of(watch)}", owner=watch.asks_owner,
            live=not watch.asks_owner and (ends is None or ends > now)))
    return sorted(coming, key=lambda c: c.owner)


def _timers(store, thread_id: str) -> list[Coming]:
    now = datetime.now(timezone.utc)
    coming = []
    for wake in store.one_shot_wakes(thread_id):
        if wake.id in store.firing_wakes:
            # This is its turn. The row only goes once that is over.
            continue
        at = parse_iso_utc(wake.next_run_at)
        due = at is None or at <= now
        braked = due and not wake.owner_started and usage_brake.holding_now(store).holding
        owner = wake.asks_owner and not wake.owner_started
        coming.append(Coming(
            "its timer" + (f" for {wake.reason}" if wake.reason else ""), at=at,
            owner=owner, holds=braked, live=not due and not owner))
    return sorted(coming, key=lambda c: c.owner)


def _question(store, thread_id: str) -> list[Coming]:
    if not peer_questions.open_on_thread(store, thread_id):
        return []
    return [Coming("its question to the other machine", owner=True)]
