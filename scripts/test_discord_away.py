#!/usr/bin/env python3
"""The bot without Discord, counted by a scripted Discord (docs/design/discord-away.md).

    python scripts/test_discord_away.py            # everything
    python scripts/test_discord_away.py stand_in   # by part of a name

The first tests are about the stand-in itself (`scripts/_scripted_discord.py`):
what it counts is only worth something when it acts as Discord does.
"""

from __future__ import annotations

import asyncio
import inspect
import sys
import tempfile
import time
import traceback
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


TESTS = [value for name, value in list(globals().items())
         if inspect.iscoroutinefunction(value) and name not in ("until", "main")]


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
