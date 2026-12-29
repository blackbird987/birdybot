"""Run the step again that a chain stands at.

After a restart (``boot_recovery``) and after a usage limit (the retry loop in
``app.py``) it comes to the same: the step was stopped from outside, nobody read
an answer of it, and the steps after it are still stored. So the step runs again
from its beginning through the chain runner, in its own session, branch and
folder, and carries the stopped run on (``bot/engine/cut_off.py``). The runner
reads what it comes back with and goes on, also when it was the last step.
"""

from __future__ import annotations

import logging

from bot.claude.types import LIMIT_FAILED, Instance, InstanceStatus
from bot.engine import cut_off, limit_wait
from bot.platform.base import RequestContext

log = logging.getLogger(__name__)


def step_source(store, session_id: str) -> Instance | None:
    """The run this chain's step was started from. Later steps copy its branch
    and folder.

    The chain names it. Only one that was stored before it did falls back to the
    newest finished run of the session. That can be a message the owner typed in
    between, which has neither, and then every later step would run in the main
    checkout.
    """
    meta = store.get_autopilot_chain_meta(session_id) or {}
    named = store.get_instance(meta.get("source") or "")
    if named is not None:
        return named
    for inst in store.list_instances(all_=True):  # newest first
        if inst.session_id == session_id and inst.status == InstanceStatus.COMPLETED:
            return inst
    return None


def step_ctx(bot, thread_id: str, info, session_id: str, source: Instance) -> RequestContext:
    ctx = bot._ctx(thread_id, session_id=session_id, thread_info=info)
    # Whoever started it. Without this a chain that goes on mentions nobody when
    # it stops or finishes, and the owner would miss the news.
    ctx.user_id = source.user_id
    if info is not None:
        bot._forums.attach_session_callbacks(ctx, info, thread_id)
    return ctx


async def run_step_again(
    bot, ctx: RequestContext, session_id: str, source: Instance, run: Instance | None, *,
    dashboard: bool = True,
) -> bool:
    """Run the chain on from the step it stands at. False when an error ended it.

    The caller holds the thread's lock and has seen that the chain still stands
    there. ``run`` is the run that was stopped at this step, if there is one. The
    first stored step runs too, unlike in ``resume_autopilot_chain``: it never
    came through.
    """
    from bot.engine import chain_runner
    store = ctx.store
    if run is not None and run.cut_off in ("", "waiting"):
        ctx.cut_off_id = run.id
    ctx.step_tries = int((store.get_autopilot_chain_meta(session_id) or {}).get("tries") or 0)
    label, silent_close = store.get_chain_kwargs(session_id)
    try:
        await chain_runner._run_autopilot_chain(
            ctx, source.id, None, store.get_autopilot_chain(session_id), session_id,
            silent_close=silent_close, chain_label=label,
        )
        return True
    except Exception:
        log.exception("Failed to go on with the chain of session %s", session_id)
        return False
    finally:
        if run is not None and session_id not in cut_off.running_chains(store):
            cut_off.settle_released(store, run.id)
        await bot._after_turn(ctx, ctx.channel_id, dashboard=dashboard)


async def retry_failed(bot, store, inst: Instance) -> None:
    """A planned retry that cannot run at all goes, so it is not tried for ever.

    A chain that waits for it waits for the owner from here on.
    """
    session_id = store.chain_waiting_for(inst.id)
    channel_id = inst.cooldown_channel_id or inst.channel_id
    inst.cooldown_retry_at = None
    inst.cooldown_channel_id = None
    store.update_instance(inst)
    if session_id is None:
        return
    if bot is None or not channel_id:
        limit_wait.park(store, session_id, LIMIT_FAILED)
        return
    await limit_wait.give_up(
        step_ctx(bot, channel_id, None, session_id, inst), session_id, LIMIT_FAILED)


async def after_limit(bot, store, inst: Instance, channel_id: str) -> None:
    """The planned retry of the run a chain waits for came due. Lock held.

    A chain that cannot go on here stays paused, and its thread says so.
    """
    session_id = store.chain_waiting_for(inst.id)
    found = bot._forums.thread_to_project(channel_id)
    info = found[1] if found else None
    source = step_source(store, session_id)
    ctx = step_ctx(bot, channel_id, info, session_id, source or inst)
    if source is None:
        log.warning("Chain on %s has no run to go on from", session_id)
        await limit_wait.give_up(ctx, session_id, LIMIT_FAILED)
        return
    label, _ = store.get_chain_kwargs(session_id)
    step = store.get_autopilot_chain(session_id)[0]
    log.info("Chain on %s goes on at %s after the limit that stopped %s",
             session_id, step, inst.id)
    run = limit_wait.take_up(ctx, session_id)
    try:
        await ctx.messenger.send_text(
            channel_id, f"The wait is over. {label} goes on at {step.replace('_', ' ')}.",
            silent=True)
    except Exception:
        log.debug("Could not say in %s that its chain goes on", channel_id, exc_info=True)
    if not await run_step_again(bot, ctx, session_id, source, run) and (
            session_id in cut_off.running_chains(store)):
        await limit_wait.give_up(ctx, session_id, LIMIT_FAILED)
