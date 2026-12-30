"""Harness: what the owner decides about a session from the own app that says
nothing in it (``bot/discord/app_marks.py``).

    python scripts/test_app_marks.py

A pin and a name are marks of the owner's: stored before anything answers and
kept through a restart. Discord never hears of a pin. A name wins from every
title the bot thinks of, and gets to Discord within the two edits it takes per
thread in ten minutes (``bot/discord/thread_names.py``). What the pages make of
them is in test_app_server.py, how the marks are kept in test_owner_marks.py.

The stand-ins are those of ``test_app_inbox``. No live bot, no Discord.
"""

from __future__ import annotations

import _bootstrap  # noqa: F401

import asyncio
import logging
import shutil
import sys
import time
import traceback
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import discord
import test_app_inbox as base
from test_app_closing import world
from test_app_inbox import OTHER, T, TMP, check, new_id, patched, refused, running, settle

from bot.app_server.inbox import SENT, NotSent
from bot.discord import app_marks, thread_names
from bot.discord import bot as bot_mod
from bot.discord.forums import ForumManager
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


def named(store: StateStore, tid: str = T) -> str | None:
    return owner_marks.of(store, tid).name


async def test_name() -> None:
    print("\nA name")
    async with running() as log:
        bot, inbox, _ = world()
        store, info, one = bot._store, bot._forums.infos[T], new_id()
        info._title_generated = False
        with patched(waiting, _listener=(told := MagicMock())):
            check(await inbox.rename(T, one, "  Tides\n of   2027 ") == SENT, "it is taken")
        check((named(store), info.topic, info._title_generated) == ("Tides of 2027",) * 2 + (True,),
              "as one line, for the lists and for whatever reads the title", (named(store), info.topic))
        check(told.call_count == 1, "and the lists in Discord are drawn again")
        on_disk = StateStore(store._file, store._results_dir)
        marks = owner_marks.of(on_disk, T)
        check(marks.name == "Tides of 2027" and marks.name_due and on_disk.get_app_send(one), "a restart knows it, and that Discord does not have it yet")
        await inbox.rename(T, new_id(), "Newer")
        await inbox.rename(T, one, "Tides of 2027")
        check(named(store) == "Newer", "a request that comes in twice does nothing the second time")
        await settle()
        check(not log.turns and not log.events, "nothing is said anywhere")

        for bad in ("", "  \n ", "x" * 81):
            check(await refused(inbox.rename(T, new_id(), bad)) == "bad_request", f"refused: {len(bad)} characters")
        check(await inbox.rename(T, new_id(), "x" * 80) == SENT, "80 is fine")
        check(await refused(inbox.rename("5", new_id(), "Tides")) == "not_found", "a session that is gone")


async def test_a_key_is_no_name() -> None:
    print("\nA key is not a name")
    key = "sk-ant-" + "api03-" + "Zq7Rt2Lm9Xw4Kp8Vb3Nc6Hd1Js5Fg0Ty" * 3
    lines: list[str] = []
    handler = logging.Handler()
    handler.emit = lambda record: lines.append(record.getMessage())
    logging.getLogger().addHandler(handler)
    try:
        async with running():
            bot, inbox, _ = world()
            store, one = bot._store, new_id()
            try:
                await inbox.rename(T, one, f"key {key}")
                check(False, "it is refused")
            except NotSent as exc:
                check(exc.code == "bad_request" and exc.message == app_marks.A_KEY and key not in str(exc), "it is refused, without repeating it")
            store.save(wait=True)
            check(named(store) is None and bot._forums.infos[T].topic == "t" and store.get_app_send(one) is None, "nothing is kept of it")
            check(key not in store._file.read_text() and not any(key in line for line in lines), "not in the state and not in the log")
    finally:
        logging.getLogger().removeHandler(handler)


async def test_name_on_a_full_disk() -> None:
    print("\nA name on a full disk")
    async with running():
        bot, inbox, _ = world()
        store, info, one = bot._store, bot._forums.infos[T], new_id()
        info._title_generated = False

        def full(*_a: object, **_k: object) -> None:
            raise OSError("No space left on device")

        with patched(store, save=full):
            try:
                await inbox.rename(T, one, "Tides")
                check(False, "it is said")
            except OSError:
                check(named(store) is None and (info.topic, info._title_generated) == ("t", False), "it is said, and it is called what it was")


class Post(discord.Thread):
    """A post that takes edits as Discord does."""

    def __init__(self, tid: str, name: str = "new-session", *, archived: bool = False) -> None:
        self.id, self.name, self.archived = int(tid), name, archived
        self.edits: list[dict] = []
        self.gate: asyncio.Event | None = None   # holds an edit of the name until it is set
        self.held = asyncio.Event()              # an edit has come that far

    async def edit(self, **fields):  # noqa: ANN003, ANN201
        assert not self.archived or set(fields) == {"archived"}, "50083"
        if self.gate is not None and "name" in fields:
            self.held.set()
            await self.gate.wait()
        self.edits.append(fields)
        self.name = fields.get("name", self.name)
        self.archived = fields.get("archived", self.archived)
        return self

    @property
    def names(self) -> list[str]:
        return [e["name"] for e in self.edits if "name" in e]


def in_discord(bot, *posts: Post) -> None:  # noqa: ANN001
    """The two threads as posts, with the real way to rename one."""
    there = {p.id: p for p in posts}
    forums = bot._forums
    forums._get_or_fetch = AsyncMock(side_effect=there.get)
    forums._rename_thread_keeping_sleep = lambda thread, name: ForumManager._rename_thread_keeping_sleep(forums, thread, name)
    bot._name_editing = set()
    thread_names._edits.clear()
    thread_names._late.clear()


async def test_name_gets_to_discord() -> None:
    print("\nDiscord follows")
    async with running():
        bot, inbox, _ = world()
        store, post = bot._store, Post(T)
        in_discord(bot, post)
        for name in ("One", "Two", "Three"):
            await inbox.rename(T, new_id(), name)
        check(post.edits == [], "nothing waits for it")
        await thread_names.settle(bot)
        check(post.names == ["Three"] and owner_marks.of(store, T).name_due is None, "only the newest name is sent", post.names)
        await thread_names.settle(bot)
        check(len(post.edits) == 1, "once")

        await inbox.rename(T, new_id(), "Four")
        await thread_names.settle(bot)
        await inbox.rename(T, new_id(), "Five")
        await thread_names.settle(bot)
        check(post.names == ["Three", "Four"], "the third within ten minutes waits", post.names)
        await inbox.rename(T, new_id(), "Six")
        restarted = StateStore(store._file, store._results_dir)
        check(owner_marks.of(restarted, T).name_due is not None, "and is still due after a restart")
        thread_names._edits[T] = [at - thread_names.PER_SECS for at in thread_names._edits[T]]
        await thread_names.settle(bot)
        check(post.names[2:] == ["Six"], "when there is room again it is the newest", post.names)

        in_discord(bot, asleep := Post(T, archived=True))
        await inbox.rename(T, new_id(), "Seven")
        await thread_names.settle(bot)
        check(asleep.name == "Seven" and asleep.archived, "a post that is put away gets it and stays away", asleep.edits)

        in_discord(bot)
        await inbox.rename(T, new_id(), "Eight")
        await thread_names.settle(bot)
        check(owner_marks.of(store, T).name_due is None and named(store) == "Eight", "one that is gone is not tried for ever")

        in_discord(bot, post)
        await inbox.rename(T, new_id(), "Nine")
        bot._forums._get_or_fetch = AsyncMock(side_effect=OSError("no network"))
        await thread_names.settle(bot)
        check(owner_marks.of(store, T).name_due is not None, "without a network it stays due")


async def test_name_given_up_on() -> None:
    print("\nDiscord takes too long")
    async with running():
        bot, inbox, _ = world()
        post = Post(T, archived=True)
        in_discord(bot, post)
        post.gate = asyncio.Event()
        await inbox.rename(T, new_id(), "Tides")
        with patched(thread_names, GIVE_UP_SECS=0.05):
            await thread_names.settle(bot)
        check(post.archived and post.names == [], "it is given up on, and the post is put away again", post.edits)
        check(owner_marks.of(bot._store, T).name_due is not None and not bot._name_editing, "and tried again later")

        second = Post(T)
        in_discord(bot, second)
        second.gate = asyncio.Event()
        running_edit = asyncio.create_task(thread_names.settle(bot))
        await asyncio.wait_for(second.held.wait(), 10)
        await inbox.rename(T, new_id(), "Newer")
        second.gate.set()
        await running_edit
        check(second.names == ["Tides"] and owner_marks.of(bot._store, T).name_due is not None, "a name given during the edit is still due")
        await thread_names.settle(bot)
        check(second.name == "Newer", "and follows")


async def test_sleep_mark_survives_a_failed_edit() -> None:
    print("\nA sleep mark that Discord did not take")
    async with running():
        bot, _inbox, _ = world()
        post = Post(T, "Tides")
        in_discord(bot, post)
        with patched(post, edit=AsyncMock(side_effect=OSError("no network"))):
            try:
                await thread_names.write(bot, post, sleeping=True)
                check(False, "whoever asked hears of it")
            except OSError:
                check(not bot._name_editing, "whoever asked hears of it")
        await thread_names.settle(bot)
        check(len(post.names) == 1 and post.name != "Tides", "it follows on the minute", post.names)
        await thread_names.settle(bot)
        check(len(post.names) == 1 and not thread_names._late, "once")

        in_discord(bot, slow := Post(T, "Tides"))
        slow.gate = asyncio.Event()
        edit = asyncio.create_task(thread_names.write(bot, slow, sleeping=True))
        await asyncio.wait_for(slow.held.wait(), 10)
        await thread_names.write(bot, slow, sleeping=False)
        edit.cancel()
        await asyncio.gather(edit, return_exceptions=True)
        check(thread_names._late == {T: False}, "what was asked for during the edit is newer", thread_names._late)


async def test_name_wins() -> None:
    print("\nThe owner's name wins")
    async with running():
        bot, inbox, _ = world()
        info, post = bot._forums.infos[T], Post(T)
        in_discord(bot, post)

        async def title(*_a: object, **_k: object) -> str:
            await inbox.rename(T, new_id(), "Mine, really!")
            return "What The Bot Made Of It"

        info._title_generated = False
        with patched(bot_mod, generate_title_text=title, read_ai_title=lambda _s: None):
            await bot_mod.ClaudeBot._generate_smart_title(bot, post, "prompt")
        check(post.names == ["Mine, really!"] and info.topic == "Mine, really!", "over a title that was being made", (post.names, info.topic))
        info._title_generated = False
        with patched(bot_mod, generate_title_text=(asked := AsyncMock(return_value="Title")), read_ai_title=lambda _s: None):
            await bot_mod.ClaudeBot._generate_smart_title(bot, post, "prompt")
        check(asked.await_count == 0 and info.topic == "Mine, really!", "and later none is made")

        post.name = "Changed by hand"
        await thread_names.write(bot, post, sleeping=True)
        check(post.name.endswith("Mine, really!") and post.name != "Mine, really!", "the sleep mark carries it", post.name)

        manager = SimpleNamespace(_store=bot._store, thread_to_project=bot._forums.thread_to_project, save_forum_map=lambda: None)
        await ForumManager.finalize_pending_thread(manager, T, post, "the first prompt")
        check(info.topic == "Mine, really!", "the first prompt does not take its place")


async def test_shared_budget() -> None:
    print("\nTwo edits in ten minutes, whatever they are for")
    async with running():
        bot, inbox, _ = world()
        post, other = Post(T, "Tides"), Post(OTHER, "Crane")
        in_discord(bot, post, other)
        check(await thread_names.write(bot, post, sleeping=True) and await thread_names.write(bot, post, sleeping=False), "asleep and awake again")
        await inbox.rename(T, new_id(), "Harbor")
        await thread_names.settle(bot)
        check(await thread_names.write(bot, post, sleeping=True) is False and len(post.edits) == 2, "then nothing more is sent", post.names)
        check(await thread_names.write(bot, other, sleeping=True), "another thread has its own two")
        thread_names._edits.clear()
        await thread_names.settle(bot)
        check(len(post.edits) == 3 and post.name.endswith("Harbor") and post.name != "Harbor",
              "one edit brings the name and the sleep mark that had to wait", post.names)
        check(await thread_names.write(bot, post, sleeping=True) and len(post.edits) == 3, "one that is right already costs nothing")


TESTS = [
    test_pin, test_no_word, test_full_disk, test_name, test_a_key_is_no_name, test_name_on_a_full_disk,
    test_name_gets_to_discord, test_name_given_up_on,
    test_sleep_mark_survives_a_failed_edit, test_name_wins, test_shared_budget,
]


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
