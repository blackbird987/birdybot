"""Regression test for what the owner said in a thread (docs/design/discord-away.md).

The judge, the plan check and the recap read the owner's words from the event log
when it can prove it has all of them, and else from Discord. Pinned here: both
give the same lines for every shape a message can have, every way to miss a
message makes the log unproven, and with neither to ask the judge holds. The
gateway itself, with a real drop and a real restart, is in
``test_discord_away.py``.

The real inbox, door, event log and ``on_message`` run here, on the stand-ins of
``test_app_inbox.py``. Every key is fake, every file is a temp file.

Run: python scripts/test_owner_words.py
Exit 0 = all pass, exit 1 = failures.
"""

from __future__ import annotations

import _bootstrap  # noqa: F401

import asyncio
import contextlib
import logging
import shutil
import sqlite3
import sys
import time
import traceback
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import aiohttp  # noqa: E402
import test_app_inbox as world  # noqa: E402
from test_app_inbox import KEY, NAMES, OWNER_ID, TWO, WORDS, Attachment, check, new_id, settle  # noqa: E402

from bot import config  # noqa: E402
from bot.app_server.inbox import File  # noqa: E402
from bot.discord import mirror, secret_door  # noqa: E402
from bot.discord.adapter import DiscordMessenger  # noqa: E402
from bot.discord.app_inbox import AppInbox  # noqa: E402
from bot.discord.forums import PRIME_INCOMPLETE, ForumManager  # noqa: E402
from bot.engine import judge, owner_words, pending  # noqa: E402
from bot.store import event_log  # noqa: E402

GUEST_ID = 5


def fresh() -> str:
    """The id of a thread that Discord makes two minutes from now."""
    return str(int((time.time() + 120) * 1000 - 1420070400000) << 22)


async def answers() -> bool:
    return True


def listen() -> None:
    """A new gateway session, and ``on_message`` takes what comes."""
    owner_words.note_new_session()
    owner_words.note_listening(answers)


@contextlib.asynccontextmanager
async def conversation(*, listening: bool = True):
    """A thread made while the bot listens, with both ways to read it."""
    world.T = fresh()
    owner_words._ear = owner_words._Ear()
    async with world.running() as log:
        config.EVENT_LOG_FILE = log.path
        bot = world.new_bot()
        bot._in_scope = lambda *_a: True
        bot._check_access = lambda uid, **_kw: world.AccessResult(allowed=uid != 66, is_owner=uid == OWNER_ID)
        thread = bot.threads[world.T]
        if listening:
            listen()
        messenger = DiscordMessenger.__new__(DiscordMessenger)
        messenger._bot = SimpleNamespace(_store=bot._store, _is_owner=lambda id_: id_ == OWNER_ID)
        messenger._resolve_channel = AsyncMock(return_value=thread)

        async def typed(text: str, *files: Attachment, by: int = OWNER_ID) -> None:
            message = thread.typed(text, *files)
            message.author.id, message.author.bot = by, False
            message.guild = thread.guild
            await bot.on_message(message)
            await settle()

        yield SimpleNamespace(bot=bot, thread=thread, inbox=AppInbox(bot), messenger=messenger, typed=typed, tid=world.T)


async def from_log(c) -> list[str] | None:  # noqa: ANN001
    found = await owner_words._from_log(c.tid, must_be_complete=True)
    return found.messages if found else None


def away(c) -> None:  # noqa: ANN001
    c.messenger._resolve_channel = AsyncMock(side_effect=aiohttp.ClientConnectionError("away"))


async def same(c, label: str, count: int) -> None:  # noqa: ANN001
    await settle()
    log, discord_ = await from_log(c), await c.messenger.owner_messages(c.tid)
    check(log == discord_ and log is not None and len(log) == count, label, (log, discord_))


# --- The same words, line by line ---------------------------------------------


async def test_same_words() -> None:
    print("\nThe same words from both")
    async with conversation() as c:
        await same(c, "nothing said yet", 0)
        await c.typed(f"  {WORDS}: carry on.\n\nsecond line  ")
        await same(c, "typed in Discord", 1)
        await c.inbox.say(c.tid, new_id(), "sent from the app")
        await same(c, "sent from the app", 2)
        long = "\n".join(f"line number {n:03} of a long one" for n in range(200))
        await c.inbox.say(c.tid, new_id(), long)
        await settle()
        log, there = await from_log(c), await c.messenger.owner_messages(c.tid)
        check([w.split() for w in log] == [w.split() for w in there] and len(log) == 3 and log[2] == long,
              "a long one, whole (only the log keeps the line breaks at a cut)", (log[2][:60], there[2][:60]))

    async with conversation() as c:
        await c.inbox.say(c.tid, new_id(), "", (), TWO)
        await same(c, "pictures without a word", 1)
        check((await from_log(c)) == [f"[attached: {', '.join(NAMES)}]"], "by their names")
        await c.inbox.say(c.tid, new_id(), "look at these", (), TWO)
        await same(c, "pictures with words", 2)
        await c.inbox.say(c.tid, new_id(), "read it", (), (), [File(b"some plain notes", "notes.txt")])
        await same(c, "a file", 3)
        await c.typed("and this", Attachment("plan.txt", b"first do this"))
        await same(c, "a file typed in Discord", 4)
        await c.typed("", Attachment("alone.txt", b"only a file"))
        await same(c, "a file alone", 5)

    async with conversation() as c:
        with world.listening():
            await c.inbox.say(c.tid, new_id(), "typed", world.clips("the first clip", "the second"))
            await c.inbox.say(c.tid, new_id(), "my other words", world.clips("own clip", "said about it"), remarks=world.three("Dry it", 1, "Drop this"))
        await settle()
        log, there = await from_log(c), await c.messenger.owner_messages(c.tid)
        plain = [" ".join(w.replace("[Voice message] ", "").split()) for w in there]
        check([" ".join(w.split()) for w in log] == plain and len(log) == 2,
              "spoken words and remarks (only Discord says which were spoken)", (log, there))
        world.offer(c.bot, c.tid)
        await c.inbox.pick(c.tid, new_id(), "choice:q-1:1")
        await settle()
        check(len(await from_log(c)) == len(await c.messenger.owner_messages(c.tid)) == 2, "an answer picked from a list counts in neither")

    async with conversation() as c:
        await c.thread.send(f"{mirror.MARKER}\nmerge it, the session said")
        await c.thread.send("an answer")
        event_log.record("message", c.tid, "an answer", actor="bot", message_id="1")
        await same(c, "what the bot posts does not count, also when it looks sent", 0)
        event_log.record("inbound", c.tid, "a prompt the bot made", actor="system", data={"prompt": True})
        event_log.record("inbound", c.tid, "whose is this", actor="owner", data={"unattributed": True}, message_id="2")
        event_log.record("inbound", c.tid, "a test", actor="owner", data={"test_webhook": True}, message_id="3")
        event_log.record("inbound", c.tid, "from a form", actor="owner")
        await same(c, "nor what the bot, a test or a form put in the log", 0)
        await c.typed("a guest's words", by=GUEST_ID)
        await same(c, "nor a guest", 0)
        await c.typed("the owner's")
        await same(c, "the owner after them does", 1)

    async with conversation() as c:
        await c.typed(f"use {KEY} for this")
        log, there = await from_log(c), await c.messenger.owner_messages(c.tid)
        check(KEY not in str(log) + str(there), "a key is in neither")


async def test_waiting() -> None:
    print("\nA message that waits")
    world.T = fresh()
    owner_words._ear = owner_words._Ear()
    async with world.at_work() as s:
        config.EVENT_LOG_FILE = s.log.path
        listen()
        messenger = DiscordMessenger.__new__(DiscordMessenger)
        messenger._bot = SimpleNamespace(_store=s.bot._store, _is_owner=lambda id_: id_ == OWNER_ID)
        messenger._resolve_channel = AsyncMock(return_value=s.bot.threads[world.T])
        c = SimpleNamespace(tid=world.T, messenger=messenger)
        entry = await world.waits(s, "the old words")
        check((await from_log(c))[-1] == "the old words", "counts while it waits")
        await s.inbox.change(world.T, new_id(), entry.id, entry.revision, "the new words")
        await asyncio.sleep(0.05)
        log, there = await from_log(c), await messenger.owner_messages(world.T)
        check(log == there == ["the first", "the new words"], "changed: only the new words", (log, there))
        other = await world.waits(s, "never mind this")
        await s.inbox.act(world.T, new_id(), "cancel_waiting", other.id)
        await asyncio.sleep(0.05)
        log, there = await from_log(c), await messenger.owner_messages(world.T)
        check(log == there == ["the first", "the new words"], "taken back: gone from both", (log, there))
        check(pending.everything() != [], "(the changed one still waits)")


# --- When the log may be used -------------------------------------------------


async def test_proof() -> None:
    print("\nWhat makes the log unproven")

    async with conversation() as c:
        await c.typed("don't merge this yet")
        check(await from_log(c) == ["don't merge this yet"], "listening since before the thread: proven")
        away(c)
        check(await owner_words.read(c.messenger, c.tid) == ["don't merge this yet"], "and then Discord is not needed")

        owner_words.note_lost()
        check(await from_log(c) is None, "the gateway is gone: not proven")
        check(await owner_words.read(c.messenger, c.tid) is None, "and with Discord away there is no answer")
        some = await owner_words.read_some(c.messenger, c.tid)
        check(some is not None and some.messages == ["don't merge this yet"] and not some.complete, "who may use a part gets it as one", some)
        owner_words.note_resumed()
        check(await from_log(c) == ["don't merge this yet"], "resumed: proven again")
        listen()
        # The thread is from "in two minutes", so the new session has to be too.
        owner_words._ear.since = time.time() + 300
        check(await from_log(c) is None, "a new session in the middle of the thread: not proven")

    async with conversation() as c:
        await c.typed("one")
        owner_words._ear.answers = AsyncMock(return_value=False)
        check(await from_log(c) is None, "the gateway does not answer: not proven")
        owner_words._ear.answers = AsyncMock(side_effect=ConnectionError("closing"))
        check(await from_log(c) is None, "nor when asking it fails")

    async with conversation() as c:
        await c.typed("one")
        event_log.record("gap", "", actor="system", data={"events": 1})
        check(await from_log(c) is None, "events were dropped: not proven")

    async with conversation() as c:
        await c.typed("one")
        event_log.record("inbound", c.tid, "", actor="owner", message_id="9", data={"purged": True})
        check(await from_log(c) is None, "something of theirs was removed: not proven")

    async with conversation() as c:
        await c.typed("one")
        before = world.T
        world.T = c.tid = str(int((time.time() - 30) * 1000 - 1420070400000) << 22)
        check(await from_log(c) is None, "a thread from before the bot listened: not proven")
        world.T = before

    async with conversation(listening=False) as c:
        await c.typed("one")
        check(await from_log(c) is None, "never listened: not proven")

    async with conversation() as c:
        await c.typed("one")
        # Written by an earlier process, while this one has not listened yet.
        owner_words._ear = owner_words._Ear()
        check(await from_log(c) is None, "a mark from an earlier process is not this one's")

    async with conversation() as c:
        await c.typed("one")
        slow = event_log.settled
        event_log.settled = lambda _secs: False
        try:
            check(await from_log(c) is None, "what is queued can't be written in time: not proven")
        finally:
            event_log.settled = slow

    async with conversation() as c:
        await c.typed("one")
        event_log.stop(5)
        check(await from_log(c) is None, "the log is off: not proven")


async def test_no_event() -> None:
    """Every way out of ``on_message`` without an event keeps the thread unproven."""
    print("\nA message that got no event")
    async with conversation() as c:
        await c.typed("first")
        with world.patched(secret_door, screen_message=AsyncMock(side_effect=RuntimeError("bug"))):
            await c.typed("don't merge")
        check(await from_log(c) is None, "the door broke")
        check((await owner_words.read(c.messenger, c.tid))[-1] == "don't merge", "and Discord has it")
    async with conversation() as c:
        with world.patched(secret_door, screen_message=AsyncMock(return_value=secret_door.DoorResult(text=None, proceed=False))):
            await c.typed("is this a key")
        check(await from_log(c) is None, "the door holds it")
    async with conversation() as c:
        await c.typed("")
        check(await from_log(c) is None, "nothing to send")
    async with conversation() as c:
        await c.typed("not allowed", by=66)
        check(await from_log(c) is None, "nobody the bot listens to (then Discord decides)")
    async with conversation() as c:
        c.bot._in_scope = lambda *_a: False
        await c.typed("elsewhere")
        check(await from_log(c) is None, "a place the bot does not handle")


async def test_judge_holds() -> None:
    print("\nThe judge")
    async with conversation(listening=False) as c:
        await c.typed("don't merge this yet")
        ctx = SimpleNamespace(messenger=c.messenger, channel_id=c.tid)
        away(c)
        verdict, run, _ = await judge._judge_branch(ctx, SimpleNamespace())
        check(run is None and "could not be read" in str(verdict), "holds when neither can tell", verdict)


async def test_bad_log() -> None:
    print("\nA log that can't be read")
    async with conversation() as c:
        await c.typed("one")
        event_log.settled(5)
        keep = config.EVENT_LOG_FILE
        config.EVENT_LOG_FILE = keep.with_name("nothing.db")
        check(await owner_words.read(c.messenger, c.tid) == ["one"], "no file: Discord")
        bad = keep.with_name("bad.db")
        bad.write_bytes(b"this is no database" * 100)
        config.EVENT_LOG_FILE = bad
        check(await owner_words.read(c.messenger, c.tid) == ["one"], "a broken file: Discord")
        config.EVENT_LOG_FILE = keep
        with sqlite3.connect(keep) as conn:
            check(conn.execute("SELECT COUNT(*) FROM events").fetchone()[0] >= 2, "and nothing was written by reading")


# --- The briefing ---------------------------------------------------------------


async def test_briefing() -> None:
    print("\nThe briefing of a new session")

    def manager(c, fetch) -> ForumManager:  # noqa: ANN001
        made = ForumManager.__new__(ForumManager)
        made._client = SimpleNamespace(user=SimpleNamespace(id=world.BOT_ID))
        made._store, made._prime_cache, made.current_message_gone = c.bot._store, {}, set()
        made.thread_to_project = lambda _t: (None, SimpleNamespace(session_id=None, topic="t"))
        made._get_or_fetch = fetch
        return made

    def blocks(out: str) -> list[str]:
        return [b.split("\n", 1)[1].split("\nPRIOR-")[0] for b in out.split("kind=")[1:]]

    async with conversation() as c:
        await c.typed("the first thing")
        await c.thread.send("an answer to it")
        event_log.record("message", c.tid, "an answer to it", actor="bot", message_id="71")
        await c.inbox.say(c.tid, new_id(), "the second thing")
        event_log.record("message", c.tid, "what another machine said", actor="bot", data={"untrusted": True}, message_id="72")
        await c.typed("words of a guest", by=GUEST_ID)
        await c.inbox.say(c.tid, new_id(), "the one being handled now")
        await settle()
        gone = AsyncMock(side_effect=aiohttp.ClientConnectionError("away"))
        out = await manager(c, gone).build_prime_briefing(c.tid) or ""
        check(blocks(out) == ["t", "the first thing", "the second thing", "an answer to it…"], "comes from the log, without the message of this moment", out)
        check("another machine" not in out and "guest" not in out, "and without what strangers said")
        check(PRIME_INCOMPLETE not in out, "proven: no word about it")
        owner_words.note_lost()
        made = manager(c, gone)
        out = await made.build_prime_briefing(c.tid) or ""
        check(PRIME_INCOMPLETE in out and "the first thing" in out and not made._prime_cache, "not proven: it says so, and it is not kept", out)
        out = await manager(c, AsyncMock(return_value=c.thread)).build_prime_briefing(c.tid) or ""
        check("words of a guest" in out and PRIME_INCOMPLETE not in out, "with Discord there it comes from Discord, as before", out)
        check(await manager(c, AsyncMock(return_value=None)).build_prime_briefing(c.tid) is None, "a thread that is gone has none")
        event_log.stop(5)
        check(await manager(c, gone).build_prime_briefing(c.tid) is None, "without a log there is none, and no fault")


TESTS = [test_same_words, test_waiting, test_proof, test_no_event, test_judge_holds, test_bad_log, test_briefing]


async def main() -> None:
    for test in TESTS:
        try:
            await test()
        except Exception:
            traceback.print_exc()
            check(False, f"{test.__name__} ran to its end")


if __name__ == "__main__":
    logging.getLogger("bot").setLevel(logging.ERROR)
    try:
        asyncio.run(main())
    finally:
        shutil.rmtree(world.TMP, ignore_errors=True)
    print(f"\n{'FAIL' if world.FAILS else 'OK'}: {len(world.FAILS)} failure(s)")
    for label in world.FAILS:
        print(f"  - {label}")
    sys.exit(1 if world.FAILS else 0)
