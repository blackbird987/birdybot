#!/usr/bin/env python3
"""Whether Discord can be reached, and the login that goes on trying
(bot/discord/reach.py and connection.py, docs/design/discord-away.md).

The installed discord.py against the scripted Discord, in this process.

    python scripts/test_reach.py [part of a name]
"""

from __future__ import annotations

import asyncio
import contextlib
import inspect
import logging
import socket
import sys
import time
import traceback
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import _bootstrap  # noqa: E402,F401
import aiohttp  # noqa: E402
import discord  # noqa: E402
from _scripted_discord import A, TOKEN, Discord, until  # noqa: E402

from bot.discord import connection, reach  # noqa: E402
from bot.discord.reach import DiscordAway  # noqa: E402

FAILS: list[str] = []


def check(ok: object, what: str, got: object = "") -> None:
    print(f"  {'PASS' if ok else 'FAIL'}  {what}" + ("" if ok else f"\n        {got!r}"))
    if not ok:
        FAILS.append(what)


class Client(discord.Client):
    """What ``connection.run`` needs of the bot, and nothing else of it."""

    def __init__(self) -> None:
        intents = discord.Intents.default()
        intents.message_content = intents.members = True
        super().__init__(intents=intents)
        self._trying = False
        self._ready_event = asyncio.Event()
        self.heard: list[str] = []
        self.readies = 0

    async def on_connect(self) -> None:
        reach.logged_in(True)

    async def on_resumed(self) -> None:
        reach.logged_in(True)

    async def on_disconnect(self) -> None:
        reach.gateway_lost()

    async def on_ready(self) -> None:
        self.readies += 1
        self._ready_event.set()

    async def on_message(self, message: discord.Message) -> None:
        self.heard.append(message.content)


@contextlib.asynccontextmanager
async def world(*, running: bool = True):  # noqa: ANN201
    from discord.gateway import DiscordWebSocket
    from discord.http import Route
    from yarl import URL
    server = Discord()
    await server.start()
    Route.BASE = f"http://127.0.0.1:{server.port}/api/v10"
    DiscordWebSocket.DEFAULT_GATEWAY = URL(f"ws://127.0.0.1:{server.port}/gateway-socket/")
    bot = Client()
    reach.install(bot)
    task = None
    try:
        if running:
            task = asyncio.create_task(connection.run(bot, TOKEN))
            assert await until(lambda: bot.readies, 15), "never ready"
        yield server, bot
    finally:
        if task:
            task.cancel()
        reach.stop()
        await discord.Client.close(bot)
        if task:
            await asyncio.wait({task}, timeout=5)
        reach._now = None
        await server.stop()


async def post(bot: Client, text: str) -> object:
    """What became of a send, and how long it took."""
    began = time.monotonic()
    try:
        await bot.get_partial_messageable(int(A)).send(text)
        end: object = "sent"
    except Exception as exc:
        end = exc
    return end, time.monotonic() - began


async def one_bad_answer_is_no_outage() -> None:
    async with world() as (server, bot):
        changes: list[bool] = []
        reach.listen(changes.append)
        check((await post(bot, "one"))[0] == "sent" and reach.there() and reach.since() is None, "a send when all is well")
        server.next = [(503, {"message": "scripted"})]
        end, _ = await post(bot, "two")
        check(isinstance(end, discord.DiscordServerError) and not isinstance(end, DiscordAway), "a 503 with a good probe is a failed send", end)
        server.next = [(500, {"message": "scripted"})]
        check((await post(bot, "three"))[0] == "sent", "after one 500 discord.py's own second try gets through")
        server.next = [(404, {"message": "gone", "code": 10003})]
        end, _ = await post(bot, "four")
        check(isinstance(end, discord.NotFound), "what Discord refuses stays what it is", end)
        server.take_and_break = 1
        end, _ = await post(bot, "five")
        check(isinstance(end, DiscordAway) and server.messages[A][-1]["content"] == "five",
              "a line that broke: nobody can tell whether it arrived", end)
        check(reach.there() and not changes, "and none of these was an outage", changes)


async def away_and_back() -> None:
    async with world() as (server, bot):
        changes: list[bool] = []
        reach.listen(changes.append)
        for how in ("refuse", "503", "500"):
            await server.away(how)
            end, secs = await post(bot, "lost")
            check(isinstance(end, DiscordAway) and end.status == 503 and isinstance(end, discord.HTTPException), f"{how}: says so", end)
            check(secs < 4, f"{how}: and does not sleep through five tries", secs)
            end, secs = await post(bot, "lost too")
            check(isinstance(end, DiscordAway) and secs < 0.1 and not reach.there() and reach.since(), f"{how}: the next one at once", (end, secs))
            was = len(bot.heard)
            await server.back()
            check(await until(reach.there, 15), f"{how}: seen by itself when it is back")
            check((await post(bot, f"back after {how}"))[0] == "sent", f"{how}: and sends go out")
            server.type(A, f"heard after {how}")
            check(await until(lambda: len(bot.heard) > was and bot.heard[-1] == f"heard after {how}", 25), f"{how}: and what is typed is heard")
        check(changes == [False, True] * 3, "who listens is told once each time", changes)


async def away_again_soon_after() -> None:
    """Back by the login, while the probe of that outage is in its longest pause."""
    pauses, reach.PROBE_PAUSES = reach.PROBE_PAUSES, (0.3, 60.0)
    try:
        async with world() as (server, bot):
            await server.away("503", gateway=False)
            await post(bot, "lost")
            check(not reach.there(), "away")
            await asyncio.sleep(1)      # past the short pause and into the long one
            server.mode = "ok"
            reach.logged_in(True)
            check((await post(bot, "back"))[0] == "sent", "back by another road")
            server.mode = "503"
            await post(bot, "lost again")
            check(not reach.there(), "away again")
            server.mode = "ok"
            check(await until(reach.there, 5), "and seen soon, not after the old pause")
    finally:
        reach.PROBE_PAUSES = pauses


async def no_answer() -> None:
    async with world() as (server, bot):
        waiting = [asyncio.create_task(post(bot, "hangs")) for _ in range(2)]
        await server.away("hang", gateway=False)
        waiting.append(asyncio.create_task(post(bot, "hangs too")))
        for end, secs in await asyncio.gather(*waiting[2:]):
            check(isinstance(end, DiscordAway) and 1 < secs < 6, "one without an answer is let go", (end, secs))
        await asyncio.gather(*waiting)
        server.mode = "ok"
        server._let_go.set()
        check(await until(reach.there, 10), "and it is back")


async def a_wait_discord_asks_for() -> None:
    async with world() as (server, bot):
        server.next = [(429, {"message": "slow down", "retry_after": 3.0, "global": False})]
        sending = asyncio.create_task(post(bot, "waits its turn"))
        await asyncio.sleep(0.5)
        server.mode = "503"
        reach.current().ask()
        check(await until(lambda: not reach.there(), 5), "away in the middle of it")
        server.mode = "ok"
        end, secs = await sending
        check(end == "sent" and secs >= 2.5, "a 429 is waited out, never cut short", (end, secs))


async def before_the_login() -> None:
    async with world(running=False) as (_server, bot):
        end, secs = await post(bot, "too early")
        check(isinstance(end, DiscordAway) and secs < 0.1, "a send before the login says away, and not AttributeError", end)


async def it_goes_on_trying() -> None:
    async with world(running=False) as (server, bot):
        for what, off, on in (
            ("Discord refuses", lambda: server.away("refuse"), server.back),
            ("only the gateway is down", lambda: setattr(server, "only_gateway_down", True), lambda: setattr(server, "only_gateway_down", False)),
        ):
            bot.readies, bot.heard = 0, []
            if inspect.isawaitable(done := off()):
                await done
            task = asyncio.create_task(connection.run(bot, TOKEN))
            await asyncio.sleep(3)
            check(not task.done() and not bot.readies, f"{what}: still trying", task)
            if inspect.isawaitable(done := on()):
                await done
            check(await until(lambda: bot.readies, 20), f"{what}: in by itself")
            server.type(A, "hello again")
            check(await until(lambda: "hello again" in bot.heard, 10), f"{what}: and not deaf", bot.heard)
            check((await post(bot, "hello"))[0] == "sent", f"{what}: and not mute")
            task.cancel()
            await asyncio.wait({task})
            reach.logged_in(False)
            await connection._make_ready_again(bot)


async def what_trying_cannot_help() -> None:
    async with world(running=False) as (server, bot):
        server.wrong_token = True
        try:
            await asyncio.wait_for(connection.run(bot, TOKEN), 10)
            end: object = None
        except Exception as exc:
            end = exc
        check(isinstance(end, discord.LoginFailure) and not bot._trying, "a wrong token ends it at once", end)

    def broke(outer: BaseException, inner: BaseException | None) -> BaseException:
        outer.__context__ = inner
        return outer

    response = type("R", (), {"status": 502, "reason": "bad"})()
    nope = type("R", (), {"status": 403, "reason": "no"})()
    for exc, outside in (
        (OSError("no line"), True), (socket.gaierror(-3, "dns"), True), (TimeoutError(), True),
        (aiohttp.ServerDisconnectedError(), True), (discord.GatewayNotFound(), True),
        (discord.DiscordServerError(response, "x"), True), (discord.Forbidden(nope, "x"), False),
        (broke(AttributeError("'NoneType'"), OSError("no line")), True),
        (broke(AttributeError("a fault of our own"), None), False),
        (broke(AttributeError("x"), ValueError("y")), False),
        (discord.PrivilegedIntentsRequired(None), False), (ValueError(), False), (None, False),
    ):
        check(connection.is_outside(exc) is outside, f"{type(exc).__name__} ({exc}): {'outside' if outside else 'ours'}")


async def stopping_does_not_wait() -> None:
    async with world(running=False) as (server, bot):
        await server.away("refuse")
        connection.FIRST_PAUSE_SECS, before = 60.0, connection.FIRST_PAUSE_SECS
        try:
            task = asyncio.create_task(connection.run(bot, TOKEN))
            await asyncio.sleep(1.5)
            check(bot._trying, "says that it is trying")
            began = time.monotonic()
            task.cancel()
            await asyncio.wait({task}, timeout=5)
            check(task.cancelled() and time.monotonic() - began < 0.5 and not bot._trying, "a stop ends the pause at once")
        finally:
            connection.FIRST_PAUSE_SECS = before


TESTS = [one_bad_answer_is_no_outage, away_and_back, away_again_soon_after, no_answer, a_wait_discord_asks_for, before_the_login,
         it_goes_on_trying, what_trying_cannot_help, stopping_does_not_wait]


async def main() -> int:
    logging.disable(logging.CRITICAL)
    reach.NO_ANSWER_SECS, reach.LOOK_SECS, reach.PROBE_SECS = 2.0, 0.1, 1.0
    reach.PROBE_PAUSES = (0.3, 0.5)
    connection.FIRST_PAUSE_SECS = 1.0
    for test in TESTS:
        if len(sys.argv) > 1 and not any(a in test.__name__ for a in sys.argv[1:]):
            continue
        print(f"\n=== {test.__name__}")
        try:
            async with asyncio.timeout(150):
                await test()
        except Exception:
            traceback.print_exc()
            check(False, f"{test.__name__} ran to its end")
    print("\n" + (f"FAILED: {len(FAILS)}" if FAILS else "All checks passed."))
    for what in FAILS:
        print("  -", what)
    return bool(FAILS)


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
