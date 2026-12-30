#!/usr/bin/env python3
"""The first card of a run cannot be posted.

A run posts a card in its thread before the CLI starts. One failed call to Discord
there used to leave a run that said it was working for ever, with nothing behind
it: the turn's own ``try`` begins later. Now a fault of Discord or the network
costs the card and nothing else, and any other error ends the run as failed.

    python scripts/test_first_post.py
"""

from __future__ import annotations

import _bootstrap  # noqa: F401  -- relaunches under .venv if deps are missing

import asyncio
import logging
import sqlite3
import sys
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import aiohttp  # noqa: E402
import discord  # noqa: E402
from _cut_off_world import World, check, run_cases  # noqa: E402

from bot.claude.types import InstanceOrigin, InstanceStatus, InstanceType  # noqa: E402
from bot.discord.adapter import DiscordMessenger  # noqa: E402
from bot.engine import instance_cmds, lifecycle, live_state, step_spawn  # noqa: E402
from bot.platform.base import MessageHandle  # noqa: E402
from bot.platform.recording import RecordingMessenger  # noqa: E402
from bot.store import event_log  # noqa: E402

CASES: list = []
HTTP_500 = discord.DiscordServerError(SimpleNamespace(status=500, reason="down"), "no")
FAULTS = [HTTP_500, aiohttp.ServerDisconnectedError(), ConnectionResetError("gone"), asyncio.TimeoutError()]


def case(fn):
    CASES.append(fn)
    return fn


def discord_that_raises(exc: BaseException, *, on: str = "send") -> SimpleNamespace:
    async def send(**_kw):
        raise exc

    async def fetch_channel(_cid):
        raise exc
    channel = SimpleNamespace(id=100, send=send) if on == "send" else None
    return SimpleNamespace(get_channel=lambda _cid: channel, fetch_channel=fetch_channel,
                           _buttons_hidden=lambda _cid: False)


@case
async def discord_faults_give_an_empty_handle(w: World) -> None:
    event_log.start(w.dir / "events.db")
    try:
        for exc in FAULTS:
            for on in ("send", "fetch"):
                inner = DiscordMessenger(discord_that_raises(exc, on=on))
                handle = await RecordingMessenger(inner).send_thinking("100", "at work")
                name = f"{type(exc).__name__} on {on}"
                check(f"{name}: an empty handle", not handle.get("message_id"), handle)
                check(f"{name}: an edit of it says that nothing was edited",
                      await inner.edit_thinking(handle, "done") is False)
        raised = None
        try:
            await DiscordMessenger(discord_that_raises(KeyError("bug"))).send_thinking("100", "x")
        except KeyError as exc:
            raised = exc
        check("a mistake of our own is not hidden", raised is not None)
    finally:
        event_log.stop()
    with sqlite3.connect(w.dir / "events.db") as db:
        rows = db.execute("select data from events where kind = 'progress'").fetchall()
    check("each one is in the event log as not delivered",
          len(rows) == 2 * len(FAULTS) and all('"delivered":false' in r[0].replace(" ", "") for r in rows),
          rows[:2])


def nothing_at_work(w: World) -> None:
    check("no run is left marked as working",
          not [i.id for i in w.store.list_instances(all_=True)
               if i.status in (InstanceStatus.RUNNING, InstanceStatus.QUEUED)])
    check("nor in the live state", not live_state.snapshot(w.runner), live_state.snapshot(w.runner))
    check("the bot is idle", not w.runner.is_busy)


@case
async def a_typed_message_goes_on_without_a_card(w: World) -> None:
    async def nothing(*_a, **_kw):
        return MessageHandle(platform="discord")
    w.messenger.send_thinking = nothing

    async def edit(handle, *_a, **_kw):
        return bool(handle.get("message_id"))
    w.messenger.edit_thinking = edit
    w.cli([["say", "The answer."]])
    w.say("100", "a question")
    await w.idle()
    check("the answer arrives", w.messenger.says("The answer."))
    check("the run is finished", w.runs()[-1].status == InstanceStatus.COMPLETED)
    nothing_at_work(w)


async def raises(*_a, **_kw):
    raise RuntimeError("no first post")


async def refused(what) -> None:
    try:
        await what
    except RuntimeError as exc:
        check("the error is raised, not swallowed", str(exc) == "no first post", exc)
    else:
        check("the error is raised, not swallowed", False)


def failed(w: World) -> None:
    run = w.runs()[-1]
    check("the run is failed, with the reason",
          run.status == InstanceStatus.FAILED and "no first post" in (run.error or "")
          and run.finished_at, (run.status, run.error))
    w.store.save()
    kept = w._open_store().get_instance(run.id)
    check("and stored that way", kept.status == InstanceStatus.FAILED)
    nothing_at_work(w)


@case
async def any_other_error_ends_the_run(w: World) -> None:
    w.cli([["say", "one"]])
    w.say("100", "first")
    await w.idle()
    done = w.runs()[-1]
    done.branch, done.worktree_path = "b", str(w.repo)
    w.store.update_instance(done)
    w.messenger.send_thinking = raises
    from bot.engine import commands
    ctx = w.bot.ctx("100")
    await refused(commands.on_text(ctx, "second"))
    failed(w)
    cfg = step_spawn.SpawnConfig(
        instance_type=InstanceType.TASK, prompt="p", mode="explore",
        origin=InstanceOrigin.REVIEW_CODE, status_text="Reviewing...")
    await refused(step_spawn.spawn_from(ctx, done.id, cfg))
    failed(w)
    await refused(step_spawn.spawn_resolver_detached(ctx, done.id, "p"))
    failed(w)
    await refused(instance_cmds.on_retry(ctx, done.id))
    failed(w)


@case
async def an_error_after_the_card_ends_the_run_too(w: World) -> None:
    from bot.engine.directives import choices
    real = choices.close_offer
    choices.close_offer = raises
    try:
        from bot.engine import commands
        await refused(commands.on_text(w.bot.ctx("100"), "hello"))
        failed(w)
        check("its card says so", w.messenger.says("failed"), w.messenger.shown)
        inst = w.store.create_instance(instance_type=InstanceType.TASK, prompt="p", mode="explore")
        ctx = w.bot.ctx("100")
        await refused(lifecycle.run_instance(ctx, inst, await lifecycle.first_card(ctx, inst, "x")))
        failed(w)
    finally:
        choices.close_offer = real


if __name__ == "__main__":
    logging.disable(logging.CRITICAL)
    sys.exit(run_cases(CASES, sys.argv[1:]))
