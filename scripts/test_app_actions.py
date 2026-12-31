"""Regression test for what the owner taps in the own app (docs/design/app-server.md).

A held start, a wait, a run that failed, a paused chain, a parent, closing, a
second session, a key, a deploy, an update, another machine's question, and the
question about a likely key. Pinned for each: it is offered only while it can be
done, what changed meanwhile is ``stale`` and nothing is done to it, the same id
twice does it once, of a tap in Discord and one here only one wins, and nothing
anybody wrote is in the bot's log. A nudge is never touched by any of it.

The real inbox, store, vault, queue file and event log run here. What Discord, a
session, a deploy and an update would do is a stand-in. Nothing is pushed, run
or restarted, and every key is fake.

Run: python scripts/test_app_actions.py
Exit 0 = all pass, exit 1 = failures.
"""

from __future__ import annotations

import _bootstrap  # noqa: F401

import asyncio
import logging
import shutil
import sys
import time
import traceback
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import test_app_inbox as base  # the stand-ins; its folder and its fake vault too
from test_app_inbox import (
    OTHER, OWNER_ID, SEEN, T, TAKEN, TMP, UNSURE, WORDS, built, check, handled, new_bot, new_id,
    patched, ran, refused, running, settle, tracks,
)

from bot import auto_update, config, replay_queue, vault
from bot.app_server import offers
from bot.app_server.inbox import HELD, SENT
from bot.claude.types import InstanceOrigin, InstanceStatus, Watch
from bot.discord import deploy_flow, orchestrator, peer_turns, secret_door, taps
from bot.discord.app_inbox import AppInbox
from bot.engine import cmd_state, fresh_start, live_state, missed, notices, peer_questions, recap
from bot.store.records import DeployState

config.USAGE_QUEUE_FILE = TMP / "queue.json"
FAILS = base.FAILS
UNSURE_TOO = UNSURE.swapcase()  # one that no test has called "not a secret" yet


def at(hours: float) -> str:
    return (datetime.now(UTC) + timedelta(hours=hours)).isoformat()


def bot_with(**kw):  # noqa: ANN003, ANN201
    """The bot of ``test_app_inbox``, that also keeps what would have been a turn."""
    bot = new_bot(**kw)
    bot._usage_gate_bypass, bot.replayed, bot.retired = {}, [], []
    bot._runner.is_draining = bot._runner.is_stopping = bot._runner.is_soft_draining = bot._runner.is_busy = False

    async def replay(channel_id: str, prompt: str, **more: object) -> None:
        bot.replayed.append((channel_id, prompt, more))

    async def retire(entry: dict, content: str = "") -> None:
        bot.retired.append((entry["qid"], content))

    async def after_turn(_ctx: object, channel_id: str, **_how: object) -> None:
        bot.calls.append(("_after_turn", channel_id))

    bot._replay_to_thread, bot._retire_gate_message, bot._after_turn = replay, retire, after_turn
    bot._offer_usage_limit_choice_for_callback = AsyncMock(return_value=False)
    bot._stamp_brake_time = MagicMock(return_value=None)
    config.USAGE_QUEUE_FILE.unlink(missing_ok=True)
    return bot


def queued(qid: str, *, thread: str = T, **fields: object) -> None:
    replay_queue.write_queue([*replay_queue.read_queue(), {
        "qid": qid, "channel_id": thread, "prompt": f"{WORDS}: carry on", "type": "text", "status": "awaiting_choice",
        "source": "text", "repo_name": "harbor", "message_id": "31", "is_owner": True, "queued_at": at(-0.1)} | fields])


def offered(inbox: AppInbox, thread: str = T) -> dict[str, str]:
    return dict(inbox._offered(thread)[1].can)


async def test_held_start() -> None:
    print("\nA start that asks")
    for action, left, text in (("start_now", [], "Running now"), ("queue", ["queued"], "will run at"), ("stop_waiting", [], "Cancelled")):
        async with running() as log:
            bot = bot_with()
            inbox, one = AppInbox(bot), new_id()
            queued("a1")
            check({k: v for k, v in offered(inbox).items() if k != "close"} == {"start_now": "a1", "queue": "a1", "stop_waiting": "a1"}, "three answers, and only those", offered(inbox))
            check(await refused(inbox.act(T, new_id(), action, "a2")) == "stale" and await refused(inbox.act(OTHER, new_id(), action, "a1")) == "stale"
                  and len(replay_queue.read_queue()) == 1, "another start, or another session: nothing")
            check(await inbox.act(T, one, action, "a1") == (SENT, T), f"{action} is taken")
            check([e["status"] for e in replay_queue.read_queue()] == left, "before anything is awaited", replay_queue.read_queue())
            await settle()
            check(await inbox.act(T, one, action, "a1") == (SENT, T), "the same id again is the same tap")
            await settle()
            check(len(bot.replayed) == (action == "start_now"), "a turn only when it should run", bot.replayed)
            check([q for q, _ in bot.retired] == ["a1"] and text in bot.retired[0][1], "the card in Discord says so", bot.retired)
            if action != "queue":
                check(taps.held_start(bot, "usage_run", "a1").state == "stale", "and a tap there is too late")
        check([e["data"]["callback"] for e in log.events if e["kind"] == "tap" and not e["data"].get("stale")] == [action], "one tap in the event log", log.events)

    async with running():
        bot = bot_with()
        inbox = AppInbox(bot)
        queued("a1")
        taps.held_start(bot, "usage_cancel", "a1")
        check(await refused(inbox.act(T, new_id(), "start_now", "a1")) == "stale" and not bot.replayed, "Discord first: this one is too late")
        queued("b1", status="queued", lane="brake")
        bot._runner.is_draining = True
        got = await refused(inbox.act(T, new_id(), "start_now", "b1"))
        check(got in ("stale", "unavailable") and len(replay_queue.read_queue()) == 1, "while the bot restarts nothing is taken out of the queue", got)

        bot._runner.is_draining = False
        with patched(bot._store, put_app_send=MagicMock(side_effect=OSError("disk full"))):
            try:
                await inbox.act(T, new_id(), "start_now", "b1")
                failed = False
            except OSError:
                failed = True
        check(failed and len(replay_queue.read_queue()) == 1 and not bot.replayed, "nor when the tap can't be stored")

        inst = ran(bot, branch=None, cooldown_retry_at=at(2), cooldown_channel_id=T, status=InstanceStatus.FAILED)
        replay_queue.write_queue([])
        can = offered(inbox)
        check(can.get("start_now") == can.get("stop_waiting") == inst.id and "retry" not in can, "a run that waits for its limit", can)
        check(await inbox.act(T, new_id(), "start_now", inst.id) == (SENT, T), "goes on now")
        await settle()
        check(bot._store.get_instance(inst.id).cooldown_retry_at < at(0.01) and not bot.replayed, "its time has come, and no second path starts it")
        check(await inbox.act(T, new_id(), "stop_waiting", inst.id) == (SENT, T) and bot._store.get_instance(inst.id).cooldown_retry_at is None, "or it does not go on")


async def test_waits() -> None:
    print("\nA session that waits")
    async with running():
        for action in ("start_now", "stop_waiting"):
            bot = bot_with()
            store, inbox = bot._store, AppInbox(bot)
            ran(bot, branch=None)
            store.upsert_nudge("day", "look again", T, 86_400, at(20), "harbor")
            check(not {"start_now", "stop_waiting"} & offered(inbox).keys(), "a nudge is no wait, so nothing is offered", offered(inbox))
            nudge = next(s for s in store.list_schedules() if s.is_recurring)
            before = vars(nudge).copy()
            check([await refused(inbox.act(T, new_id(), action, x)) for x in (nudge.id, "", "x")] == ["stale"] * 3, "and a tap is too late")
            wake = store.add_wake(f"{WORDS}, look at it", T, at(3), "harbor", reason="The paint dries")
            can = offered(inbox)
            check(can.get("start_now") == can.get("stop_waiting") == wake.id and "close" not in can, "a wake is", can)
            check(await inbox.act(T, new_id(), action, wake.id) == (SENT, T), f"{action} is taken")
            await settle()
            wakes = store.one_shot_wakes(T)
            if action == "start_now":
                check(len(wakes) == 1 and wakes[0].owner_started and wakes[0].next_run_at <= at(0) and WORDS in wakes[0].prompt
                      and wakes[0].prompt != f"{WORDS}, look at it", "its time has come, and it hears that it is early", wakes)
            else:
                check(wakes == [], "it is gone", wakes)
            check(vars(next(s for s in store.list_schedules() if s.is_recurring)) == before, "and the nudge is as it was")
            check(await refused(inbox.act(T, new_id(), "stop_waiting", "gone")) == "stale", "what was replaced is not touched")
            check(len(bot.posts.sent) == 1 and WORDS not in str(bot.posts.sent), "one line in the thread says so", bot.posts.sent)

        for action in ("start_now", "stop_waiting"):
            bot = bot_with()
            store, inbox = bot._store, AppInbox(bot)
            ran(bot, branch=None)
            store.upsert_nudge("day", "look again", T, 86_400, at(20), "harbor")
            watch = store.add_watch(Watch(id="", channel_id=T, pid=1, label="Long test", prompt=f"{WORDS} go on", repo_name="harbor"))
            with patched(store, add_wake=MagicMock(wraps=store.add_wake)):
                check(offered(inbox).get(action) == watch.id, "a watch", offered(inbox))
                got = await asyncio.gather(*(refused(inbox.act(T, new_id(), action, watch.id)) for _ in range(3)))
            check(got == [TAKEN, "stale", "stale"], "of three taps one wins", got)
            await settle()
            check(store.watch_for_channel(T) is None, "it is not watched any more")
            wakes = store.one_shot_wakes(T)
            check(len(wakes) == (action == "start_now") and all("still running" in w.prompt for w in wakes), "and goes on, or not", wakes)
            check(any(s.is_recurring for s in store.list_schedules()), "the nudge stays")
            check("untouched" in bot.posts.sent[0][1] or "still running" in bot.posts.sent[0][1],
                  "and the line says that the job itself was left alone", bot.posts.sent)

        bot = bot_with()
        inst = ran(bot, branch=None)
        wake = bot._store.add_wake("x", T, at(3), "harbor")
        tracks(bot, inst)
        check(await refused(AppInbox(bot).act(T, new_id(), "start_now", wake.id)) == "stale", "not while a run is going on here")
        live_state._entries.clear()


async def test_next_step() -> None:
    print("\nWhat starts a session")
    for action, button in (("retry", "retry"), ("continue", "continue_autopilot"), ("resolve", "resolve_merge")):
        async with running() as log:
            bot = bot_with()
            built(bot)
            inst = ran(bot, status=InstanceStatus.FAILED if action == "retry" else InstanceStatus.COMPLETED, message_ids={"discord": ["41"]})
            if action == "continue":
                bot._store.set_autopilot_chain(f"sess-{T}", ["merge"])
                bot._store.set_autopilot_chain_status(f"sess-{T}", "paused", reason="needs_input")
            if action == "resolve":
                bot._store.set_pending_merge(inst.id, session_id=f"sess-{T}", channel_id=T, repo_name="harbor", branch=inst.branch,
                                             message="it does not fit", failure_kind="conflict")
            inbox, go, one = AppInbox(bot), asyncio.Event(), new_id()
            can = offered(inbox)
            check(can.get(action) == inst.id and not {"retry", "continue", "resolve"} - {action} & can.keys(), f"{action} is offered", can)
            with handled(go.wait) as calls:
                got = [await refused(inbox.act(T, x, action, inst.id)) for x in (one, new_id(), one)]
                check(got == [TAKEN, "stale", TAKEN], "once, also before it has begun", got)
                await asyncio.sleep(0.05)
                check(cmd_state._get_channel_lock(T).locked(), "one start at a time in a thread")
                go.set()
                await settle()
            check([c[1:3] for c in calls] == [(button, inst.id)] and calls[0][0].is_owner, "what the button in Discord does", calls)
            check(bot._offer_usage_limit_choice_for_callback.await_count == 1 and ("_after_turn", T) in bot.calls, "past the usage gate, and with what comes after a turn",
                  (bot._offer_usage_limit_choice_for_callback.await_count, bot.calls))
            with handled() as calls:
                bot._offer_usage_limit_choice_for_callback.return_value = True
                await inbox.act(T, new_id(), action, inst.id)
                await settle()
            check(calls == [], "when the gate asks first, nothing starts")
            async with cmd_state._get_channel_lock(T):
                check(await refused(inbox.act(T, new_id(), action, inst.id)) == "stale", "nothing while a turn has the thread")
        check([e["data"]["callback"] for e in log.events if e["kind"] == "tap" and not e["data"].get("stale")] == [f"{button}:{inst.id}"] * 2, "each tap is in the event log")

    print("\nWhat the last answer offers")
    for action, button, how in (
        ("build_and_ship", "build_and_ship", {}),
        ("tldr", "tldr", {"result_collapsed": True, "result_file": "x.md"}),
        ("where", "where", {}),
        ("fresh_start", "fresh_start", {"context_tokens": 160_000, "context_model": "claude-opus-5-6"}),
        ("continue_anyway", "continue_anyway", {"needs_input": True, "needs_manual_verification": True}),
    ):
        async with running() as log:
            bot = bot_with()
            inst = ran(bot, branch=None, message_ids={"discord": ["41"]}, **how)
            if action == "continue_anyway":
                bot._store.set_autopilot_chain(f"sess-{T}", ["merge"])
                bot._store.set_autopilot_chain_status(f"sess-{T}", "paused", reason="needs_input")
            inbox, one = AppInbox(bot), new_id()
            can = offered(inbox)
            check(can.get(action) == inst.id and "continue" not in can, f"{action} is offered", can)
            check(("tldr" in can) == (action == "tldr"), "a short version only of a long answer", can)
            check(("fresh_start" in can) == (action == "fresh_start"), "a fresh start only when there is little room", can)
            with handled() as calls:
                got = [await refused(inbox.act(T, x, action, inst.id)) for x in (one, one)]
                await settle()
                late = await refused(inbox.act(T, new_id(), action, "q-other"))
            check(got == [TAKEN] * 2 and late == "stale", "once for one tap, and not for another run", (got, late))
            check([c[1:3] for c in calls] == [(button, inst.id)], "what the button in Discord does", calls)
            async with cmd_state._get_channel_lock(T):
                check(await refused(inbox.act(T, new_id(), action, inst.id)) == "stale", "nothing while a turn has the thread")
        check([e["data"]["callback"] for e in log.events if e["kind"] == "tap" and not e["data"].get("stale")] == [f"{button}:{inst.id}"], "the tap is in the event log")

    async with running():
        bot = bot_with()
        long = ran(bot, branch=None, result_collapsed=True, result_file="x.md")
        short = ran(bot, branch=None, origin=InstanceOrigin.TLDR, result_collapsed=True, result_file="y.md")
        can = offered(AppInbox(bot))
        check(can.get("tldr") == can.get("where") == can.get("build_and_ship") == long.id != short.id, "a short version offers nothing itself, and what it is of still does", can)

    print("\nBack to the old conversation")
    async with running() as log:
        bot = bot_with()
        inst = ran(bot, branch=None, context_tokens=160_000, context_model="claude-opus-5-6")
        inbox, one = AppInbox(bot), new_id()
        check(await refused(inbox.act(T, new_id(), "fresh_back", inst.id)) == "stale", "nothing to go back from")
        fresh_start._write(bot._store, T, {"record": {"old": f"sess-{T}", "at": inst.created_at, "summary": "All is done."}}, persist=False)
        can = offered(inbox)
        check(can.get("fresh_back") == inst.id and "fresh_start" not in can, "offered once there is a summary", can)
        async with cmd_state._get_channel_lock(T):
            check(await refused(inbox.act(T, new_id(), "fresh_back", inst.id)) == "stale", "not while a turn has the thread")
        got = [await refused(inbox.act(T, x, "fresh_back", inst.id)) for x in (one, one, new_id())]
        await settle()
        check(got == [TAKEN, TAKEN, "stale"] and fresh_start.waiting(bot._store, T, f"sess-{T}") is None, "once, and the summary is gone", got)
        check("fresh_start" in offered(inbox), "and it can be asked for again")
    check([e["data"]["callback"] for e in log.events if e["kind"] == "tap" and not e["data"].get("stale")] == [f"fresh_back:{inst.id}"], "the tap is in the event log")

    async with running():
        bot = bot_with()
        for run in (check_ := ran(bot, origin=InstanceOrigin.VERIFY_RELEASE, needs_input=True), ran(bot, origin=InstanceOrigin.RECAP)):
            run.session_id = f"sess-{T}"
        bot._store.set_autopilot_chain(f"sess-{T}", ["verify_release", "release"])
        bot._store.set_autopilot_chain_status(f"sess-{T}", "paused", reason="needs_input")
        can = offered(AppInbox(bot))
        check(can.get("continue_anyway") == check_.id and "continue" not in can, "the check before a release holds the chain, also when something ran after it", can)

    print("\nAn answer that got past everything")
    async with running() as log:
        bot = bot_with()
        inst = ran(bot)
        inbox, one = AppInbox(bot), new_id()

        def noted() -> object:
            return inbox._offered(T)[1].missed.get(inst.id, "not there")

        check(noted() is None, "can be marked", noted())
        async with cmd_state._get_channel_lock(T):
            with handled() as calls:
                got = [await refused(inbox.act(T, x, "missed", inst.id)) for x in (one, one)]
                await settle()
            check(got == [TAKEN] * 2 and calls == [], "also while the session works, and nothing starts", (got, calls))
        mark = noted()
        check(mark and mark.kind is None and len(missed.load_events()) == 1, "it is in the list once", mark)
        check(await refused(inbox.act(T, new_id(), "missed", inst.id)) == "stale", "a second mark is too late")
        got = []
        for kind, of in (("missed_bug", "another"), ("missed_narrow", mark.id), ("missed_bug", mark.id)):
            got.append(await refused(inbox.act(T, new_id(), kind, of)))
            await settle()
        check(got == ["stale", TAKEN, "stale"] and noted().kind == missed.KIND_TOO_NARROW, "it gets one kind, once", (got, noted()))
        event, is_new = missed.note(inst, T)
        check(not is_new and event.id == mark.id and len(missed.load_events()) == 1, "and the button in Discord finds the same mark", event)
    check([e["data"]["callback"] for e in log.events if e["kind"] == "tap" and not e["data"].get("stale")]
          == [f"missed:{inst.id}", f"missed_kind:{mark.id}|{missed.KIND_TOO_NARROW}"], "both taps are in the event log", log.events)
    async with running():
        bot = bot_with()
        quiet = ran(bot, nothing_new=True)
        check(quiet.id not in AppInbox(bot)._offered(T)[1].missed, "a check that found nothing new is no answer to mark")

    async with running():
        bot = bot_with()
        ran(bot, branch=None)
        got = [await refused(AppInbox(bot).act(T, new_id(), a, "q-1")) for a in ("retry", "continue", "resolve", "resume")]
        check(got == ["stale"] * 4, "nothing of this after a turn that went well", got)

    print("\nA chain that stands still at a step a usage limit stopped")
    async with running():
        bot = bot_with()
        step = ran(bot, status=InstanceStatus.FAILED)
        bot._store.set_autopilot_chain(f"sess-{T}", ["verify", "merge"])
        bot._store.set_autopilot_chain_status(f"sess-{T}", "paused", reason="retry_max", stopped_run=step.id)
        can = offered(AppInbox(bot))
        check(can.get("continue") == step.id and "retry" not in can, "its step failed, and what is offered is Continue, as its thread says", can)
        typed = ran(bot, status=InstanceStatus.FAILED, branch=None)
        can = offered(AppInbox(bot))
        check(can.get("retry") == typed.id and "continue" not in can, "a message that failed after it is tried again itself", can)

    print("\nA parent whose helpers are done")
    async with running():
        bot = bot_with()
        inst = ran(bot, branch=None, finished_at=at(-1))
        prompt = f"{WORDS}: both are back"

        def back() -> None:
            bot._store.set_platform_state("discord", {orchestrator._PAYLOAD_KEY: {
                "r1": {"thread_id": T, "prompt": prompt, "at": at(-0.5), "msg_id": "55"}}})
        back()
        inbox, one = AppInbox(bot), new_id()
        check(offered(inbox).get("resume") == "r1", "can go on", offered(inbox))
        got = [await refused(inbox.act(T, x, "resume", "r1")) for x in (one, new_id(), one)]
        check(got == [TAKEN, "stale", TAKEN], "once", got)
        await settle()
        check(bot.replayed == [(T, prompt, {"source": "callback_resume"})], "with what they brought, and not as the owner's words", bot.replayed)
        check(bot.posts.stripped == [(T, "55", "orch_resume:")], "the button in Discord is gone", bot.posts.stripped)
        back()
        orchestrator.pop_resume_payload(bot, "r1")
        check(await refused(inbox.act(T, new_id(), "resume", "r1")) == "stale" and len(bot.replayed) == 1, "after a tap there it is too late", inst.id)


async def test_close() -> None:
    print("\nClose")
    async with running():
        bot = bot_with()
        inst = ran(bot, branch=None)
        bot._store.put_recap(T, {"msg_id": "90", "posted_at": time.time(), "open_items": ["Paint the door", " "], "instance_id": inst.id})
        inbox, one = AppInbox(bot), new_id()
        offer = inbox._offered(T)[1]
        check(offer.can["close"] == inst.id and offer.open == ("Paint the door",), "it says what is still open", offer)
        with handled() as calls:
            check([await inbox.act(T, one, "close", inst.id) for _ in range(2)] == [(SENT, T)] * 2, "is taken")
            await settle()
            check(calls == [], "and waits for an Undo first (test_app_closing.py)")
            with patched(time, time=lambda now=time.time() + 61: now):
                await inbox._carry_out()
        check([c[1:] for c in calls] == [(recap.CLOSE_ACTION, inst.id, "90")], "once, as the button on the end card", calls)
        check(await refused(inbox.act(T, new_id(), "close", "t-0")) == "stale", "not from an older page")
        tracks(bot, ran(bot, branch=None, status=InstanceStatus.RUNNING))
        check("close" not in offered(inbox) and await refused(inbox.act(T, new_id(), "close", inst.id)) == "stale", "and not while it works")
        live_state._entries.clear()


async def test_branch() -> None:
    print("\nA second session out of a conversation")
    async with running():
        bot = bot_with()
        old = ran(bot, branch=None, jsonl_uuid_by_msg_id={"41": "u1"})
        new = ran(bot, branch=None, jsonl_uuid_by_msg_id={"42": "u2", "43": "u2"})
        inbox, one, asked, opened = AppInbox(bot), new_id(), [], []

        async def branch(_bot, instance_id: str, **how: object):  # noqa: ANN001, ANN202
            asked.append((instance_id, how["at_message"], how["from_channel"], how["user_id"]))
            await asyncio.sleep(0.01)
            thread = await bot._forums.get_or_create_session_thread("harbor", None, "copy")
            bot._forums.infos[str(thread.id)].branched_from = T

            async def after() -> None:
                opened.append(thread.id)
            return taps.Branched(str(thread.id), after)

        offer = inbox._offered(T)[1]
        check(offer.can["branch"] == new.id and offer.answers == {"41": old.id, "42": new.id, "43": new.id}, "from the newest answer, or from any", offer)
        with patched(taps, branch_session=branch):
            got = await asyncio.gather(*(inbox.act(T, one, "branch", old.id, "41") for _ in range(3)))
            check(got == [(SENT, "300")] * 3 and asked == [(old.id, "41", T, OWNER_ID)], "one new session, that everybody hears of", (got, asked))
            await settle()
            check(opened == [300], "and it opens there")
            check(await AppInbox(bot).act(T, one, "branch", old.id, "41") == (SENT, "300") and len(asked) == 1, "the same after a restart")
            check(await refused(inbox.act(OTHER, one, "branch", old.id, "41")) == "bad_request", "an id belongs to one session")
            check([await refused(inbox.act(T, new_id(), "branch", *x)) for x in ((new.id, "41"), (old.id, "99"), (old.id, None))] == ["stale"] * 3,
                  "only from an answer that is there")
            tracks(bot, ran(bot, branch=None, status=InstanceStatus.RUNNING))
            check((await inbox.act(T, new_id(), "branch", new.id))[1] == "301", "also while the session works")
            live_state._entries.clear()

        async def cannot(*_a: object, **_kw: object) -> str:
            return "Can't branch: source session file not found."
        with patched(taps, branch_session=cannot):
            two = new_id()
            check(await refused(inbox.act(T, two, "branch", new.id)) == "unavailable" and bot._store.get_app_send(two) is None, "when it does not work it says so")


VALUE = "Qv7tKw2mXc9bRf4nLs8dHj3p"


def store_key() -> None:
    vault.forget("SHOP_TOKEN")
    vault.add(VALUE, "SHOP_TOKEN")


def granted() -> list[str]:
    return next(e["repos"] for e in vault.list_entries() if e["name"] == "SHOP_TOKEN")


async def test_key() -> None:
    print("\nA key a session asks for")
    for action in ("allow", "deny"):
        async with running():
            bot = bot_with()
            ran(bot, branch=None)
            store_key()
            token = vault.add_request("SHOP_TOKEN", "harbor", T, f"sess-{T}", reason="to read the prices")
            vault.place_request(token, "71")
            inbox, one, key = AppInbox(bot), new_id(), f"secret:{token}"
            offer = offers.for_item(inbox._look(time.time()), key)
            check(offer.actions == ("allow", "deny") and dict(offer.about) == {"key": ("SHOP_TOKEN",), "project": ("harbor",), "reason": ("to read the prices",)},
                  "says which, for whom and why", offer)
            check([await refused(inbox.item(new_id(), key, a)) for a in ("deploy", "run")] == ["stale"] * 2, "and takes nothing else")
            got = [await refused(inbox.item(x, key, action)) for x in (one, new_id(), one)]
            check(got == ["no: sent", "stale", "no: sent"], f"{action} is taken, and once", got)
            await settle()
            check(granted() == (["harbor"] if action == "allow" else []), "the project has it, or not", granted())
            check(len(bot.replayed) == (action == "allow") and VALUE not in str(bot.replayed), "the session hears that it may go on", bot.replayed)
            check([m for m, _ in bot.posts.edited] == ["71"] and VALUE not in str(bot.posts.edited), "and the card in Discord is settled", bot.posts.edited)

    async with running():
        bot = bot_with()
        store_key()
        token = vault.add_request("SHOP_TOKEN", "harbor", T, f"sess-{T}")
        taps.key_request(bot, token, allow=False, user_id=OWNER_ID, user_name="Skipper")
        check(await refused(AppInbox(bot).item(new_id(), f"secret:{token}", "allow")) == "stale" and not granted(),
              "denied in Discord: an allow here is too late")
        bot._discord_user_id = None
        check(await refused(AppInbox(bot).item(new_id(), "secret:x", "allow")) == "unavailable", "and without an owner nobody can")


async def test_deploy() -> None:
    print("\nA deploy")
    async with running():
        bot = bot_with()
        store = bot._store
        command = "make install && echo done"
        store.set_deploy_config("harbor", {"command": command, "approved": False})
        store.set_deploy_state("harbor", DeployState(boot_ref="a1", current_ref="b2", pending_sessions=["s"], pending_changes=["A louder horn"]))
        bot._refresh_dashboard = AsyncMock()
        bot._forums.refresh_control_room = AsyncMock()
        inbox, key, going, runs = AppInbox(bot), "deploy:harbor:b2", asyncio.Event(), []
        said = SimpleNamespace(delete=AsyncMock(), edit=AsyncMock(), id=1)
        bot.get_partial_messageable = lambda _id: SimpleNamespace(send=AsyncMock(return_value=said))

        async def deploy(_bot, repo: str, settings: dict, status_callback=None):  # noqa: ANN001, ANN202
            runs.append((repo, settings["command"]))
            await going.wait()
            return len(runs) > 1, "", "exit 1: the valve is stuck"

        def offer() -> offers.ItemOffer:
            return offers.for_item(inbox._look(time.time()), key)

        with patched(deploy_flow, execute_deploy=deploy):
            first = offer()
            check(first.actions == ("approve",) and dict(first.about)["command"] == (command,) and dict(first.about)["changes"] == ("A louder horn",),
                  "is approved first, by the exact command", first)
            check([await refused(inbox.item(new_id(), key, a, first.stamp)) for a in ("deploy", "allow")] == ["stale"] * 2, "and cannot be started before")
            check([await refused(inbox.item(new_id(), key, "approve", x)) for x in (None, "", "0" * 16)] == ["stale"] * 3, "a command that nobody has read is not approved")
            check(await inbox.item(new_id(), key, "approve", first.stamp) == SENT, "approved")
            await settle()
            check(offer().actions == ("deploy",) and not runs, "which starts nothing", offer())
            store.set_deploy_config("harbor", {"command": "rm -r build", "approved": True})
            check(await refused(inbox.item(new_id(), key, "deploy", first.stamp)) == "stale" and not runs, "another command by now: nothing runs")
            store.set_deploy_config("harbor", {"command": command, "approved": True})

            got = [await refused(inbox.item(new_id(), key, "deploy", first.stamp)) for _ in range(3)]
            check(got == ["no: sent", "stale", "stale"] and offer().busy and offer().actions == (), "of three taps one deploys", (got, offer()))
            check(deploy_flow.start_deploy(bot, "harbor", None, "9").state == "stale", "and one in Discord is too late")
            going.set()
            await settle()
            [end] = inbox.desk().outcomes
            check(runs == [("harbor", command)] and not end.ok and end.key == key and "valve is stuck" in end.text, "how it ended is there", end)
            check(offer().actions == ("deploy",), "and it can be tried again")
            check(await inbox.item(new_id(), key, "deploy", first.stamp) == SENT, "which it is")
            check(inbox.desk().outcomes == (), "without what the last one said")
            await settle()
            check([(o.ok, o.key) for o in inbox.desk().outcomes] == [(True, key)], "one outcome for each", inbox.desk().outcomes)
            with patched(time, time=lambda real=time.time: real() + 3600):
                check(inbox.desk().outcomes == (), "that is gone after a while")
            check(await refused(inbox.item(new_id(), "deploy:harbor:zz", "deploy", first.stamp)) == "stale", "another state of the project")

        print("  whenever the owner wants")
        store.set_deploy_state("harbor", DeployState(boot_ref="b2", current_ref="b2"))
        deploy_flow._last.clear()
        waited, key = key, "deploy:harbor:"
        ran: list[str] = []

        async def runs_it(_bot, repo: str, settings: dict, **_more: object):  # noqa: ANN001, ANN202
            ran.append(settings["command"])
            return len(ran) > 1, f"built with {base.KEY}", "exit 1"

        with patched(deploy_flow, _run_deploy=runs_it):
            check(offers.for_item(inbox._look(time.time()), waited) is None, "nothing waits: that offer is gone")
            now = offer()
            check(now.actions == ("deploy",) and dict(now.about) == {"command": (command,)}, "and the command as it stands can run", now)
            for changed in ({"command": "rm -r build"}, {"command": command, "cwd": "sub"}):
                store.set_deploy_config("harbor", changed | {"approved": True})
                check(await refused(inbox.item(new_id(), key, "deploy", now.stamp)) == "stale" and not ran, f"not when it changed: {changed}")
                store.set_deploy_config("harbor", changed | {"approved": False})
                check(await refused(inbox.item(new_id(), key, "approve", now.stamp)) == "stale" and not store.get_deploy_config("harbor")["approved"], "nor is that approved")
            check(dict(offer().about)["folder"][0].endswith("/sub"), "a folder of its own is said", offer())
            store.set_deploy_config("harbor", {"command": command, "approved": True})
            check([await refused(inbox.item(new_id(), key, "deploy", now.stamp)) for _ in range(2)] == ["no: sent", "stale"] and offer().busy, "of two taps one runs")
            await settle()
            last = inbox.desk().deployed["harbor"]
            check(len(ran) == 1 and not last.ok and "exit 1" in last.error and last.output and base.KEY not in last.output, "what it said is kept, without a key", last)
            check(await inbox.item(new_id(), key, "deploy", now.stamp) == SENT, "and again")
            await settle()
            check(len(ran) == 2 and inbox.desk().deployed["harbor"].ok, "the last one is the one that counts", ran)
        Path(store.list_repos()["harbor"]).mkdir(exist_ok=True)
        well = await deploy_flow._post_deploy_healthcheck(
            bot, "harbor", {}, {"delay_secs": 0, "commands": [f"echo no answer, {base.KEY}; exit 3"]})
        last = inbox.desk().deployed["harbor"]
        kept = [n.text for n in notices.read(store).values() if n.kind.name == "deploy_failed"]
        check(not well and not last.ok and "exit 3" in last.error and "no answer" in last.output
              and base.KEY not in f"{last} {kept}" and len(kept) == 1 and "exit 3" in kept[0],
              "a check that fails after a good one: the page and the notice say the same", (last.ok, last.error, kept))
        store.set_deploy_config("harbor", {"method": "self", "approved": True})
        check(offer() is None and await refused(inbox.item(new_id(), key, "deploy", offers.stamp(("self", "")))) == "stale"
              and not bot._runner.request_reboot.called, "the bot itself is not restarted this way")

        store.set_deploy_state("harbor", DeployState(boot_ref="a1", current_ref="b2", pending_sessions=["s"], pending_changes=["A louder horn"]))
        key = waited
        first = offer()
        check(dict(first.about)["command"] == ("self",) and await inbox.item(new_id(), key, "deploy", first.stamp) == SENT, "the bot itself: a restart")
        await settle()
        check(bot._runner.request_reboot.call_count == 1 and offer().busy and inbox.desk().outcomes == (), "is asked for once, and it stays busy", offer())


async def test_update() -> None:
    print("\nAn update of the bot")
    async with running():
        bot = bot_with()
        store, sha, applied = bot._store, "c" * 40, []
        auto_update._record_carded(store, sha, ["c1a2b3c a louder horn"])
        inbox, key, finish = AppInbox(bot), f"update:{sha}", AsyncMock()

        async def apply(_bot, one: str) -> auto_update.ApplyOutcome:  # noqa: ANN001
            applied.append(one)
            await asyncio.sleep(0.01)
            return auto_update.ApplyOutcome("Something else is on master.", applied=len(applied) > 1)

        with patched(taps, apply_update=apply, finish_update=finish):
            offer = offers.for_item(inbox._look(time.time()), key)
            check(offer.actions == ("apply", "later") and dict(offer.about)["commits"] == ("a louder horn",), "says what is in it", offer)
            check(await refused(inbox.item(new_id(), "update:" + "d" * 40, "apply")) == "stale", "another commit than the one on the card")
            got = [await refused(inbox.item(new_id(), key, "apply")) for _ in range(2)]
            check(got == ["no: sent", "stale"], "applied once", got)
            await settle()
            check(applied == [sha] and finish.await_count == 0 and [(o.ok, o.text) for o in inbox.desk().outcomes] == [(False, "Something else is on master.")],
                  "exactly that commit, and when it is refused it says why", inbox.desk())
            await inbox.item(new_id(), key, "apply")
            await settle()
            check(finish.await_count == 1 and key in inbox.desk().busy, "when it landed the restart is asked for")
        inbox = AppInbox(bot)
        check(await inbox.item(new_id(), key, "later") == SENT and auto_update.later_until(store) > time.time() + 3600, "or it is left for later")


async def test_question() -> None:
    print("\nAnother machine's question")
    for action in ("run", "decline"):
        async with running():
            bot = bot_with()
            store = bot._store
            store.peer_put_received({"id": "pq1", "status": peer_questions.CARDED, "created_at": time.time(), "repo": "harbor",
                                     "text": f"{WORDS}?\nAnd why?", "card_message_id": "81", "card_thread_id": T})
            pressed, card = [], SimpleNamespace(edit_card=AsyncMock())

            def tap(_bot, button: str, qid: str, thread: str) -> taps.Tap:  # noqa: ANN001
                pressed.append((button, qid, thread))
                store.peer_drop_received(qid)
                return taps.Tap("done", "Being answered.")

            inbox, one = AppInbox(bot), new_id()
            with patched(peer_turns, tap=tap), patched(peer_questions, get_transport=lambda: card):
                offer = offers.for_item(inbox._look(time.time()), "peer:pq1")
                check(offer.actions == ("run", "decline") and dict(offer.about)["question"] == (f"{WORDS}?", "And why?"), "is shown whole", offer)
                got = [await refused(inbox.item(x, "peer:pq1", action)) for x in (one, new_id(), one)]
                check(got == ["no: sent", "stale", "no: sent"], f"{action} is taken, and once", got)
                await settle()
            button = peer_questions.RUN_ACTION if action == "run" else peer_questions.DECLINE_ACTION
            check(pressed == [(button, "pq1", T)], "by the function that also checks it for Discord", pressed)
            check(card.edit_card.await_args.args == ("81", "Being answered."), "and the card there is settled")


async def test_hold() -> None:
    print("\nThe question about a likely key")
    wallet = "0x" + "9f3a7c1e5b8d2046" * 4
    async with running() as log:
        for choice, kept in (("secret", False), ("not_secret", True)):
            bot = bot_with()
            inbox, one, answer = AppInbox(bot), new_id(), new_id()
            check(await inbox.say(T, one, f"{WORDS}: try {UNSURE} now") == HELD, "a message waits")
            asked = inbox.question(one)
            check(asked and asked.choices[:2] == ("secret", "not_secret") and not any(UNSURE[k:k + 4] in asked.text for k in range(len(UNSURE) - 3)),
                  "and asks, without a piece of the value", asked)
            check(inbox.question(new_id()) is None, "only for that message")
            check(await refused(inbox.answer(one, new_id(), "other", choice)) == "stale" and inbox.question(one) == asked, "an answer to another question does nothing")
            got = await asyncio.gather(*(inbox.answer(one, answer, asked.hold, choice) for _ in range(3)))
            await settle()
            check(got == [SENT] * 3 and len(log.turns) == 1, "answered here it goes on, and once", (got, len(log.turns)))
            check((UNSURE in log.turns[-1][1]) is kept, "with the value, or without")
            check(inbox.question(one) is None and bot.posts.edits, "the question in Discord is settled")
            check(await refused(inbox.answer(one, new_id(), asked.hold, choice)) == "stale", "and cannot be answered again")
            log.turns.clear()

        bot = bot_with()
        inbox, one = AppInbox(bot), new_id()
        await inbox.say(T, one, f"{WORDS}: try {UNSURE_TOO} now")
        asked = inbox.question(one)
        got = await asyncio.gather(
            refused(inbox.answer(one, new_id(), asked.hold, "secret")), secret_door.resolve_hold(bot, asked.hold, "no"))
        await settle()
        check(got[0] == "stale" and len(log.turns) == 1 and UNSURE_TOO in log.turns[0][1],
              "answered in Discord in the same moment, that answer counts and the app hears so", (got[0], log.turns))
        log.turns.clear()

        bot = bot_with()
        inbox, one = AppInbox(bot), new_id()
        await inbox.say(T, one, f"{WORDS}: {wallet}")
        asked = inbox.question(one)
        check(asked is not None and "private_key" in asked.choices, "what could be a wallet has a third answer", asked)
        if asked:
            state = await inbox.answer(one, new_id(), asked.hold, "private_key")
            await settle()
            check(state == SENT and wallet not in str(log.turns) and wallet not in str(bot.threads[T].said()), "and a private key goes nowhere", state)


async def test_nothing_written_down() -> None:
    print("\nThe bot's own log")
    mine = [s for s in SEEN if s]
    check(len(mine) > 5, "says something", len(mine))
    check(not [s for s in mine if any(x in s for x in (WORDS, UNSURE, UNSURE_TOO, VALUE, "make install"))], "but no words, no key and no command",
          [s for s in mine if WORDS in s or "make install" in s][:3])


TESTS = [test_held_start, test_waits, test_next_step, test_close, test_branch, test_key, test_deploy, test_update, test_question,
         test_hold, test_nothing_written_down]


async def main() -> None:
    for test in TESTS:
        try:
            await test()
        except Exception:
            traceback.print_exc()
            check(False, f"{test.__name__} ran to its end")


if __name__ == "__main__":
    handler = logging.Handler(logging.DEBUG)
    handler.emit = lambda r: SEEN.append(logging.Formatter().format(r))  # type: ignore[method-assign]
    logging.getLogger("bot").addHandler(handler)
    logging.getLogger("bot").setLevel(logging.DEBUG)
    try:
        asyncio.run(main())
        print(f"\n{'FAIL' if FAILS else 'OK'}: {len(FAILS)} failure(s)")
        for label in FAILS:
            print(f"  - {label}")
    finally:
        shutil.rmtree(TMP, ignore_errors=True)
    sys.exit(1 if FAILS else 0)
