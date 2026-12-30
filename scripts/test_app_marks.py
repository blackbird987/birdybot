"""Harness: what the owner decides about a session from the own app that says
nothing in it (``bot/discord/app_marks.py``).

    python scripts/test_app_marks.py

A pin is a mark of the owner's: stored before anything answers, kept through a
restart, and Discord never hears of it. What the pages make of it is in
test_app_server.py, how the marks are kept in test_owner_marks.py.

The stand-ins are those of ``test_app_inbox``. No live bot, no Discord.
"""

from __future__ import annotations

import _bootstrap  # noqa: F401

import asyncio
import shutil
import sys
import time
import traceback
from unittest.mock import MagicMock

import test_app_inbox as base
from test_app_closing import world
from test_app_inbox import OTHER, T, TMP, check, new_id, patched, refused, running, settle

from bot.app_server.inbox import SENT
from bot.engine import owner_marks, snooze, waiting
from bot.store.state import StateStore

FAILS = base.FAILS


def pinned_at(store: StateStore, tid: str = T) -> float | None:
    return owner_marks.of(store, tid).pinned_at


async def test_pin() -> None:
    print("\nA pin")
    async with running() as log:
        bot, inbox, _ = world()
        store, one, now = bot._store, new_id(), time.time()
        before = bot._forums.infos[T].to_dict()
        check(await inbox.pin(T, one, True) == SENT and now <= pinned_at(store) <= time.time(), "it is kept, with its moment")
        at = pinned_at(store)
        await inbox.pin(OTHER, new_id(), True)
        await inbox.pin(T, new_id(), True)
        check(pinned_at(store) == at < pinned_at(store, OTHER), "pinning it again leaves it in its place")
        on_disk = StateStore(store._file, store._results_dir)
        check(pinned_at(on_disk) == at and on_disk.get_app_send(one), "a restart knows it")

        await inbox.pin(T, two := new_id(), False)
        check(pinned_at(store) is None and pinned_at(store, OTHER), "it can be let go, and the other stays")
        await inbox.pin(T, one, True)
        check(pinned_at(store) is None, "a request that comes in twice does nothing the second time")
        check(await refused(inbox.pin(OTHER, two, True)) == "bad_request", "its id is good for nothing else")
        check(await refused(inbox.pin("5", new_id(), True)) == "not_found", "a session that is gone")
        await settle()
        check(not log.turns and not log.events, "nothing is said anywhere")
        check(bot._forums.infos[T].to_dict() == before, "and nothing about the thread itself changes")


async def test_no_word() -> None:
    print("\nIt is no word in the session")
    async with running():
        bot, inbox, _ = world()
        store, now = bot._store, time.time()
        bot._forums.infos[T].last_turn_at = now - 7200
        snooze.put_off(store, T, now + 3600, now=now - 60)
        owner_marks.put(store, OTHER, closed_at=now - 60)
        held = dict(store.get_snooze(T))
        with patched(waiting, _listener=(told := MagicMock())):
            await inbox.pin(T, new_id(), True)
            await inbox.pin(OTHER, new_id(), True)
        check(store.get_snooze(T) == held, "one that is put off stays away")
        check(owner_marks.of(store, OTHER).closed_at == now - 60, "one that is closed stays closed")
        check(told.call_count == 0, "and no list in Discord is drawn again")


async def test_full_disk() -> None:
    print("\nA full disk")
    async with running():
        bot, inbox, _ = world()
        store, one = bot._store, new_id()

        def full(*_a: object, **_k: object) -> None:
            raise OSError("No space left on device")

        with patched(store, save=full):
            try:
                await inbox.pin(T, one, True)
                check(False, "it is said")
            except OSError:
                check(pinned_at(store) is None and store.get_app_send(one) is None, "it is said, and nothing is pinned")
        check(await inbox.pin(T, one, True) == SENT and pinned_at(store), "and the same request can be sent again")


TESTS = [test_pin, test_no_word, test_full_disk]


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
