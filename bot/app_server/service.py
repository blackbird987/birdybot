"""Opens and closes the app's port, and makes codes and forgets devices, for the
``/app`` commands, for the app itself and for this machine (``pc_door.py``).

The port is open only while somebody could use it: a device is paired, or a
pairing code is waiting. So a bot whose owner never ran ``/app pair`` listens on
nothing at all. Nothing in here may hold up the bot or stop it, at the start, in
between, or when it shuts down: what goes wrong is logged by its type, and tried
again later.
"""

from __future__ import annotations

import asyncio
import logging
import secrets
import time
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any

from aiohttp import web

from bot.app_server import tailnet
from bot.app_server.access import (
    APP, DISCORD, MAX_DEVICES, PC, Access, AppProblem, Device, DevicesFull, DevicesUnreadable, Forgotten, Offer, Paired,
)
from bot.app_server.builds import Builds
from bot.app_server.inbox import Inbox
from bot.app_server.pc_door import PcDoor, folder_in
from bot.app_server.pings import Pings
from bot.app_server.push import Pusher
from bot.app_server.search import Search
from bot.app_server.source import Source
from bot.app_server.tailnet import LOOPBACK, Tailnet, TailnetDown, Whereabouts
from bot.app_server.web import SHUTDOWN_SECS, SILENT_LOG, Api, Files
from bot.engine import notices

log = logging.getLogger(__name__)

# How often an address that is not there is tried again, and how often an open
# port is checked for being needed at all.
RETRY_SECS = 30.0
# An address of this machine hardly ever changes.
ADDRESS_SECS = 300.0
OPEN_WAIT_SECS = 5.0
STOP_SECS = 5.0
TELL_SECS = 30.0

_FROM = {DISCORD: "in Discord", PC: "on the bot's PC"}


class AppServer:
    """Made and used on the event loop only."""

    def __init__(self, *, access: Access, source: Source, inbox: Inbox, builds: Builds,
                 files: Files, port: int, host: str = "",
                 tell_owner: Callable[[str], Awaitable[None]] | None = None,
                 push: Pusher | None = None, pings: Pings | None = None,
                 whereabouts: Whereabouts | None = None, store: Any = None,
                 door: Path | None = None, search: Search | None = None) -> None:
        self._access = access
        self._source = source
        self._inbox = inbox
        self._builds = builds
        self._api = Api(access, source, inbox, files, self._hosts, offer=self.pair, paired=self._paired,
                        forgotten=self._forgotten, push=push, pings=pings, whereabouts=whereabouts, search=search)
        self._pings = pings
        self._search = search
        self._tell_owner = tell_owner
        # Where this machine itself asks for a code. Not tied to the port: without a
        # paired device that is closed, and a code opens it.
        self._door = PcDoor(door, lambda: self.pair(source=PC)) if door else None
        self._store = store         # where the notices are kept
        self._telling: set[asyncio.Task] = set()
        self._port = port
        self._host = host          # only for tests: instead of the tailnet
        self._net: Tailnet | None = None
        self._net_at = 0.0
        self._runner: web.AppRunner | None = None
        self._sites: dict[str, web.TCPSite] = {}
        self._wake = asyncio.Event()
        self._changed = asyncio.Condition()
        self._stopping = False
        self._said: str | None = None

    @property
    def source(self) -> Source:
        """What the pages are made from."""
        return self._source

    # --- The port ---

    async def run(self) -> None:
        """Keeps the port as it should be until ``stop``. Never raises."""
        if not self._port:
            return
        # Not tied to the port: a push service is reached without the tailnet.
        if self._pings is not None and not self._stopping:
            self._pings.start()
        if self._door is not None and not self._stopping:
            self._door.start()
        while not self._stopping:
            self._wake.clear()
            wanted = True
            try:
                wanted = self._access.wanted()
                self._forgotten()
                if wanted:
                    await self._open()
                else:
                    await self._close()
                if self._sites:
                    await self._source.run(self._access.save_seen)
            except TailnetDown as exc:
                self._say(str(exc))
            except DevicesUnreadable:
                self._say("The list of paired devices can't be read, so nobody gets in.")
            except Exception as exc:
                self._say(f"The port could not be opened ({type(exc).__name__}).")
            async with self._changed:
                self._changed.notify_all()
            try:
                await asyncio.wait_for(self._wake.wait(), RETRY_SECS if wanted else None)
            except TimeoutError:
                pass

    def _say(self, problem: str | None) -> None:
        """Once, and not every half minute."""
        if problem and problem != self._said:
            log.warning("App: %s Trying again every %.0f s.", problem, RETRY_SECS)
        self._said = problem

    async def _open(self) -> None:
        net = await self._read_net()
        # This machine itself as well: `tailscale serve` comes from there when it
        # puts https in front. It gives nobody on this machine anything new.
        addresses = tuple(dict.fromkeys((*net.addresses, LOOPBACK)))
        for address in set(self._sites) - set(addresses):
            await self._sites.pop(address).stop()
        if self._runner is None:
            self._runner = web.AppRunner(
                self._api.make_app(), access_log=None, logger=SILENT_LOG, shutdown_timeout=SHUTDOWN_SECS)
            await self._runner.setup()
        problem, fresh = None, False
        for address in addresses:
            if address in self._sites or self._stopping:
                continue
            site = web.TCPSite(self._runner, address, self._port)
            try:
                await site.start()
            except OSError as exc:
                problem = f"Port {self._port} could not be opened on this machine (error {exc.errno})."
                continue
            self._sites[address] = site
            if len(self._sites) == 1:
                log.info("App: listening on port %d", self._port)
                fresh = True
        self._say(problem)
        if fresh:
            self._look()
            await self._builds.refresh()

    def _look(self) -> None:
        """The search takes in what is new. Only when there is an app to search from."""
        try:
            if self._search is not None and not self._stopping:
                self._search.look()
        except Exception as exc:
            log.warning("App: the index of the search did not start (%s)", type(exc).__name__)

    async def _close(self) -> None:
        runner, self._runner = self._runner, None
        was_open, self._sites, self._said = bool(self._sites), {}, None
        if runner is not None:
            await runner.cleanup()
        if was_open:
            log.info("App: the port is closed")

    async def _read_net(self, *, fresh: bool = False) -> Tailnet:
        if self._host:
            self._net = Tailnet((self._host,), ("localhost",))
        elif fresh or self._net is None or time.monotonic() - self._net_at > ADDRESS_SECS:
            try:
                self._net = await asyncio.to_thread(tailnet.read, self._port)
            except TailnetDown:
                # A port that is open stays open: the address comes back.
                if fresh or not self._sites:
                    raise
            self._net_at = time.monotonic()
        return self._net

    def _is_open(self) -> bool:
        """For the owner's devices, which is more than for this machine alone."""
        return self._net is not None and any(a in self._sites for a in self._net.addresses)

    def _hosts(self) -> frozenset[str]:
        return frozenset((*self._net.names, *self._net.addresses)) if self._net else frozenset()

    async def stop(self) -> None:
        """Takes seconds at most, and never raises."""
        self._stopping = True
        self._wake.set()
        if self._door is not None:
            await self._door.stop()
        # They ask the source like a page does. What they were sending stays due.
        if self._pings is not None:
            await self._pings.stop()
        # It asks the inbox what a message says.
        if self._search is not None:
            await self._search.stop()
        # Then: a message that is half way has to reach the session or the
        # restart queue, and the bot drains right after this.
        try:
            await self._inbox.stop()
        except Exception as exc:
            log.warning("App: messages did not end cleanly (%s)", type(exc).__name__)
        self._api.stop()
        self._source.stop()
        for task in self._telling:
            task.cancel()
        ends = [asyncio.create_task(self._close()), asyncio.create_task(self._builds.stop())]
        done, late = await asyncio.wait(ends, timeout=STOP_SECS)
        for task in late:
            task.cancel()
        for task in done:
            if task.exception() is not None:
                log.warning("App: did not close cleanly (%s)", type(task.exception()).__name__)

    # --- Devices ---

    async def pair(self, by: str = "", source: str = DISCORD) -> Offer:
        """A code for one more device, and the link that has it. ``by`` is the
        device that asks (its hash), or nothing when no device does. Raises
        ``AppProblem``, and ``NotPaired`` when that device was just forgotten."""
        if not self._port:
            raise AppProblem("The app is turned off on this machine (`APP_PORT` is 0).")
        try:
            net = await self._read_net(fresh=True)
        except TailnetDown as exc:
            raise AppProblem(f"{exc} The app needs it, so turn it on and try again.") from None
        failed_before = self._builds.failed
        await self._builds.refresh()
        if not await asyncio.to_thread(self._builds.exists):
            raise AppProblem(self._no_build(failed_before))
        id_ = secrets.token_hex(4)
        try:
            code = self._access.new_code(by, source=APP if by else source, id_=id_)
        except DevicesFull:
            raise AppProblem(f"There are {MAX_DEVICES} paired devices already. Forget one first.") from None
        except DevicesUnreadable:
            raise AppProblem("The list of paired devices can't be read, so nobody gets in and nothing was changed.") from None
        is_open = await self._wait_until_open()
        until = self._access.code_until()
        if not is_open or until is None:
            self._access.drop_code()
            raise AppProblem(f"{self._said or 'The port did not open.'} There is no code yet, try again later.")
        link, note = net.https_link, ""
        if link is None or LOOPBACK not in self._sites:
            link, note = f"http://{net.link_host}:{self._port}", self._no_https(net)
        self._code_made(id_, by, source)
        return Offer(code, f"{link}/#/pair/{code}", until, self._builds.running, note)

    def _code_made(self, id_: str, by: str, source: str) -> None:
        """Every device hears of it, except when there is none yet."""
        try:
            maker = next((d for d in self._access.devices() if d.hash == by), None)
            if self._store is not None and self._access.devices():
                notices.keep(self._store, "code", id_, (
                    f"{maker.name} asked for a code" if maker else f"Somebody asked for a code {_FROM[source]}")
                    + ". It lets one more device into this app and works for five minutes.")
        except DevicesUnreadable:
            pass    # then nobody gets in

    def _paired(self, new: Paired) -> None:
        """A device came in. Every other one hears of it. In Discord the owner hears
        of one that did not come in with a code from there. Holds nothing up."""
        whose = f"from {new.added_by}" if new.added_by else f"made {_FROM[new.source]}"
        if self._store is not None:
            notices.clear(self._store, "code", new.code_id)
            if not new.alone:
                # Not to be cleared by the one that came in, nor by the one that let
                # it in, or a lost phone silences its own alarm.
                notices.keep(self._store, "device", new.id, (
                    f"{new.name} came in with a code {whose}. If that was not "
                    "you, forget it under Devices and apps" + (
                        f", and {new.added_by} as well." if new.added_by else ".")),
                    not_by=filter(None, (new.id, new.by_id)))
        if not (new.added_by or new.source == PC) or self._tell_owner is None or self._stopping:
            return
        same = f", and the same for `{new.added_by}`" if new.added_by else ""

        async def tell() -> None:
            try:
                await asyncio.wait_for(self._tell_owner(
                    f"📱 `{new.name}` can now open the own app. It was added with a code "
                    + (f"from `{new.added_by}`" if new.added_by else whose) +
                    f". If that was not you, run `/app forget {new.name}`{same}."), TELL_SECS)
            except Exception as exc:
                log.warning("App: could not say that a device was added (%s)", type(exc).__name__)

        task = asyncio.create_task(tell())
        self._telling.add(task)
        task.add_done_callback(self._telling.discard)

    def _forgotten(self) -> None:
        """What was said about a device that is not in any more goes with it."""
        if self._store is not None:
            notices.clear(self._store, "device", but=[d.id for d in self._access.devices()])

    @staticmethod
    def _no_https(net: Tailnet) -> str:
        first = "" if net.has_certs else (
            "press Enable HTTPS on the DNS page of the Tailscale admin console, then ")
        return ("This link has no https. Voice does not work on it, and the installed apps refuse it. "
                f"To switch that on, {first}run `python scripts/app_https.py on` on the bot's machine, "
                "and then ask for a new code.")

    def _no_build(self, failed_before: bool) -> str:
        if not self._builds.running:
            return "There is no app to open yet. Build it with `python scripts/app_build.py`."
        again = "The last try to build the app failed, so I started another. " if failed_before else (
            "There is no app to open yet, so I started building it. ")
        return again + "Try again in a few minutes."

    async def _wait_until_open(self) -> bool:
        async def opened() -> None:
            async with self._changed:
                self._wake.set()
                await self._changed.wait_for(self._is_open)

        try:
            await asyncio.wait_for(opened(), OPEN_WAIT_SECS)
        except TimeoutError:
            # It can be open while the first look at the build still runs.
            return self._is_open()
        return True

    async def devices(self) -> tuple[list[Device], str]:
        """The paired devices, and what there is to say about the app itself. For
        the owner in Discord, who has seen with this who came in."""
        try:
            devices = self._access.devices()
        except DevicesUnreadable:
            raise AppProblem("The list of paired devices can't be read, so nobody gets in.") from None
        note = ""
        if self._builds.running:
            note = "A newer version of the app is being built."
        elif devices and not await asyncio.to_thread(self._builds.is_current):
            note = "The app is older than the bot" + (
                ": the last build failed." if self._builds.failed else ". It is built again with the next code.")
        if devices and not self._is_open():
            note = " ".join(filter(None, (self._said or "The port is not open yet.", note)))
        if self._store is not None:
            for kind in ("code", "device"):
                notices.clear(self._store, kind)
        return devices, note

    def forget(self, name: str) -> Forgotten | None:
        """At once: the next request with its token is refused. None when no
        device has that name."""
        try:
            gone = self._access.forget(name)
        except DevicesUnreadable:
            raise AppProblem("The list of paired devices can't be read, so nothing changed.") from None
        except OSError:
            raise AppProblem("The change could not be saved, so the device can still get in.") from None
        self._forgotten()
        self._wake.set()
        return gone


def for_bot(bot, store, runner, inbox: Inbox,  # noqa: ANN001
            tell_owner: Callable[[str], Awaitable[None]], *,
            resumed: Callable[[], bool] = lambda: True) -> AppServer:
    """The server of the running bot. Reads its settings and opens nothing.
    ``inbox`` and ``tell_owner`` come from the Discord layer, which this package
    never imports. ``resumed``: what a restart cut off was started again."""
    from bot import config
    from bot.app_server import capture
    from bot.engine import plan_usage, quiet
    from bot.store import file_store, history, picture_store

    def look() -> capture.Capture:
        return capture.take(
            store=store, runner=runner, forum_projects=bot._forums.forum_projects, now=time.time(),
            desk=inbox.desk())

    access = Access(config.APP_DEVICES_FILE)
    source = Source(capture=look, store=store, history_file=history.HISTORY_FILE,
                    events_file=config.EVENT_LOG_FILE, usage=plan_usage.get_plan_usage,
                    # The one the bot writes to, because reading has to know when
                    # it puts a small one in the place of an old one.
                    pictures=picture_store.current() or picture_store.PictureStore(config.PICTURES_DIR),
                    files=file_store.current() or file_store.FileStore(config.FILES_DIR))
    push = Pusher(config.APP_PUSH_KEY_FILE)
    whereabouts = Whereabouts()
    return AppServer(
        access=access, source=source, inbox=inbox, store=store,
        search=Search(config.SEARCH_FILE, config.EVENT_LOG_FILE, inbox),
        builds=Builds(config.APP_DIR), files=Files(config.APP_DIR),
        port=config.APP_PORT, host=config.APP_HOST, tell_owner=tell_owner,
        push=push, whereabouts=whereabouts, door=folder_in(config.DATA_DIR), pings=Pings(
            access, source, push, config.APP_PINGS_FILE,
            # Before that every session looks as if it were gone, or at rest.
            ready=lambda: bot._ready_event.is_set() and bot.is_ready() and resumed(),
            quiet=lambda: quiet.quiet_until(store) is not None, away=whereabouts.is_away))
