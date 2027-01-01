#!/usr/bin/env python3
"""The bot without Discord, counted by a scripted Discord (docs/design/discord-away.md).

    python scripts/test_discord_away.py            # everything
    python scripts/test_discord_away.py stand_in   # by part of a name

The first tests are about the stand-in itself (`scripts/_scripted_discord.py`):
what it counts is only worth something when it acts as Discord does.
"""

from __future__ import annotations

import asyncio
import contextlib
import inspect
import json
import signal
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
    A, B, FORUM, GUILD, LOBBY, OWNER, TOKEN, Discord, Machine, until)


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


HELPERS = ("until", "main", "up", "ready", "home", "says", "copied", "not_failed")
TESTS = [value for name, value in list(globals().items())
         if inspect.iscoroutinefunction(value) and name not in HELPERS]


async def main() -> int:
    wanted = sys.argv[1:]
    failed = 0
    for test in TESTS:
        if wanted and not any(word in test.__name__ for word in wanted):
            continue
        began = time.monotonic()
        try:
            await test()
        except Exception:
            failed += 1
            print(f"FAIL  {test.__name__}", flush=True)
            traceback.print_exc()
        else:
            print(f"ok    {test.__name__} ({time.monotonic() - began:.1f} s)", flush=True)
    print("FAILED" if failed else "all ok")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
