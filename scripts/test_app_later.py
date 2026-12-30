"""Harness: putting several sessions off at once from the own app, and what
comes back when the owner's list is short.

One session put off is in test_app_inbox.py, the records in test_waiting.py, the
count and who comes back in test_app_server.py.

Run: python scripts/test_app_later.py
"""

from __future__ import annotations

import _bootstrap  # noqa: F401

import asyncio
import shutil
import sys
import time
import traceback
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import MagicMock

import test_app_inbox as base
from test_app_closing import THIRD, world
from test_app_inbox import OTHER, T, TMP, check, new_id, patched, ran, refused, running, settle, tracks

from bot.app_server import offers
from bot.discord import app_later
from bot.discord.app_inbox import AppInbox
from bot.engine import snooze, waiting
from bot.store.state import StateStore

FAILS = base.FAILS
HOUR = 3600.0


def asking(third: bool = True):  # noqa: ANN201
    """Three sessions that wait for an answer."""
    bot, inbox, runs = world(third=third)
    for tid in runs:
        bot._forums.infos[tid].last_turn_at = time.time() - HOUR
    return bot, inbox, runs


def saves(store: StateStore) -> tuple[list, object]:
    """Every write to disk while patched."""
    seen: list = []
    real = store.save
    return seen, patched(store, save=lambda *a, **k: (seen.append(k), real(*a, **k))[1])


async def test_several() -> None:
    print("\nSeveral at once")
    async with running() as log:
        bot, inbox, _ = asking()
        store, one, changed = bot._store, new_id(), MagicMock()
        until = time.time() + HOUR
        written, watched = saves(store)
        with patched(waiting, _listener=changed), watched:
            done = await inbox.put_off(one, [T, OTHER, THIRD, T], until)
            check(done.put == (T, OTHER, THIRD) and not done.stayed and done.until == until, "all of them, each once", done)
            check(len(written) == 1 and changed.call_count == 1, "with one save, and the lists drawn once", written)
            check(await inbox.put_off(one, [T, OTHER, THIRD], until + 60) == done and changed.call_count == 1, "the same request again changes nothing")
            check(await refused(inbox.put_off(one, [T, OTHER], until)) == "bad_request", "its id is good for nothing else")
            on_disk = StateStore(store._file, store._results_dir)
            check(set(on_disk.list_snoozes()) == {T, OTHER, THIRD} and on_disk.get_app_send(one), "it is on disk")
            back = await inbox.put_off(new_id(), [T, OTHER, THIRD], None)
            check(back.put == (T, OTHER, THIRD) and back.until is None and store.list_snoozes() == {}, "and one Undo has them all back", back)
        await settle()
        check(not log.turns and not log.events, "nothing is said anywhere")

        snooze.put_off(store, T, until + 9 * HOUR, now=time.time() - 2 * HOUR, short=True)
        was = dict(store.get_snooze(T))
        await inbox.put_off(two := new_id(), [T], until)
        check("short" not in store.get_snooze(T) and store.get_snooze(T)["until"] == until, "one that waited for a short list can get a time", two)

        store.put_snooze(T, was, now=time.time())
        store.put_snooze(OTHER, None, now=time.time())

        def full(*_a: object, **_k: object) -> None:
            raise OSError("No space left on device")

        with patched(store, put_app_send=full):
            try:
                await inbox.put_off(new_id(), [T, OTHER], until)
                check(False, "a full disk is said")
            except OSError:
                check(store.get_snooze(T) == was and store.get_snooze(OTHER) is None, "with a full disk nothing is put off")


async def test_stays() -> None:
    print("\nThose that can't be")
    async with running():
        bot, inbox, _ = asking()
        until = time.time() + HOUR
        tracks(bot, ran(bot))
        bot._forums.infos[OTHER].last_turn_at = None
        done = await inbox.put_off(one := new_id(), [T, OTHER, THIRD, "5"], until)
        check(done.put == (THIRD,), "one that works, one that asks nothing and one that is gone stay", done)
        check({s.thread_id: s.why for s in done.stayed} == {T: offers.WORKING, OTHER: "Nothing in it waits for you", "5": app_later.GONE},
              "each with its reason", done.stayed)
        again = await inbox.put_off(one, [T, OTHER, THIRD, "5"], until)
        check(again.put == (THIRD,) and len(again.stayed) == 3, "an app that lost the answer gets the same ones", again)
        none = await inbox.put_off(two := new_id(), [T, OTHER], until)
        check(not none.put and bot._store.get_app_send(two) is None, "when none can be, nothing is written")
        alone = await inbox.put_off(new_id(), [OTHER], until)
        check(not alone.put and [s.why for s in alone.stayed] == ["Nothing in it waits for you"] and bot._store.get_snooze(OTHER) is None,
              "picked alone it says so too", alone)
        store = bot._store
        store.add_wake("Go on", THIRD, (datetime.now(UTC) + timedelta(hours=2)).isoformat(), reason="the numbers are in")
        check((await inbox.put_off(new_id(), [THIRD], until + 60)).put == (THIRD,) and store.get_snooze(THIRD)["until"] == until + 60,
              "one that is put off gets another time, also when it goes on by itself as well")
        check(await refused(inbox.put_off(new_id(), [], until)) == "bad_request"
              and await refused(inbox.put_off(new_id(), [str(n) for n in range(app_later.MANY_MAX + 1)], until)) == "bad_request", "none, and too many")
        check(await refused(inbox.put_off(new_id(), [THIRD, OTHER], time.time() + 15 * 86_400)) == "bad_request", "nor longer than two weeks")


class Server:
    """What the pages are made from: here only who may come back."""

    def __init__(self) -> None:
        self.ready: list[str] = []
        self.asked = self.dropped = 0

    async def ask(self, question):  # noqa: ANN001, ANN201
        self.asked += 1
        await asyncio.sleep(0)
        return question(SimpleNamespace(back_when_short=lambda: self.ready))

    def drop(self) -> None:
        self.dropped += 1


async def test_when_short() -> None:
    print("\nWhen the list is short")
    async with running():
        bot, inbox, _ = asking()
        store, now, server = bot._store, time.time(), Server()
        await inbox.put_off(new_id(), [T], now + HOUR, when_short=True)
        check(store.get_snooze(T)["short"] is True and store.get_snooze(T)["until"] - now > 13.9 * 86_400, "it has two weeks as its latest moment")
        inbox.tick()
        await settle()
        check(store.get_snooze(T)["until"] > now, "without the server only that counts")

        inbox.source, server.ready = server, [T]
        inbox.tick()
        await settle()
        check(server.asked == 0, "within the minute for Undo nothing is even asked")
        for tid, ago in ((T, 2 * HOUR), (OTHER, 5 * HOUR), (THIRD, HOUR)):
            snooze.put_off(store, tid, snooze.latest(now - ago), now=now - ago, short=True)
        server.ready = []
        inbox.tick()
        await settle()
        check(server.asked == 1 and all(r["until"] > now + HOUR for r in store.list_snoozes().values()), "a long list leaves all away")
        server.ready, told = [THIRD, T, OTHER], []
        with patched(waiting, notify_changed=lambda: told.append(1)):
            inbox.tick()
            await settle()
        back = [tid for tid, r in store.list_snoozes().items() if r["until"] <= time.time()]
        check(back == [OTHER] and server.dropped == 1 and told == [1], "a short one gets the one that was away longest, and only that", back)
        on_disk = StateStore(store._file, store._results_dir)
        check(on_disk.get_snooze(OTHER)["short"] is True and on_disk.get_snooze(OTHER)["until"] <= time.time(), "which a restart knows")

        server.ready = [OTHER]
        inbox.tick()
        await settle()
        check(store.get_snooze(T)["until"] > now + HOUR, "an old look at the list brings back nothing else")

        # Taken back while the list was looked at.
        async def slow(question):  # noqa: ANN001, ANN202
            snooze.take_back(store, T, now=time.time())
            return [T]
        server.ask = slow
        held = dict(store.get_snooze(THIRD))
        inbox.tick()
        await settle()
        check(store.get_snooze(THIRD) == held and "short" not in store.get_snooze(T), "nor does one the owner took back in the meantime")


async def test_many() -> None:
    print("\nForty at once")
    async with running():
        bot, _, _ = asking()
        inbox = AppInbox(bot)
        from bot.discord.forums import ThreadInfo
        many = [str(5000 + n) for n in range(40)]
        for tid in many:
            bot._forums.infos[tid] = ThreadInfo(thread_id=tid, session_id=f"sess-{tid}", topic="t", _title_generated=True,
                                                last_turn_at=time.time() - HOUR)
            ran(bot, branch=None, session=f"sess-{tid}")
        began = time.perf_counter()
        done = await inbox.put_off(new_id(), many, time.time() + HOUR)
        took = time.perf_counter() - began
        check(len(done.put) == 40 and took < 0.5, "are put off quickly", (len(done.put), round(took, 2)))
        print(f"        {took * 1000:.0f} ms")


TESTS = [test_several, test_stays, test_when_short, test_many]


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
    finally:
        shutil.rmtree(TMP, ignore_errors=True)
    print(f"\n{'All checks passed.' if not FAILS else f'FAILED: {len(FAILS)}'}")
    for name in FAILS:
        print(f"  - {name}")
    sys.exit(1 if FAILS else 0)
