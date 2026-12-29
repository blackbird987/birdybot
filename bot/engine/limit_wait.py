"""A chain that waits for a usage limit.

A limit is no end of a chain: nothing is wrong with the work, there was only no
room for it. The steps that are left are stored already, the one it stopped at
included, so the chain is only paused there. ``store.chain_waiting_for`` tells
whose planned retry it waits for. When that comes due, ``bot/chain_again.py`` runs
the step itself again through the chain runner, which reads the answer and goes
on with the rest. The bare prompt is never run again for a chain: nobody would
read what a review or a final check came back with.

A signed-out or disabled account plans the same retry, so it waits the same way,
and no text here says "usage limit" where it can be either.

A planned retry that ends without a run leaves the chain paused as well, with
another reason (``LIMIT_OVER``) and a Continue button in the thread.
See ``docs/design/drain-queue.md``.
"""

from __future__ import annotations

import logging

from bot.claude.types import (
    CHAIN_ONLY_ORIGINS, LIMIT_CANCELLED, LIMIT_FAILED, LIMIT_MAX, LIMIT_WAIT, Instance,
    InstanceOrigin,
)
from bot.engine import waiting
from bot.engine.step_spawn import _notify_user
from bot.platform.base import ButtonSpec, RequestContext
from bot.textutil import parse_iso_utc

log = logging.getLogger(__name__)

_WHY = {
    LIMIT_CANCELLED: "The automatic retry was cancelled.",
    LIMIT_MAX: "No account could take it at the last automatic retry either.",
    LIMIT_FAILED: "The automatic retry did not work.",
}


async def hold(
    ctx: RequestContext, session_id: str | None, step: str, result: Instance | None,
) -> bool:
    """Did a limit stop this step? Then the chain waits at it, with its steps kept.

    Asked wherever the runner asks for a restart (``_cut_off_here``), so before
    anything reads the run as an answer or as a failure. With a retry planned it
    is silent: the limit card already says when it goes on.
    """
    if result is None or not session_id or not result.stopped_by_limit:
        return False
    store = ctx.store
    planned = bool(result.cooldown_retry_at)
    log.info("Chain on %s waits at %s for %s", session_id[:12], step,
             f"the retry of {result.id}" if planned else "the owner, no retry is left")
    store.set_autopilot_chain_status(
        session_id, "paused", reason=LIMIT_WAIT if planned else LIMIT_MAX,
        stopped_run=result.id, tries=result.cooldown_retries)
    if not store.chain_stopped_at(result.id):
        # Somebody ended the chain while this step ran. Its retry goes with it.
        result.cooldown_retry_at = None
        result.cooldown_channel_id = None
    store.update_instance(result, critical=True)
    waiting.notify_changed()
    if not planned:
        await _say_and_ping(ctx, session_id)
    return True


def park(store, session_id: str, reason: str) -> None:
    """The planned retry ends without a run: the chain waits for the owner instead."""
    meta = store.get_autopilot_chain_meta(session_id) or {}
    run = store.get_instance(meta.get("stopped_run") or "")
    if run is not None:
        run.cooldown_retry_at = None
        run.cooldown_channel_id = None
        store.update_instance(run)
    store.set_autopilot_chain_status(
        session_id, "paused", reason=reason, stopped_run=meta.get("stopped_run"))
    store.save()
    waiting.notify_changed()


async def give_up(ctx: RequestContext, session_id: str, reason: str) -> None:
    """``park``, and say so in the thread. Never leaves a silent chain."""
    park(ctx.store, session_id, reason)
    await _say_and_ping(ctx, session_id)


def where(store, session_id: str) -> str:
    """"Autopilot waits at review code." for a chain that stands still."""
    steps = store.get_autopilot_chain(session_id) or ["its step"]
    label, _ = store.get_chain_kwargs(session_id)
    return f"{label} waits at {steps[0].replace('_', ' ')}."


async def tell(messenger, store, channel_id: str, session_id: str) -> None:
    """Say where the chain waits, with the button that lets it go on."""
    meta = store.get_autopilot_chain_meta(session_id) or {}
    run_id = meta.get("stopped_run") or meta.get("source")
    text = " ".join(filter(None, (
        where(store, session_id), _WHY.get(meta.get("reason") or ""),
        "Its steps are kept: tap Continue to run this step again.")))
    try:
        await messenger.send_text(
            channel_id, text,
            [[ButtonSpec("Continue Autopilot", f"continue_autopilot:{run_id}")]] if run_id else None,
            silent=True)
    except Exception:
        # It is in the "Needs you" list all the same.
        log.exception("Could not say in %s that its chain waits", channel_id)


async def _say_and_ping(ctx: RequestContext, session_id: str) -> None:
    await tell(ctx.messenger, ctx.store, ctx.channel_id, session_id)
    await _notify_user(ctx, f"{where(ctx.store, session_id)} Read the message above.")


def take_up(ctx: RequestContext, session_id: str, *, by_hand: bool = False) -> Instance | None:
    """The step the chain waits at runs again, now. Returns the run it carries on.

    The chain says "running" before the planned retry goes, and both are saved at
    once: a crash right after this is an ordinary restart for the chain. By hand it
    gets its automatic tries back, or the next limit would be the end at once.
    """
    store = ctx.store
    meta = store.get_autopilot_chain_meta(session_id) or {}
    run = store.get_instance(meta.get("stopped_run") or "")
    tries = 0 if by_hand else int(meta.get("tries") or 0)
    store.set_autopilot_chain_status(
        session_id, "running", stopped_run=run.id if run else None, tries=tries)
    if run is not None:
        run.cooldown_retry_at = None
        run.cooldown_channel_id = None
        store.update_instance(run)
    store.save()
    waiting.notify_changed()
    ctx.cut_off_id = run.id if run else None
    ctx.cut_off_told = False
    ctx.step_tries = tries
    return run


def stopped_meanwhile(store, session_id: str, thread_id: str | None) -> bool:
    """Boot only: did a limit stop the step just before the bot itself stopped?

    Then the run has its planned retry and the chain still says "running". It
    waits for that retry like any other. Going on now would leave the retry
    behind, to run its bare prompt later.
    """
    meta = store.get_autopilot_chain_meta(session_id) or {}
    began = parse_iso_utc(meta.get("updated_at"))
    if meta.get("status") != "running" or began is None:
        return False
    for inst in store.list_instances(all_=True):  # newest first
        created = parse_iso_utc(inst.created_at)
        if created is None or created < began:
            break
        if (inst.cooldown_retry_at and inst.origin != InstanceOrigin.DIRECT
                and (inst.session_id == session_id
                     or (thread_id and inst.channel_id == str(thread_id)))):
            store.set_autopilot_chain_status(
                session_id, "paused", reason=LIMIT_WAIT, stopped_run=inst.id,
                tries=inst.cooldown_retries)
            store.save()
            log.info("Chain on %s waits for the retry of %s", session_id[:12], inst.id)
            return True
    return False


def drop_orphan(store, inst: Instance) -> bool:
    """A planned retry of a run that only a chain can read, with no chain left
    that waits for it: it is dropped and never run as a bare prompt."""
    if inst.origin not in CHAIN_ONLY_ORIGINS or store.chain_waiting_for(inst.id):
        return False
    log.info("No chain waits for %s any more, so its planned retry is dropped", inst.id)
    inst.cooldown_retry_at = None
    inst.cooldown_channel_id = None
    store.update_instance(inst)
    return True
