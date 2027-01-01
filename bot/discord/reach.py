"""Whether Discord can be reached: the one place that knows.

Every call with the bot's token goes through ``HTTPClient.request``. ``install``
puts a gate in front of it. While Discord is away a call fails at once with
``DiscordAway`` instead of after minutes, so a run is never held up by it. See
docs/design/discord-away.md.

Away means both: a call failed for a cause outside (a server fault, a broken line,
no answer), and the probe, a call of its own, got no answer either. One hiccup is a
call that failed and not an outage. Not logged in counts as away too.

Pictures read from the CDN, the gateway's handshake and the answers to a button do
not come through here.
"""

from __future__ import annotations

import asyncio
import contextvars
import logging
import time
from collections.abc import Callable, Coroutine
from contextlib import contextmanager
from types import SimpleNamespace
from typing import Any

import aiohttp
import discord
from discord.http import Route

log = logging.getLogger(__name__)

# A try without an answer for this long is a reason to ask the probe.
NO_ANSWER_SECS = 15.0
NO_ANSWER_FILES_SECS = 60.0
PROBE_SECS = 10.0
# Between two probes while it is away, the last one again and again.
PROBE_PAUSES = (2.0, 5.0, 10.0, 30.0, 60.0)
# How often a running call is looked at.
LOOK_SECS = 0.5

# What means "the line", and not a mistake in the call.
LINE_FAULTS = (OSError, aiohttp.ClientError, TimeoutError)


class DiscordAway(discord.DiscordServerError):
    """Discord can't be reached. Behaves like its own 503 wherever one is caught."""

    away = True   # for who may not know Discord (bot/platform/recording.py)

    def __init__(self, cause: str = "") -> None:
        super().__init__(
            SimpleNamespace(status=503, reason="Discord can't be reached"),  # type: ignore[arg-type]
            cause)


class _Call:
    """What is known of one call while it runs, for the two callbacks of aiohttp."""

    __slots__ = ("files", "limited", "since", "told")

    def __init__(self, files: bool) -> None:
        self.files = files
        self.since: float | None = None   # the last sign of life of the try under way
        self.limited = False              # Discord said "wait": that is an answer
        self.told = False

    def hangs(self) -> bool:
        most = NO_ANSWER_FILES_SECS if self.files else NO_ANSWER_SECS
        return self.since is not None and not self.limited and time.monotonic() - self.since > most


_call: contextvars.ContextVar[_Call | None] = contextvars.ContextVar("discord_call", default=None)
_past: contextvars.ContextVar[bool] = contextvars.ContextVar("past_the_gate", default=False)


class Reach:
    """The gate of one client."""

    def __init__(self, bot: discord.Client) -> None:
        self._bot = bot
        self._logged_in = False
        self._answers = True
        self._since: float | None = time.time()
        self._since_clock = time.monotonic()
        self._is_there = asyncio.Event()
        self._answered = asyncio.Event()
        self._answered.set()
        self._asking: asyncio.Task[bool] | None = None
        self._watch: asyncio.Task[None] | None = None
        self._listeners: list[Callable[[bool], None]] = []
        self._stopped = False
        self._request = bot.http.request
        bot.http.request = self._gate  # type: ignore[method-assign]
        trace = aiohttp.TraceConfig()
        trace.on_request_start.append(self._on_start)
        trace.on_request_end.append(self._on_end)
        trace.on_request_exception.append(self._on_fault)
        bot.http.http_trace = trace

    # --- What is known ---

    @property
    def there(self) -> bool:
        return self._logged_in and self._answers

    def away_secs(self) -> float:
        return 0.0 if self._since is None else time.monotonic() - self._since_clock

    def _settle(self) -> None:
        """After any change: the events, the time and whoever listens."""
        there = self.there
        if there == self._is_there.is_set():
            return
        if there:
            log.info("Discord can be reached (away for %.0f s)", self.away_secs())
            self._since = None
            self._is_there.set()
        else:
            self._since, self._since_clock = time.time(), time.monotonic()
            self._is_there.clear()
            log.warning("Discord can't be reached: nothing is sent until it can")
        for listener in list(self._listeners):
            try:
                listener(there)
            except Exception:
                log.exception("A listener to Discord's reach failed")

    def _set_answers(self, answers: bool) -> None:
        self._answers = answers
        if answers:
            self._answered.set()
        else:
            self._answered.clear()
        self._settle()

    def logged_in(self, yes: bool) -> None:
        self._logged_in = yes
        if yes:
            self._answers = True
            self._answered.set()
        self._settle()

    # --- The gate ---

    async def _gate(self, route: Route, **kwargs):
        if _past.get():
            return await self._request(route, **kwargs)
        if not self.there:
            raise DiscordAway()
        call = _Call(bool(kwargs.get("files")))
        ctx = contextvars.copy_context()
        ctx.run(_call.set, call)
        task = asyncio.get_running_loop().create_task(self._request(route, **kwargs), context=ctx)
        try:
            while not (await asyncio.wait({task}, timeout=LOOK_SECS))[0]:
                if call.hangs() and not call.told:
                    call.told = True
                    self.ask()
                if not self.there and not call.limited:
                    raise DiscordAway("let go")
            return task.result()
        except DiscordAway:
            raise
        except discord.HTTPException as exc:
            if exc.status < 500 or await self.ask():
                raise
            raise DiscordAway(str(exc)) from exc
        except LINE_FAULTS as exc:
            # Also when the probe is fine: nobody knows whether this one arrived.
            await self.ask()
            raise DiscordAway(type(exc).__name__) from exc
        except (AttributeError, RuntimeError) as exc:
            if self._logged_in:
                raise
            raise DiscordAway("no session") from exc   # the client was being tidied up
        finally:
            if not task.done():
                task.cancel()
                await asyncio.gather(task, return_exceptions=True)

    async def _on_start(self, _session, _ctx, _params) -> None:
        if call := _call.get():
            call.since, call.limited = time.monotonic(), False

    async def _on_end(self, _session, _ctx, params: aiohttp.TraceRequestEndParams) -> None:
        if call := _call.get():
            call.since, call.limited = time.monotonic(), params.response.status == 429
            if params.response.status >= 500:
                self.ask()

    async def _on_fault(self, _session, _ctx, params: aiohttp.TraceRequestExceptionParams) -> None:
        if _call.get() and isinstance(params.exception, Exception):
            self.ask()

    # --- The probe ---

    def ask(self) -> asyncio.Task[bool]:
        """Ask Discord itself. One at a time: who asks meanwhile gets the same answer."""
        if self._asking is None or self._asking.done():
            # A context of its own, or the probe would count as the call that asked.
            self._asking = asyncio.get_running_loop().create_task(
                self._ask(), context=contextvars.Context())
        return self._asking

    async def _ask(self) -> bool:
        answers, before = await self._probe(), self._answers
        if answers != before:
            self._set_answers(answers)
        if not answers and (before or self._watch is None or self._watch.done()):
            # One that is left of an earlier outage may be in its longest pause.
            if self._watch:
                self._watch.cancel()
            self._watch = asyncio.get_running_loop().create_task(self._keep_asking())
        return answers

    async def _keep_asking(self) -> None:
        pauses = iter(PROBE_PAUSES)
        pause = PROBE_PAUSES[-1]
        while not self._answers and not self._stopped:
            pause = next(pauses, pause)
            await asyncio.sleep(pause)
            if await self._probe() and not self._answers:
                self._set_answers(True)

    async def _probe(self) -> bool:
        """One small call, past discord.py and its five tries. Any answer counts."""
        token = self._bot.http.token
        logged_in = self._logged_in and token
        try:
            async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=PROBE_SECS)) as session:
                async with session.get(
                        Route.BASE + ("/users/@me" if logged_in else "/gateway"),
                        headers={"Authorization": f"Bot {token}"} if logged_in else None,
                        proxy=self._bot.http.proxy, proxy_auth=self._bot.http.proxy_auth) as answer:
                    return answer.status < 500
        except LINE_FAULTS:
            return False

    async def wait_there(self) -> None:
        await self._is_there.wait()

    async def wait_answer(self) -> None:
        """Until the probe gets an answer, logged in or not."""
        await self._answered.wait()

    def stop(self) -> None:
        self._stopped = True
        for task in (self._asking, self._watch):
            if task:
                task.cancel()


_now: Reach | None = None


def install(bot: discord.Client) -> Reach:
    global _now
    _now = Reach(bot)
    return _now


def current() -> Reach | None:
    return _now


def there() -> bool:
    """Without a client that put a gate up (a test, a script) nothing is away."""
    return _now is None or _now.there


def since() -> float | None:
    """When it went away, as wall time. None while it is there."""
    return None if _now is None else _now._since


def away_secs() -> float:
    return 0.0 if _now is None else _now.away_secs()


def listen(listener: Callable[[bool], None]) -> None:
    if _now is not None:
        _now._listeners.append(listener)


def logged_in(yes: bool) -> None:
    if _now is not None:
        _now.logged_in(yes)


def gateway_lost() -> None:
    """The gateway dropping says little by itself, calls may still work. So ask."""
    if _now is not None and _now.there:
        _now.ask()


def stop() -> None:
    if _now is not None:
        _now.stop()


async def wait_there() -> None:
    if _now is not None:
        await _now.wait_there()


_telling: set[asyncio.Task[None]] = set()


def when_there(work: Coroutine[Any, Any, None]) -> None:
    """Do *work* in the background, once Discord can be reached."""
    async def wait() -> None:
        try:
            await wait_there()
        except BaseException:
            work.close()
            raise
        try:
            await work
        except Exception:
            log.warning("What waited for Discord failed", exc_info=True)

    task = asyncio.get_running_loop().create_task(wait())
    _telling.add(task)
    task.add_done_callback(_telling.discard)


@contextmanager
def past_the_gate():
    """For the login, which is what makes Discord reachable. Nothing that starts a
    task belongs in here: the task would go past it too."""
    token = _past.set(True)
    try:
        yield
    finally:
        _past.reset(token)
