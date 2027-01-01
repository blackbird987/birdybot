#!/usr/bin/env python3
"""The bot without Discord, counted by a scripted Discord (docs/design/discord-away.md).

    python scripts/test_discord_away.py            # everything
    python scripts/test_discord_away.py stand_in   # by part of a name

Each test is a process with a stand-in and a bot of its own, a few at a time: nearly
all of it is waiting, and one after another it takes more than five minutes.

The first tests are about the stand-in itself (`scripts/_scripted_discord.py`):
what it counts is only worth something when it acts as Discord does.
"""

from __future__ import annotations

import asyncio
import contextlib
import inspect
import json
import re
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import time
import traceback
import uuid
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import _bootstrap  # noqa: E402,F401
import aiohttp  # noqa: E402
from _scripted_discord import (  # noqa: E402
    A, B, BOT, C, FORUM, GUILD, LOBBY, OWNER, TOKEN, Discord, Machine, until)
from test_app_inbox import UNSURE  # noqa: E402
from test_cut_off_chains import VERIFY, after, plan, upto  # noqa: E402


# --- The stand-in itself -------------------------------------------------------

class Client:
    """The installed discord.py on top of the stand-in, in this process."""

    def __init__(self, server: Discord) -> None:
        import discord
        from discord.gateway import DiscordWebSocket
        from discord.http import Route
        from yarl import URL

        Route.BASE = f"http://127.0.0.1:{server.port}/api/v10"
        DiscordWebSocket.DEFAULT_GATEWAY = URL(f"ws://127.0.0.1:{server.port}/gateway-socket/")
        assert "127.0.0.1" in Route.BASE
        self.discord = discord
        self.heard: list[str] = []
        self.events: list[str] = []
        intents = discord.Intents.default()
        intents.message_content = intents.members = True
        self.bot = discord.Client(intents=intents)

        @self.bot.event
        async def on_message(message):
            self.heard.append(message.content)

        for name in ("on_ready", "on_resumed", "on_disconnect"):
            setattr(self.bot, name, self._note(name))

    def _note(self, name):
        async def noted():
            self.events.append(name)
        return noted

    async def __aenter__(self):
        self.task = asyncio.create_task(self.bot.start(TOKEN))
        assert await until(lambda: "on_ready" in self.events, 15), "the client never got ready"
        return self

    async def __aexit__(self, *_):
        await self.bot.close()
        await asyncio.wait({self.task}, timeout=5)


async def stand_in_history() -> None:
    server = await Discord().start()
    try:
        ids = [server.type(A, f"word {n}") for n in range(5)]
        ids = [int(i["id"]) if isinstance(i, dict) else int(i) for i in ids]
        async with Client(server) as client:
            thread = client.bot.get_channel(int(A)) or await client.bot.fetch_channel(int(A))
            obj = client.discord.Object
            read = [m.content async for m in thread.history(limit=None, oldest_first=True)]
            assert [w for w in read if w.startswith("word")] == [f"word {n}" for n in range(5)], read
            after = [m.content async for m in thread.history(after=obj(ids[2]))]
            assert after == ["word 3", "word 4"], after
            before = [m.content async for m in thread.history(before=obj(ids[2]), limit=1)]
            assert before == ["word 1"], before
            around = [m.content async for m in thread.history(around=obj(ids[2]), limit=3)]
            assert "word 2" in around, around
    finally:
        await server.stop()


async def stand_in_sends() -> None:
    server = await Discord().start()
    try:
        async with Client(server) as client:
            thread = client.bot.get_channel(int(A)) or await client.bot.fetch_channel(int(A))
            one = await thread.send("once", nonce="n-1")
            two = await thread.send("once", nonce="n-1")
            assert one.id == two.id and len(server.by_bot(A, "once")) == 1, "the nonce is not enforced"
            await thread.send("once", nonce="n-2")
            assert len(server.by_bot(A, "once")) == 2
            embed = client.discord.Embed(title="T", description="D")
            sent = await thread.send(embed=embed)
            assert (await thread.fetch_message(sent.id)).embeds[0].description == "D"
            await sent.edit(content="new")
            assert (await thread.fetch_message(sent.id)).content == "new"
            await sent.delete()
            try:
                await thread.fetch_message(sent.id)
            except client.discord.NotFound:
                pass
            else:
                raise AssertionError("a deleted message is still there")
    finally:
        await server.stop()


async def stand_in_gateway() -> None:
    server = await Discord().start()
    try:
        async with Client(server) as client:
            server.type(A, "heard")
            assert await until(lambda: "heard" in client.heard, 5)
            await server.drop_gateway()
            server.type(A, "in between")
            assert await until(lambda: "on_resumed" in client.events, 15), client.events
            assert await until(lambda: "in between" in client.heard, 5), "a resume gives it again"
            await server.drop_gateway(forget=True)
            server.type(A, "lost")
            assert await until(lambda: client.events.count("on_ready") == 2, 20), client.events
            await asyncio.sleep(0.5)
            assert "lost" not in client.heard, "a new session does not give the old messages"
    finally:
        await server.stop()


async def stand_in_switches() -> None:
    server = await Discord().start()
    try:
        async with Client(server) as client:
            thread = client.bot.get_channel(int(A)) or await client.bot.fetch_channel(int(A))
            await server.away("503", gateway=False)
            try:
                await thread.send("refused")
            except client.discord.DiscordServerError as exc:
                assert exc.status == 503
            else:
                raise AssertionError("503 was taken for a yes")
            await server.back()
            assert not server.by_bot(A, "refused")
            # Taken, and the line breaks before the answer: this is where a second one
            # can come from. discord.py does not try again after this one.
            server.take_and_break = 1
            try:
                await thread.send("taken")
            except (OSError, aiohttp.ClientError):
                pass
            assert len(server.by_bot(A, "taken")) == 1, server.by_bot(A, "taken")
    finally:
        await server.stop()


async def stand_in_refuses_a_real_bot() -> None:
    """The bot's process gets no way to a real Discord, or to anything outside."""
    import subprocess
    with tempfile.TemporaryDirectory() as tmp:
        done = subprocess.run(
            [sys.executable, str(Path(__file__).with_name("_scripted_discord.py")), "--bot"],
            env={"PATH": "/usr/bin:/bin", "DISCORD_BOT_TOKEN": "something-else", "HOME": tmp},
            cwd=tmp, capture_output=True, text=True, timeout=60)
    assert done.returncode not in (0, None), done.stdout[-300:]


# --- What the owner said ---------------------------------------------------------

@contextlib.asynccontextmanager
async def machine(**env):
    """A bot on a stand-in of its own. Nothing is started yet."""
    server = await Discord().start()
    bot = None
    try:
        bot = Machine(server, **env)
        yield server, bot
    finally:
        if bot is not None:
            await bot.close()
        await server.stop()


async def up(bot: Machine) -> None:
    bot.start()
    await ready(bot)


async def ready(bot: Machine) -> None:
    assert await until(lambda: "Bot ready" in bot.log_text()[-20000:], 60), bot.log_text()[-2000:]
    assert await until(lambda: bot.inside("return bot._ready_event.is_set()"), 60)


OWNED = """
from bot.engine import owner_words
owner_words.CLOCK_MARGIN_SECS = 0
found = await owner_words._from_log({thread!r}, must_be_complete=True)
return {{"log": found and found.messages, "read": await owner_words.read(bot.messenger, {thread!r})}}
"""


async def words_are_proven_by_the_time_it_listened() -> None:
    """Typed between a stop and a start, after a kill, without the log, in a lost
    session: each makes the log unproven, and Discord has them."""
    async with machine() as (server, bot):
        await up(bot)
        new = server.snowflake()
        server.thread(new, "Made now")
        # In a real forum the bot knows it, and only then are the words in scope.
        await bot.inside(f"""
from bot.discord.forums import ThreadInfo
for p in bot._forums.forum_projects.values():
    p.threads[{new!r}] = ThreadInfo(thread_id={new!r}, origin='bot', topic='Made now', _title_generated=True)
bot._forums.save_forum_map()
bot._store.save(wait=True)
""")
        bot.cli(*[["say", "Done"]] * 8)

        async def look(said: list[str], proven: bool, what: str) -> None:
            want = {"log": said if proven else None, "read": said}
            seen = []

            async def right() -> bool:
                seen[:] = [await bot.inside(OWNED.format(thread=new))]
                return seen[0] == want
            assert await until(right, 15), (what, seen)

        server.type(new, "First words")
        await look(["First words"], True, "one session")
        await server.drop_gateway()
        assert await until(lambda: server.resumes, 20), "it never resumed"
        server.type(new, "After a resume")
        await look(["First words", "After a resume"], True, "a resumed session")

        seen = server.identifies
        server.only_gateway_down = True
        await server.drop_gateway(forget=True)
        await asyncio.sleep(1)
        server.type(new, "In a lost session")
        server.only_gateway_down = False
        assert await until(lambda: server.identifies > seen, 60), "no new session"
        said = ["First words", "After a resume", "In a lost session"]
        await look(said, False, "a lost session")

        for how in (signal.SIGTERM, signal.SIGKILL):
            await bot.stop(how)
            said = [*said, f"While it was off after {how.name}"]
            server.type(new, said[-1])
            await up(bot)
            await look(said, False, how.name)

        await bot.stop()
        env = bot.code / ".env"
        was = env.read_text()
        env.write_text(was + "EVENT_LOG_ENABLED=0\n")
        await up(bot)
        said = [*said, "To a bot without a log"]
        server.type(new, said[-1])
        await look(said, False, "without the log")
        await bot.stop()
        env.write_text(was)
        await up(bot)
        await look(said, False, "the log is back")


# --- Coming up first ------------------------------------------------------------

async def home(bot: Machine) -> dict | None:
    status, got = await bot.ask("/api/v1/home")
    return got if status == 200 else None


async def says(bot: Machine, thread: str, text: str) -> bool:
    """Whether the app shows this text in the conversation."""
    status, got = await bot.ask(f"/api/v1/threads/{thread}")
    return status == 200 and text in json.dumps(got, ensure_ascii=False)


def faults(bot: Machine) -> list[str]:
    """What the process logged as a traceback, by its last line. Not what discord.py
    says itself while it looks for the gateway again."""
    found, inside, before = [], False, ""
    for line in bot.log_text().splitlines():
        if line.startswith("Traceback"):
            inside = "Attempting a reconnect" not in before
        elif inside and line and not line.startswith((" ", "+")):
            found.append(line)
            inside = False
        if line:
            before = line
    return found


async def boot_while_it_is_away() -> None:
    """The app is there at once, and Discord is found by itself when it is back."""
    async with machine() as (server, bot):
        await server.away()
        bot.start()
        there = await until(lambda: home(bot), 20)
        took = time.monotonic() - bot.started
        assert there, "the app's server never answered"
        assert took < 10, f"the app was there after {took:.1f} s only"
        listed = {t["id"] for p in there["projects"] for t in p.get("threads", [])} \
            if there.get("projects") and "threads" in there["projects"][0] else None
        assert listed is None or {A, B} <= listed, listed
        status, _ = await bot.ask(f"/api/v1/threads/{A}")
        assert status == 200, status
        assert not server.identifies
        await server.back()
        back = time.monotonic()
        assert await until(lambda: server.identifies, 40), "it never logged in again"
        await ready(bot)
        print(f"      the app after {took:.1f} s, ready {time.monotonic() - back:.1f} s after Discord was back")
        assert bot.log_text().count("Bot ready") == 1
        assert not faults(bot), faults(bot)


async def boot_stops_as_fast_without_it() -> None:
    async with machine() as (server, bot):
        await up(bot)
        there = await bot.stop()
        assert bot.proc.returncode == 0, bot.proc.returncode
        for how in ("refuse", "hang"):
            await server.away(how)
            bot.start()
            assert await until(lambda: home(bot), 20), how
            await asyncio.sleep(2)
            away = await bot.stop()
            assert bot.proc.returncode == 0, (how, bot.proc.returncode)
            assert away < there + 3, f"{how}: {away:.1f} s, with Discord {there:.1f} s"
            await server.back()
        await up(bot)
        await server.away("hang")
        await asyncio.sleep(2)
        halfway = await bot.stop()
        assert halfway < there + 3, f"gone halfway: {halfway:.1f} s"
        print(f"      a stop: {there:.1f} s with Discord, {away:.1f} s away at the start, "
              f"{halfway:.1f} s gone halfway")


async def by_itself_only_with_a_road_to_claude() -> None:
    """A run that a stop cut off goes on without Discord, when Claude can be reached."""
    seams = {"bot.discord.by_itself.AFTER_SECS": 4, "bot.discord.by_itself._ROAD_SECS": 1,
             "bot.discord.reach.PROBE_PAUSES": [1, 2, 3]}
    async with machine(seams=seams) as (server, bot):
        await up(bot)
        bot.cli([["gate"]])
        assert (await bot.say(A, "Long work"))[0] == 200
        assert await until(lambda: bot.journal("hang"), 20)
        await bot.stop()
        before = len(bot.journal())
        server.road_open = False
        await server.away()
        bot.cli([["say", "Done after all"]])
        bot.start()
        assert await until(lambda: home(bot), 20)
        await asyncio.sleep(8)
        assert server.road_asked, "the road was never asked"
        assert len(bot.journal()) == before, "it started without a road to Claude"
        server.road_open = True
        assert await until(lambda: len(bot.journal()) > before, 20), "it never went on"
        assert await until(lambda: says(bot, A, "Done after all"), 20), "the answer is not in the app"
        await server.back()
        await ready(bot)
        await asyncio.sleep(3)
        assert len(bot.journal()) == before + 1, "a turn started twice"


async def a_wrong_token_as_ever() -> None:
    """Not an outage: no second try, and the process says what is wrong."""
    async with machine() as (server, bot):
        server.wrong_token = True
        bot.start()
        assert await until(lambda: "LoginFailure" in bot.log_text(), 30), bot.log_text()[-800:]
        tries = sum("users/@me" in str(c) for c in server.calls)
        await asyncio.sleep(8)
        assert sum("users/@me" in str(c) for c in server.calls) == tries, "it went on trying"


# --- What is made up later ------------------------------------------------------

LATE_LINE = "Discord couldn't be reached"
QUICK = {"bot.discord.reach.PROBE_PAUSES": [0.5, 1, 2], "bot.discord.late_copies.PAUSE_SECS": 0.1,
         "bot.discord.connection.LONGEST_PAUSE_SECS": 5}


def once(server: Discord, thread: str, *texts: str) -> bool:
    """Each of these stands in Discord, in this order, one time."""
    shown = [server.reads(m) for m in server.by_bot(thread)]
    places = [[i for i, said in enumerate(shown) if text in said] for text in texts]
    return all(len(at) == 1 for at in places) and places == sorted(places)


def seen(server: Discord, thread: str) -> list[str]:
    return [server.reads(m) for m in server.by_bot(thread)]


async def copied(server: Discord, thread: str, *texts: str, secs: float = 60) -> None:
    assert await until(lambda: once(server, thread, *texts), secs), seen(server, thread)
    await asyncio.sleep(2)
    assert once(server, thread, *texts), ("not once any more", seen(server, thread))


async def not_failed(bot: Machine, thread: str) -> None:
    """Nothing in the conversation is told as one that did not arrive."""
    _, got = await bot.ask(f"/api/v1/threads/{thread}")
    wrong = [e for e in got["events"] if e["kind"] != "progress" and (e.get("data") or {}).get("delivered") is False
             and not (e.get("data") or {}).get("late")]
    assert not wrong, wrong


async def copies_of_what_was_said_before_discord_came() -> None:
    """(a) Away at the start: a message gets its answer, and Discord has both later."""
    async with machine(seams=QUICK) as (server, bot):
        await server.away()
        bot.cli([["say", "The first answer"]], [["say", "The second answer"]])
        bot.start()
        assert await until(lambda: home(bot), 20)
        for asked, answer in (("A first question", "The first answer"), ("And a second", "The second answer")):
            status, got, _ = await bot.say(A, asked)
            assert status == 200, (status, got)
            assert await until(lambda: says(bot, A, answer), 20), answer
        await not_failed(bot, A)
        assert not server.by_bot(A)
        await server.back()
        await copied(server, A, "A first question", "The first answer", "And a second", "The second answer")
        assert len(bot.journal()) == 2, "a copy started a turn"
        assert not any(m.get("mentions") for m in server.by_bot(A))
        assert not faults(bot), faults(bot)


async def copies_of_an_answer_it_was_gone_for() -> None:
    """(b) Gone halfway: the run ends as ever, and its answer is not told as failed."""
    async with machine(seams=QUICK) as (server, bot):
        await up(bot)
        bot.cli([["gate"], ["say", "Ended without Discord"]])
        assert (await bot.say(A, "Work on it"))[0] == 200
        assert await until(lambda: bot.journal("hang"), 20)
        await server.away()
        bot.open_gate()
        began = time.monotonic()
        assert await until(lambda: says(bot, A, "Ended without Discord"), 20)
        assert time.monotonic() - began < 5, "the answer waited for Discord"
        await not_failed(bot, A)
        await asyncio.sleep(1)
        await server.back()
        await copied(server, A, "Work on it", "Ended without Discord")
        assert not faults(bot), faults(bot)


async def copies_never_twice_when_the_answer_got_lost() -> None:
    """(c) Discord took a message, and the line broke before it said so."""
    async with machine(seams=QUICK) as (server, bot):
        await up(bot)
        bot.cli([["gate"], ["say", "An answer that stands there"]])
        server.take_and_break = 1
        status, got, _ = await bot.say(A, "A question that stands there")
        assert status == 200, (status, got)
        assert await until(lambda: bot.journal("hang"), 20), "no turn"
        await copied(server, A, "A question that stands there")
        server.take_and_break = 1
        bot.open_gate()
        assert await until(lambda: says(bot, A, "An answer that stands there"), 20)
        await copied(server, A, "A question that stands there", "An answer that stands there")
        assert len(bot.journal()) == 1


async def copies_survive_the_end_of_the_process() -> None:
    """(d) Stopped, and killed, with copies owed."""
    async with machine(seams=QUICK) as (server, bot):
        for n, how in enumerate((signal.SIGTERM, signal.SIGKILL)):
            await up(bot)
            await server.away()
            bot.cli([["say", f"Answer {n}"]])
            assert (await bot.say(B, f"Question {n}"))[0] == 200
            assert await until(lambda: says(bot, B, f"Answer {n}"), 20)
            await asyncio.sleep(1)
            await bot.stop(how)
            await server.back()
            await up(bot)
            await copied(server, B, f"Question {n}", f"Answer {n}")
            assert await until(lambda: bot.inside("return not bot._late_copies._debts"), 10)
            await bot.stop()
        assert len(bot.journal()) == 2


async def copies_and_no_run_that_waits_for_a_503() -> None:
    """(e) Discord answers, but only with a 503."""
    async with machine(seams=QUICK) as (server, bot):
        await up(bot)
        await server.away("503", gateway=False)
        for n in range(3):
            bot.cli([["say", f"Quick {n}"]])
            began = time.monotonic()
            assert (await bot.say(A, f"Ask {n}"))[0] == 200
            assert await until(lambda: says(bot, A, f"Quick {n}"), 20)
            assert time.monotonic() - began < 5, f"{time.monotonic() - began:.1f} s"
        await not_failed(bot, A)
        await server.back()
        await copied(server, A, *(t for n in range(3) for t in (f"Ask {n}", f"Quick {n}")))
        assert not faults(bot), faults(bot)


async def copies_follow_what_became_of_a_waiting_message() -> None:
    """Cancelled: it never comes to Discord. Changed: with the new words."""
    async with machine(seams=QUICK) as (server, bot):
        await up(bot)
        bot.cli([["gate"], ["say", "The long one"]], [["say", "To the new words"]])
        assert (await bot.say(A, "Long work"))[0] == 200
        assert await until(lambda: bot.journal("hang"), 20)
        await server.away()
        _, _, gone = await bot.say(A, "Never mind this")
        _, _, other = await bot.say(A, "Old words")
        _, got = await bot.ask(f"/api/v1/threads/{A}")
        first, second = ({m["client_id"]: m for m in got["waiting"]}[id_] for id_ in (gone, other))
        status, said = await bot.ask(f"/api/v1/threads/{A}/action", {
            "id": str(uuid.uuid4()), "action": "cancel_waiting", "target": first["id"], "message_id": None})
        assert status == 200, (status, said)
        status, said = await bot.ask(f"/api/v1/threads/{A}/waiting/{second['id']}", {
            "id": str(uuid.uuid4()), "text": "New words", "revision": second["revision"]})
        assert status == 200, (status, said)
        bot.open_gate()
        assert await until(lambda: says(bot, A, "To the new words"), 20)
        await server.back()
        await copied(server, A, "Long work", "New words", "To the new words")
        assert not any("Never mind" in s or "Old words" in s for s in seen(server, A)), seen(server, A)


PNG = bytes.fromhex(
    "89504e470d0a1a0a0000000d4948445200000001000000010806000000"
    "1f15c4890000000d49444154789c6360000000020001e221bc330000000049454e44ae426082")

#: An hour in a minute. One ping is due every half of WATCHDOG_USEC.
HOUR_SECS = 60
HOUR = {"bot.config.SD_WATCHDOG_DOWN_GRACE_SECS": 5, "bot.config.START_DEADLINE_SECS": 5,
        "bot.discord.connection.FIRST_PAUSE_SECS": 0.1, "bot.discord.connection.LONGEST_PAUSE_SECS": 3}


async def thread_of(bot: Machine, thread: str) -> dict:
    status, got = await bot.ask(f"/api/v1/threads/{thread}")
    assert status == 200, (status, got)
    return got


async def no_debts(bot: Machine) -> None:
    assert await until(lambda: bot.inside("return not bot._late_copies._debts"), 30)


async def also_a_picture_a_page_and_a_choice() -> None:
    """Made while away: each is in the app, the tap is taken, and Discord hears which
    files it does not get. The session is not asked to share them again."""
    async with machine(seams=QUICK) as (server, bot):
        await up(bot)
        (bot.repo / "chart.png").write_bytes(PNG)
        (bot.repo / "page.html").write_text("<!doctype html><title>x</title><p>Hello</p>")
        await server.away()
        bot.cli([["say", "Here it is.\n\n[BOT_CMD: /image path=\"chart.png\" caption=\"The chart\"]\n"
                  "[BOT_CMD: /page path=\"page.html\" title=\"The page\"]\n\nWhich one?\n\n"
                  "[BOT_CMD: /choices]\n~~~choices\nThe left one\nThe right one\n~~~"]],
                [["say", "The left one it is"]])
        assert (await bot.say(A, "Show me two"))[0] == 200
        assert await until(lambda: says(bot, A, "The left one"), 20)
        got = {}

        async def all_there() -> bool:
            got.update(await thread_of(bot, A))
            return all(n in json.dumps(got["events"]) for n in ("chart.png", "page.html", "Here it is."))
        assert await until(all_there, 20), got["events"]
        await not_failed(bot, A)
        picture, page = (next(e for e in got["events"] if name in json.dumps(e["data"]))
                         for name in ("chart.png", "page.html"))
        status, raw = await bot.ask(f"/api/v1/threads/{A}/events/{picture['id']}/pictures/0")
        assert status == 200 and raw == PNG, (status, raw[:80] if raw else raw)
        status, ticket = await bot.ask(f"/api/v1/threads/{A}/events/{page['id']}/pages/0/ticket", {})
        assert status == 200, (status, ticket)
        button = re.search(r'"(choice:[^"]+)"', json.dumps(got)).group(1)
        status, said = await bot.ask(f"/api/v1/threads/{A}/choice", {"id": str(uuid.uuid4()), "button": button})
        assert status == 200, (status, said)
        assert await until(lambda: says(bot, A, "The left one it is"), 20)
        gone = [e for e in (await thread_of(bot, A))["events"] if e["kind"] == "buttons_removed"]
        assert gone and button.startswith(gone[0]["data"]["prefix"]) and "delivered" not in gone[0]["data"], gone
        assert len(bot.journal()) == 2, bot.journal()
        assert "did not" not in json.dumps(bot.journal()), "the session was asked to share it again"
        await server.back()
        await copied(server, A, "Show me two", "Here it is.", "The left one it is")
        await no_debts(bot)
        told = "\n".join(seen(server, A))
        assert "chart.png" in told and "page" in told.lower(), told
        assert not faults(bot), faults(bot)


async def also_a_message_that_may_hold_a_secret() -> None:
    """Held with the app's question alone. Answered: one turn. After a restart the
    owner hears that it is gone."""
    async with machine(seams=QUICK) as (server, bot):
        await up(bot)
        await server.away()
        bot.cli([["say", "I got it"]])
        status, got, sent = await bot.say(A, f"Use {UNSURE}")
        assert status == 200 and got["state"] == "held" and got["question"], (status, got)
        assert not bot.journal()
        status, got = await bot.ask(f"/api/v1/sends/{sent}/answer", {
            "id": str(uuid.uuid4()), "hold": got["question"]["hold"], "choice": "not_secret"})
        assert status == 200 and got["state"] == "sent", (status, got)
        assert await until(lambda: says(bot, A, "I got it"), 20)
        status, got, _ = await bot.say(B, f"And {UNSURE[::-1]}")
        assert status == 200 and got["state"] == "held", (status, got)
        await bot.stop()
        bot.start()
        assert await until(lambda: home(bot), 20)
        assert await until(lambda: bot.inside(
            "from bot.engine import notices\n"
            "return 'hold_dropped' in str(bot._store.get_platform_state('discord') or {}) or "
            "'hold_dropped' in __import__('json').dumps(bot._store._platform_state)"), 20), "nobody was told"
        await server.back()
        await copied(server, A, "I got it")
        assert len(bot.journal()) == 1
        assert not any(UNSURE[::-1] in s for s in seen(server, B)), "a held message got out"


async def also_a_close() -> None:
    """Counts at once. Discord's own close comes when it is back, and a late copy
    does not leave the closed session open."""
    async with machine(seams={**QUICK, "bot.discord.app_closing.UNDO_SECS": 2}) as (server, bot):
        await up(bot)
        await server.away()
        bot.cli([["say", "All of it is done"]])
        assert (await bot.say(A, "Finish it"))[0] == 200
        assert await until(lambda: says(bot, A, "All of it is done"), 20)

        async def can_close() -> str | None:
            # By its last answer, and not by the thread as before there was one.
            target = (await thread_of(bot, A))["actions"]["can"].get("close")
            return target if target != A else None
        assert await until(can_close, 20), (await thread_of(bot, A))["actions"]
        status, got = await bot.ask("/api/v1/sessions/close", {"id": str(uuid.uuid4()), "threads": [
            {"thread": A, "target": await can_close(), "confirmed": True}]})
        assert status == 200 and got["closed"] == [A], (status, got)
        assert (await thread_of(bot, A))["thread"]["state"] == "closed"
        await asyncio.sleep(3)
        await server.back()
        await copied(server, A, "Finish it", "All of it is done")
        await no_debts(bot)
        assert await until(lambda: server.channels[A]["thread_metadata"]["archived"], 60), "still open in Discord"
        assert (await thread_of(bot, A))["thread"]["state"] == "closed"


async def also_a_comeback_in_the_middle_of_a_chain() -> None:
    """A chain goes on without Discord, and what runs when Discord is back leaves it alone."""
    async with machine(seams=QUICK) as (server, bot):
        await up(bot)
        runs = [plan(), *upto("verify")]
        bot.cli(*runs, [["gate"], *VERIFY], *after("verify"))
        await server.away()
        assert (await bot.say(A, "ship it"))[0] == 200
        assert await until(lambda: bot.journal("hang"), 60), bot.log_text()[-3000:]
        await server.back()
        assert await until(lambda: bot.inside("return bot._ready_event.is_set()"), 60)
        await asyncio.sleep(5)
        merged = lambda: subprocess.run(  # noqa: E731
            ["git", "log", "--oneline", "-20"], cwd=bot.repo, capture_output=True, text=True).stdout
        assert "Merge" not in merged(), "the comeback merged a chain at work"
        bot.open_gate()
        assert await until(lambda: "Add a" in merged(), 60), (merged(), bot.log_text()[-3000:])
        assert await until(lambda: bot.inside("return not bot._store.get_all_autopilot_chains()"), 60)
        assert len(bot.journal()) == len(runs) + 1 + len(after("verify")), len(bot.journal())
        await no_debts(bot)
        assert not faults(bot), faults(bot)


async def also_an_hour_away() -> None:
    """(g) With clocks sixty times as fast: no restart, and never a missed ping."""
    await asyncio.gather(an_hour(from_the_start=False), an_hour(from_the_start=True))


async def an_hour(*, from_the_start: bool) -> None:
    sock = socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM)
    path = Path(tempfile.mkdtemp(prefix="sd-")) / "notify"
    sock.bind(str(path))
    sock.setblocking(False)
    pings: list[float] = []

    async def listen() -> None:
        while True:
            if b"WATCHDOG=1" in await asyncio.get_running_loop().sock_recv(sock, 4096):
                pings.append(time.monotonic())
    ear = asyncio.create_task(listen())
    try:
        async with machine(seams={**QUICK, **HOUR}) as (server, bot):
            real = bot._env
            bot._env = lambda: {**real(), "NOTIFY_SOCKET": str(path), "WATCHDOG_USEC": "4000000"}
            bot.cli([["say", "Still at work"]])
            if from_the_start:
                await server.away()
                bot.start()
            else:
                await up(bot)
                await server.away()
            assert await until(lambda: len(pings) > 1, 20), "no ping at all"
            await asyncio.sleep(HOUR_SECS)
            assert (await bot.say(A, "Are you there?"))[0] == 200
            assert await until(lambda: says(bot, A, "Still at work"), 20)
            await server.back()
            await copied(server, A, "Are you there?", "Still at work")
            assert bot.proc.poll() is None, "the process ended"
            longest = max(b - a for a, b in zip(pings, [*pings[1:], time.monotonic()], strict=True))
            assert longest < 4, f"{longest:.1f} s without a ping"
            assert not faults(bot), faults(bot)
    finally:
        ear.cancel()
        sock.close()
        shutil.rmtree(path.parent, ignore_errors=True)


async def also_what_is_given_up() -> None:
    """A thread that is gone or locked, and what is too old: settled once, and said once."""
    async with machine(seams=QUICK) as (server, bot):
        await up(bot)
        await server.away()
        bot.cli([["say", "For the lost one"]], [["say", "For the locked one"]], [["say", "For the old one"]])
        for thread, answer in ((A, "For the lost one"), (B, "For the locked one"), (C, "For the old one")):
            assert (await bot.say(thread, "Hello"))[0] == 200
            assert await until(lambda: says(bot, thread, answer), 20)
        await asyncio.sleep(1)
        await bot.inside(f"for d in bot._late_copies._debts.values():\n    if d.thread == {C!r}:\n        d.at -= 8 * 86400")
        del server.channels[A]
        server.channels[B]["thread_metadata"]["locked"] = True
        await server.back()
        await no_debts(bot)
        assert not seen(server, B) and not seen(server, C), (seen(server, B), seen(server, C))
        said = [line for line in bot.log_text().splitlines() if "stays out of Discord" in line]
        assert len(said) == 6, said
        for thread, answer in ((B, "For the locked one"), (C, "For the old one")):
            assert await says(bot, thread, answer)
            await not_failed(bot, thread)
        await bot.stop()
        await up(bot)
        await asyncio.sleep(3)
        assert len([x for x in bot.log_text().splitlines() if "stays out of Discord" in x]) == 6


async def also_since_when_and_who_goes_first() -> None:
    """The first copy says since when. A live answer waits for the copies of its thread."""
    seams = {**QUICK, "bot.discord.late_copies.NO_WORDS_SECS": 0, "bot.discord.late_copies.PAUSE_SECS": 1}
    async with machine(seams=seams) as (server, bot):
        await up(bot)
        await server.away()
        bot.cli([["say", "Number one"]], [["say", "Number two"]], [["gate"], ["say", "The live one"]])
        for n in ("one", "two"):
            assert (await bot.say(A, f"Ask {n}"))[0] == 200
            assert await until(lambda: says(bot, A, f"Number {n}"), 20)
        assert (await bot.say(A, "Ask live"))[0] == 200
        assert await until(lambda: bot.journal("hang"), 20)
        await server.back()
        assert await until(lambda: bot.inside("return bot._ready_event.is_set() and __import__("
                                              "'bot.discord.reach', fromlist=['x']).there()"), 30)
        bot.open_gate()
        await copied(server, A, "Ask one", "Number one", "Ask two", "Number two", "Ask live", "The live one")
        since = [s for s in seen(server, A) if "this is from <t:" in s]
        assert len(since) == 1 and "Ask one" in since[0], since


async def also_gone_right_after_the_start() -> None:
    """Discord goes while The Ark is being tidied: no error, and it is tidied when Discord is back."""
    async with machine(seams={**QUICK, "bot.discord.startup._READY_RETRY_SECS": 0.5}) as (server, bot):
        await up(bot)
        await server.away()
        server._message(LOBBY, BOT, {"content": "A leftover of before the start"})
        await bot.inside("""
import asyncio
state = bot._store.get_platform_state("discord")
state.pop("dashboard_message_id", None)
bot._store.set_platform_state("discord", state)
bot._tidying = asyncio.create_task(bot._warmup_then_refresh_lobby())
""")
        assert await until(lambda: "Could not post the dashboard" in bot.log_text(), 20), bot.log_text()[-3000:]
        await server.back()
        assert await until(lambda: bot.inside("return bot._tidying.done()"), 30), bot.log_text()[-3000:]
        assert not any("leftover" in text for text in seen(server, LOBBY)), seen(server, LOBBY)
        assert not faults(bot), faults(bot)


HELPERS = ("until", "up", "ready", "home", "says", "copied", "not_failed",
           "thread_of", "no_debts", "an_hour")
TESTS = [value for name, value in list(globals().items())
         if inspect.iscoroutinefunction(value) and name not in HELPERS]


#: So many at a time, and the ones that take long first. Together at most 850 MB.
AT_ONCE = 5
LONG = (also_an_hour_away, also_a_close, by_itself_only_with_a_road_to_claude,
        words_are_proven_by_the_time_it_listened, copies_survive_the_end_of_the_process)


async def alone(test) -> int:  # noqa: ANN001
    began = time.monotonic()
    try:
        await test()
    except Exception:
        print(f"FAIL  {test.__name__}", flush=True)
        traceback.print_exc()
        return 1
    print(f"ok    {test.__name__} ({time.monotonic() - began:.1f} s)", flush=True)
    return 0


async def main() -> int:
    if sys.argv[1:2] == ["--alone"]:
        return await alone(next(t for t in TESTS if t.__name__ == sys.argv[2]))
    chosen = [t for t in TESTS if not sys.argv[1:] or any(word in t.__name__ for word in sys.argv[1:])]
    room = asyncio.Semaphore(AT_ONCE)

    async def run(test) -> int:  # noqa: ANN001
        async with room:
            proc = await asyncio.create_subprocess_exec(
                sys.executable, __file__, "--alone", test.__name__,
                stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT)
            said = (await proc.communicate())[0].decode(errors="replace")
        print(said, end="", flush=True)
        if proc.returncode and "FAIL  " not in said:
            print(f"FAIL  {test.__name__} ended with {proc.returncode}", flush=True)
        return proc.returncode

    ended = await asyncio.gather(*map(run, sorted(chosen, key=lambda t: t not in LONG)))
    failed = sum(map(bool, ended))
    print(f"FAILED: {failed}" if failed or not chosen else "all ok")
    return 1 if failed or not chosen else 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
