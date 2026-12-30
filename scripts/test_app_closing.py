"""Closing sessions from the own app, with Undo (``bot/discord/app_closing.py``).

    python scripts/test_app_closing.py

One request is one tap, for one session or forty: closed in every list at once,
stored before anything answers, and Discord hears of it when the time for Undo is
over. So: what stays open and why, Undo in time and too late, a restart in
between, something newer that wins from the close, and a run that is looked at
again a minute later.

The stand-ins are those of ``test_app_inbox``. No live bot, no Discord.
"""

from __future__ import annotations

import _bootstrap  # noqa: F401

import ast
import asyncio
import shutil
import sys
import time
import traceback
from pathlib import Path
from types import SimpleNamespace

import test_app_inbox as base
from test_app_actions import bot_with, queued
from test_app_inbox import OTHER, T, TMP, built, check, handled, new_id, patched, ran, refused, running, settle, tracks

from bot.app_server.inbox import ToClose
from bot.claude.types import InstanceStatus
from bot.discord import app_closing
from bot.discord.app_inbox import AppInbox
from bot.discord.forums import ThreadInfo
from bot.engine import live_state, owner_marks, recap, waiting
from bot.store.state import StateStore

FAILS = base.FAILS
THIRD = "102"


def world(*, third: bool = False):  # noqa: ANN201
    """A bot with a finished session in each thread, and what closing each is about."""
    bot = bot_with()
    bot._ready_event = asyncio.Event()
    bot._ready_event.set()
    if third:
        bot._forums.infos[THIRD] = ThreadInfo(thread_id=THIRD, session_id=f"sess-{THIRD}", topic="t", _title_generated=True)
        bot.threads[THIRD] = base.Thread(THIRD)
    runs = {tid: ran(bot, branch=None, session=f"sess-{tid}").id for tid in (T, OTHER, *([THIRD] if third else []))}
    return bot, AppInbox(bot), runs


def later(secs: float = app_closing.UNDO_SECS + 1):  # noqa: ANN201
    return patched(time, time=lambda now=time.time() + secs: now)


def closed_at(bot, tid: str = T) -> float | None:  # noqa: ANN001
    return owner_marks.of(bot._store, tid).closed_at


async def carried(inbox: AppInbox) -> None:
    with later():
        inbox.tick()
        await settle()


async def test_undo() -> None:
    print("\nOne session, and Undo")
    async with running() as log:
        bot, inbox, runs = world()
        one, told = new_id(), []
        with handled() as calls, patched(waiting, notify_changed=lambda: told.append(1)):
            done = await inbox.close(one, [ToClose(T, runs[T])])
            check(done.closed == (T,) and not done.stayed and 59 < done.undo_until - time.time() <= 60, "closed, with a minute for Undo", done)
            check(closed_at(bot) is not None and told, "in every list at once")
            on_disk = StateStore(bot._store._file, bot._store._results_dir)
            check(closed_at(SimpleNamespace(_store=on_disk)) == closed_at(bot) and one in owner_marks.closings(on_disk)
                  and on_disk.get_app_send(one), "and all of it is on disk before the answer")
            inbox.tick()
            await settle()
            check(calls == [], "Discord does not hear of it yet")
            check(await inbox.close(one, [ToClose(T, runs[T])]) == done, "the same request again gets the same answer")
            check(await refused(inbox.close(one, [ToClose(OTHER, runs[OTHER])])) == "bad_request", "its id is good for nothing else")
            check(await inbox.undo_close(one) == (T,) and closed_at(bot) is None, "Undo: as it was")
            check(await inbox.undo_close(one) == (T,), "also when it is asked twice")
            await carried(inbox)
            check(calls == [] and closed_at(bot) is None, "and nothing comes of it later")
            check(await refused(inbox.undo_close(new_id())) == "stale", "an Undo of nothing")
        check([e for e in log.events if e["kind"] == "tap"] == [], "and the conversation has nothing about it")

    async with running():
        bot, inbox, runs = world()
        owner_marks.put(bot._store, T, closed_at=5.0)
        one = new_id()
        await inbox.close(one, [ToClose(T, runs[T])])
        await inbox.undo_close(one)
        check(closed_at(bot) == 5.0, "an earlier close is put back exactly")


async def test_carried_out() -> None:
    print("\nAfter the minute")
    async with running():
        bot, inbox, runs = world()
        one = new_id()
        bot._store.put_recap(T, {"msg_id": "90", "posted_at": time.time(), "open_items": [], "instance_id": runs[T]})
        with handled() as calls:
            await inbox.close(one, [ToClose(T, runs[T])])
            at = closed_at(bot)
            await carried(inbox)
            check([c[1:] for c in calls] == [(recap.CLOSE_ACTION, runs[T], "90")] and calls[0][0].is_owner, "Discord's own Close is pressed", calls)
            check(calls[0][0].tapped_at == at, "with the moment of the tap", calls[0][0].tapped_at)
            await carried(inbox)
            check(len(calls) == 1, "once")
            check(await refused(inbox.undo_close(one)) == "stale" and closed_at(bot) == at, "and an Undo is too late")
            again = await inbox.close(one, [ToClose(T, runs[T])])
            check(again.closed == (T,) and again.undo_until is None and len(calls) == 1, "the request once more closes nothing twice", again)
        with later(app_closing._KEPT_SECS + 100):
            await inbox._carry_out()
        check(owner_marks.closings(bot._store) == {}, "the record goes after a day")
        check((await inbox.close(one, [ToClose(T, runs[T])])).closed == (T,), "and its id is still known")

    async with running():
        bot, inbox, runs = world()
        await inbox.close(new_id(), [ToClose(T, runs[T])])
        # A restart: the state from disk, and a new inbox over it.
        after = bot_with(store=StateStore(bot._store._file, bot._store._results_dir))
        after._ready_event = asyncio.Event()
        reborn = AppInbox(after)
        with handled() as calls:
            await carried(reborn)
            check(calls == [], "after a restart it waits for the threads to be known")
            after._ready_event.set()
            await carried(reborn)
            check([c[2] for c in calls] == [runs[T]], "and is carried out then", calls)

    async with running():
        bot, inbox, runs = world()
        held, calls = asyncio.Event(), []
        await inbox.close(new_id(), [ToClose(T, runs[T]), ToClose(OTHER, runs[OTHER])])

        async def press(tid: str, *_a: object, **_k: object) -> None:
            calls.append(tid)
            await held.wait()

        inbox._press = press
        with later():
            for _ in range(3):
                inbox.tick()
                await asyncio.sleep(0.05)
        check(calls == [T], "Discord may take its time: never two at once", calls)
        held.set()
        await settle()
        check(calls == [T, OTHER], "and the next one follows", calls)

    async with running():
        bot, inbox, runs = world()
        await inbox.close(new_id(), [ToClose(T, runs[T]), ToClose(OTHER, runs[OTHER])])

        async def breaks(tid: str, *_a: object, **_k: object) -> None:
            calls.append(tid)
            if tid == T:
                raise RuntimeError("no")

        calls.clear()
        inbox._press = breaks
        await carried(inbox)
        check(calls == [T, OTHER], "one that goes wrong does not hold up the next", calls)


async def test_every_minute() -> None:
    print("\nIn the loop of the bot")
    tree = ast.parse((Path(__file__).resolve().parents[1] / "bot" / "app.py").read_text(encoding="utf-8"))
    loop = next(n for n in ast.walk(tree) if isinstance(n, ast.AsyncFunctionDef) and n.name == "auto_save_loop")
    mine = [n for n in ast.walk(loop) if isinstance(n, ast.Try) and "app_inbox.tick()" in ast.unparse(n)]
    check([ast.unparse(line) for n in mine for line in n.body] == ["app_inbox.tick()"],
          "a save or a notice that fails does not hold it up", [ast.unparse(n) for n in mine])


async def test_newer() -> None:
    print("\nSomething newer")
    async with running():
        for what in ("last_turn_at", "last_human_at"):
            bot, inbox, runs = world()
            with handled() as calls:
                await inbox.close(new_id(), [ToClose(T, runs[T])])
                setattr(bot._forums.infos[T], what, time.time() + 5)
                await carried(inbox)
                check(calls == [], f"{what} is after the close: it stays open")

        bot, inbox, runs = world()
        one = new_id()
        with handled() as calls:
            await inbox.close(one, [ToClose(T, runs[T])])
            check_run = ran(bot, branch=None, status=InstanceStatus.RUNNING)
            tracks(bot, check_run)
            await carried(inbox)
            check(calls == [] and owner_marks.closings(bot._store)[one]["left"] == [T], "a run goes on: it waits for the next minute")
            live_state._entries.clear()
            tracks(bot)
            check_run.status, check_run.nothing_new = InstanceStatus.COMPLETED, True
            bot._store.update_instance(check_run)
            await carried(inbox)
            check([c[2] for c in calls] == [runs[T]], "a check without news: closed after all", calls)

        bot, inbox, runs = world()
        one = new_id()
        with handled() as calls:
            await inbox.close(one, [ToClose(T, runs[T])])
            owner_marks.put(bot._store, T, closed_at=time.time() + 1)   # what Close in Discord does
            await carried(inbox)
            check(calls == [] and await refused(inbox.undo_close(one)) == "stale", "closed in Discord meanwhile: done, and not twice")

        bot, inbox, runs = world(third=True)
        one = new_id()
        with handled() as calls:
            await inbox.close(one, [ToClose(T, runs[T]), ToClose(THIRD, runs[THIRD])])
            in_discord = time.time() + 1
            owner_marks.put(bot._store, T, closed_at=in_discord)
            check(await inbox.undo_close(one) == (THIRD,) and closed_at(bot) == in_discord and closed_at(bot, THIRD) is None,
                  "one of two closed in Discord: Undo has the other back, and says so")
            check(await inbox.undo_close(one) == (THIRD,), "and says the same to an app that lost the answer")

        bot, inbox, runs = world()
        with handled() as calls:
            await inbox.close(new_id(), [ToClose(T, runs[T])])
            del bot._forums.infos[T]
            await carried(inbox)
            check(calls == [], "the thread is gone")


async def test_several() -> None:
    print("\nSeveral at once")
    async with running():
        bot, inbox, runs = world(third=True)
        tracks(bot, ran(bot, branch=None, session=f"sess-{OTHER}", status=InstanceStatus.RUNNING), thread=OTHER)
        one = new_id()
        with handled() as calls:
            done = await inbox.close(one, [ToClose(tid, runs[tid]) for tid in (T, OTHER, THIRD)] + [ToClose("999", "x")])
            check(done.closed == (T, THIRD), "those that can be", done)
            check([(s.thread_id, s.why) for s in done.stayed] == [(OTHER, "It is working"), ("999", "It is not there any more")], "the rest stays, with why", done.stayed)
            check(await inbox.undo_close(one) == (T, THIRD) and closed_at(bot) is closed_at(bot, THIRD) is None, "one Undo for all of them")
            one = new_id()
            await inbox.close(one, [ToClose(T, runs[T]), ToClose(THIRD, runs[THIRD])])
            await carried(inbox)
            check([c[0].channel_id for c in calls] == [T, THIRD], "each is closed in Discord", calls)
        live_state._entries.clear()

    async with running():
        bot, inbox, runs = world()
        queued("a1")
        check(not (done := await inbox.close(new_id(), [ToClose(T, runs[T])])).closed and done.stayed[0].why == "It goes on by itself",
              "a start that waits stays", done)
        check(owner_marks.closings(bot._store) == {} and done.undo_until is None, "and then nothing is written")
        check(await refused(inbox.act(T, new_id(), "close", runs[T])) == "stale", "an older page hears that as before")

    async with running():
        bot, inbox, runs = world()
        built(bot)
        with_branch = ran(bot).id
        done = await inbox.close(new_id(), [ToClose(T, with_branch), ToClose(OTHER, runs[OTHER])])
        check(done.closed == (OTHER,) and [s.why for s in done.stayed] == ["Its branch is not merged yet"], "a branch with work stays", done)
        done = await inbox.close(new_id(), [ToClose(T, with_branch, confirmed=True)])
        check(done.closed == (T,), "unless the owner was told", done)
        check(await refused(inbox.close(new_id(), [])) == "bad_request"
              and await refused(inbox.close(new_id(), [ToClose(str(n), "x") for n in range(app_closing.MANY_MAX + 1)])) == "bad_request",
              "none, and too many")
        check((await inbox.close(new_id(), [ToClose(OTHER, "t-0")])).stayed[0].why == "Something changed in it in the meantime", "from an older page")


async def test_disk() -> None:
    print("\nThe disk is full")
    async with running():
        bot, inbox, runs = world()
        owner_marks.put(bot._store, T, closed_at=5.0)

        def full(*_a: object, **_k: object) -> None:
            raise OSError("No space left on device")

        one = new_id()
        with patched(bot._store, put_app_send=full):
            try:
                await inbox.close(one, [ToClose(T, runs[T])])
                check(False, "it says so")
            except OSError:
                check(closed_at(bot) == 5.0 and owner_marks.closings(bot._store) == {}, "nothing is closed, and it says so")
        check((await inbox.close(one, [ToClose(T, runs[T])])).closed == (T,), "and the same tap can be tried again")


async def test_many() -> None:
    print("\nA family of 300")
    async with running():
        bot, inbox, _ = world()
        many = [str(5000 + n) for n in range(300)]
        for tid in many:
            bot._forums.infos[tid] = ThreadInfo(thread_id=tid, session_id=f"sess-{tid}", topic="t", _title_generated=True)
        asked = [ToClose(tid, ran(bot, branch=None, session=f"sess-{tid}").id) for tid in many]
        began, slowest = time.perf_counter(), 0.0
        one = new_id()
        done = await inbox.close(one, asked)
        slowest = time.perf_counter() - began
        check(len(done.closed) == 300 and slowest < 1.5, "is closed quickly", round(slowest, 2))
        print(f"        {slowest * 1000:.0f} ms")
        check(len(await inbox.undo_close(one)) == 300 and closed_at(bot, many[-1]) is None, "and undone")


TESTS = [test_undo, test_carried_out, test_every_minute, test_newer, test_several, test_disk, test_many]


async def main() -> None:
    for test in TESTS:
        try:
            await test()
        except Exception:
            traceback.print_exc()
            check(False, f"{test.__name__} ran to its end")


if __name__ == "__main__":
    try:
        asyncio.run(main())
        print(f"\n{'FAIL' if FAILS else 'OK'}: {len(FAILS)} failure(s)")
        for label in FAILS:
            print(f"  - {label}")
    finally:
        shutil.rmtree(TMP, ignore_errors=True)
    sys.exit(1 if FAILS else 0)
