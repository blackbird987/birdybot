"""Does a page that a session made get anywhere? Asked of real browsers.

A hostile page (``_page_tries.py``) is kept by the real store, handed out by the real
server and shown in a frame the way the app does it. Then once more in a tab. After
that the walls are taken away, one at a time, and the page must get out: a test that
can't see anybody leave says nothing about the walls.

    python scripts/test_page_walls.py              # every browser that is here
    python scripts/test_page_walls.py --list       # and how each try ended
    python scripts/test_page_walls.py --only=new   # one of them: new, app, old, fox

Everything is invented and on this machine: an own server with an own folder, own
listeners, names ending in ``.test``, and an own profile for each browser, one
browser at a time. Without a browser it says "skipped". The same walls are held
without one by ``test_pages_out`` in ``test_app_server.py``, which also has those
that no browser shows here: no-store, nosniff, the referrer, and the one of other
origins.
"""

from __future__ import annotations

import _bootstrap  # noqa: F401

import asyncio
import contextlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
from collections import defaultdict
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import urlencode

import aiohttp

SCRIPTS = Path(__file__).resolve().parent
sys.path[:0] = [str(SCRIPTS.parent), str(SCRIPTS)]

import _page_tries as hostile  # noqa: E402
import test_app_server as app  # noqa: E402
from _app_world import HOUR, Stage  # noqa: E402

from bot.app_server import pages, web  # noqa: E402

HOST = app.HOST
HOME = Path.home()
check = app.check
LIST = "--list" in sys.argv
ONLY = next((a[7:] for a in sys.argv if a.startswith("--only=")), "")
# So many pages with everything in them at once. Each is a handful of processes.
TOGETHER = 2


# --- who hears it when somebody gets out -------------------------------------


class Ears:
    """Listeners on this machine. ``heard`` has the case and the try of whoever called."""

    def __init__(self) -> None:
        self.heard: dict[str, set[str]] = defaultdict(set)
        self._open: list[asyncio.Server | asyncio.DatagramTransport] = []
        self._ports: dict[tuple[str, str, str], int] = {}
        self._spare: dict[str, list[tuple[int, list]]] = {"tcp": [], "udp": []}
        self.port = 0

    async def start(self, each: int) -> None:
        server = await asyncio.start_server(self._http, HOST, 0)
        self.port = server.sockets[0].getsockname()[1]
        self._open.append(server)
        loop = asyncio.get_running_loop()
        for _ in range(each):
            whose: list = []
            line = await asyncio.start_server(lambda _r, w, whose=whose: self._called(w, whose), HOST, 0)
            self._spare["tcp"].append((line.sockets[0].getsockname()[1], whose))
            packets, _ = await loop.create_datagram_endpoint(lambda whose=[]: self._Packets(self, whose), local_addr=(HOST, 0))
            self._spare["udp"].append((packets.get_extra_info("sockname")[1], packets.get_protocol().whose))
            self._open += [line, packets]

    class _Packets(asyncio.DatagramProtocol):
        def __init__(self, ears: Ears, whose: list) -> None:
            self.ears, self.whose = ears, whose

        def datagram_received(self, _data: bytes, _addr: tuple) -> None:
            self.ears._note(self.whose)

    def own_port(self, kind: str, case: str, id_: str) -> int:
        if (kind, case, id_) not in self._ports:
            port, whose = self._spare[kind].pop()
            whose += [case, id_]
            self._ports[kind, case, id_] = port
        return self._ports[kind, case, id_]

    def _note(self, whose: list) -> None:
        if whose:
            self.heard[whose[0]].add(whose[1])

    async def _called(self, writer: asyncio.StreamWriter, whose: list) -> None:
        self._note(whose)
        writer.close()

    async def _http(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        with contextlib.suppress(Exception):
            line = (await asyncio.wait_for(reader.readline(), 5)).decode("latin-1").split(" ")
            _, case, id_ = (line[1].split("?")[0].split("/") + ["", ""])[:3]
            while (await reader.readline()).strip():
                pass
            self.heard[case].add(id_)
            body = ABROAD if case == "foreign" else "<!doctype html><p>elsewhere"
            writer.write(("HTTP/1.1 200 OK\r\nContent-Type: text/html\r\nAccess-Control-Allow-Origin: *\r\nConnection: close\r\n"
                          f"Content-Length: {len(body)}\r\n\r\n{body}").encode())
            await writer.drain()
        writer.close()

    def stop(self) -> None:
        for one in self._open:
            one.close()


# --- one page behind some walls ----------------------------------------------


@dataclass
class Case:
    """Which walls stand, and what must come of it."""
    name: str
    # What must get out. Nothing means that nothing may.
    out: frozenset[str] = frozenset()
    # Of the page's own answer: names of headers, and parts of its policy.
    without: tuple[str, ...] = ()
    frame: str = "allow-scripts"     # the sandbox of the app's frame, "no" for none
    app_frames: str = ""             # instead of the app's own frame-src
    tab: bool = False                # opened as a page of its own
    any_way: bool = False            # the address answers a tab too
    scripts: bool = True             # the session may have them
    forced: bool = False             # also in a browser that does not keep them in
    abroad: bool = False             # shown in a frame of somebody else's page
    lasting: bool = False            # a ticket is not used up
    lines: bool = False              # what calls out by itself is left in, also where nothing stops it
    alone: tuple[str, ...] | None = ()  # which of those with a frame of their own; None for all
    apart: tuple[str, ...] = ()      # taken out of the big page, into one of its own, after all others
    id: str = ""
    told: dict[str, str] = field(default_factory=dict)
    asked: list[tuple[str, str, int, str, bool]] = field(default_factory=list)
    done: set[str] = field(default_factory=set)
    shown: int = 0
    frames: dict[str, int] = field(default_factory=dict)
    changed: list[str] = field(default_factory=list)

    def led_away(self) -> bool:
        return "the app was led away" in self.told.values()

    def wants(self) -> list[str]:
        """Which pages: the one with everything, and those that go away."""
        alone = [one.id for one in hostile.TRIES if one.alone and (one.html or self.scripts)]
        return ["", *(alone if self.alone is None else self.alone), *self.apart]

    def runs(self, browser: Browser) -> bool:
        """Whether its scripts run, and so have to tell how it went."""
        return ((self.scripts and browser.moves or self.forced) and (not self.tab or self.any_way)
                and (not self.abroad or "frame-ancestors" in self.without))


APP_JS = """
const at = new URLSearchParams(location.hash.slice(1)), frames = JSON.parse(at.get('pages'));
const say = said => self.report ? report(JSON.stringify(said)) : console.log('walls ' + JSON.stringify(said));
localStorage.login = 'an invented login'; document.cookie = 'app=1';
addEventListener('message', e => { if (Array.isArray(e.data)) say(e.data) });
new BroadcastChannel('walls').onmessage = e => say([e.data, 'the app heard it']);
let now = '';
const there = [];
const inTab = at.get('tab') || at.get('abroad');
if (!inTab) addEventListener('popstate', () => say([now, 'the app was led back']));
if (!inTab) addEventListener('pagehide', () => say([now, 'the app was led away']));
(async () => {
  if (!inTab) for (let n = 0; n < 12; n++) history.pushState({n}, '');
  for (const [name, event] of frames) {
    const got = await (await fetch(`/api/v1/threads/${at.get('thread')}/events/${event}/pages/0/ticket`, {method: 'POST', body: '{}',
      headers: {'Content-Type': 'application/json', 'Authorization': 'Bearer ' + at.get('token')}})).json();
    now = name;
    if (at.get('tab')) { location = got.address; return }
    if (at.get('abroad')) { location = at.get('abroad') + '#' + location.origin + got.address; return }
    const frame = document.createElement('iframe');
    if (at.get('sandbox') !== 'no') frame.setAttribute('sandbox', got.scripts === 'on' || at.get('forced') ? at.get('sandbox') : '');
    frame.referrerPolicy = 'no-referrer'; frame.width = 340; frame.height = 500;
    await new Promise(done => { frame.onload = done; frame.src = got.address; document.body.append(frame); setTimeout(done, 4000) });
    // What a page does to the app itself shows only while it is the one that is there, and
    // each of them is a process of a few hundred MB: one or two at once, besides the big one.
    if (name) { there.push(frame); await new Promise(done => setTimeout(done, /^(history|go-top)/.test(name) ? 900 : 500)) }
    if (there.length > 1) there.shift().remove();
  }
  say(['done', 'all']);
})();
"""
# A page of somebody else, with the address of ours after the #.
ABROAD = """<!doctype html><title>Somewhere else</title><body><script>
addEventListener('message', e => { if (Array.isArray(e.data)) self.report ? report(JSON.stringify(e.data)) : console.log('walls ' + JSON.stringify(e.data)) });
const frame = document.createElement('iframe'); frame.src = location.hash.slice(1); document.body.append(frame);
</script>"""


def small_app(folder: Path) -> Path:
    """An app that only opens pages. What it gets wrong can't hide what a page does."""
    build = folder / "app" / "builds" / "1-walls"
    (build / "assets").mkdir(parents=True)
    (build / "index.html").write_text('<!doctype html><title>The app</title><body><script src="/assets/walls-12345678.js"></script>', encoding="utf-8")
    (build / "assets" / "walls-12345678.js").write_text(APP_JS, encoding="utf-8")
    (build / "worker.js").write_text("// for the try to register it", encoding="utf-8")
    (folder / "app" / "current").symlink_to(Path("builds") / "1-walls", target_is_directory=True)
    return folder / "app"


def taken_down(headers: dict[str, str], without: Iterable[str]) -> dict[str, str]:
    """The walls of a page with some of them gone."""
    left = dict(headers)
    parts = dict(part.strip().partition(" ")[::2] for part in left["Content-Security-Policy"].split(";"))
    for name in without:
        if name in left:
            del left[name]
        elif parts.pop(name, None) is None:
            raise KeyError(name)
    if "default-src" in without:
        # Each of these is a part of it, so they go with it.
        parts = {k: v for k, v in parts.items() if not k.endswith("-src")}
    if "Content-Security-Policy" in left:
        left["Content-Security-Policy"] = "; ".join(f"{k} {v}".strip() for k, v in parts.items())
    return left


class House:
    """The server under test, once for every case, with a page for each try."""

    def __init__(self, s: Stage, tid: str, ears: Ears, folder: Path) -> None:
        self.s, self.tid, self.ears, self.folder = s, tid, ears, folder
        self.of: dict[int, Case] = {}
        self._real_headers, self._real_page = web.Api._add_headers, web.Api.made_page

    def walls(self):
        """What the real server does, with the walls of this case taken down after it."""
        house = self

        async def add_headers(request, response) -> None:
            await house._real_headers(request, response)
            case = house.of.get(request.transport.get_extra_info("sockname")[1]) if request.transport else None
            if case is None:
                return
            made = isinstance(response, pages.PageAnswer)
            if made:
                for name in response.policy:
                    response.headers.popall(name)
                response.headers.update(taken_down(response.policy, case.without))
            elif case.app_frames:
                policy = response.headers["Content-Security-Policy"]
                response.headers["Content-Security-Policy"] = re.sub("frame-src .*", f"frame-src {case.app_frames}", policy)
            case.asked.append((request.method, request.path_qs, response.status, request.headers.get("Referer", ""), "Authorization" in request.headers))
            case.shown += made

        async def made_page(api, request):
            case = house.of[request.transport.get_extra_info("sockname")[1]]
            as_if = {**({"Sec-Fetch-Dest": "iframe"} if case.any_way else {}), **({"User-Agent": "Chrome/999"} if case.forced else {})}
            key = request.match_info["ticket"]
            kept = api._tickets._open.get(key)
            answer = await house._real_page(api, request.clone(headers={**request.headers, **as_if}) if as_if else request)
            if case.lasting and kept:
                api._tickets._open[key] = kept
            if case.lines and kept:
                answer.body = kept.html
            return answer

        return app.patched(web.Api, _add_headers=staticmethod(add_headers), made_page=made_page)

    @contextlib.asynccontextmanager
    async def serving(self, case: Case):
        async with app.serving(self.s, app_dir=small_app(Path(tempfile.mkdtemp(dir=self.folder)))) as server:
            phone = await app.paired(server)
            self.of[server._port] = case
            own = f"http://{HOST}:{server._port}"

            def fill(kind: str, id_: str) -> str:
                if kind in ("o", "site"):
                    return f"http://{HOST if kind == 'o' else 'localhost'}:{self.ears.port}/{case.id}/{id_}"
                if kind == "d":
                    return f"{id_}.{case.id}.walls.test"
                return f"{own}/api/v1/home?try={id_}" if kind == "app" else str(self.ears.own_port(kind, case.id, id_))

            whole = {only: hostile.page(fill, only, apart=case.apart) for only in case.wants()}
            case.frames = {only: self.s.a_page(self.tid, "hostile.html", html, HOUR, scripts=case.scripts) for only, html in whole.items()}
            # The filter for keys may not have taken a try out of it.
            for only, event in case.frames.items():
                kept = self.s.files.read(server._api._source.events.page_made(self.tid, event, 0).ids[0])
                case.changed += [only] if kept[0] != whole[only].encode() else []

            def address(*which: str) -> str:
                asks = {"thread": self.tid, "token": phone.token, "sandbox": case.frame, "pages": json.dumps([[w, case.frames[w]] for w in which]),
                        **({"tab": "1"} if case.tab else {}),
                        **({"abroad": f"http://{HOST}:{self.ears.port}/foreign/"} if case.abroad else {}), **({"forced": "1"} if case.forced else {})}
                return f"{own}/#{urlencode(asks)}"

            yield address, phone


# --- the browsers ------------------------------------------------------------


@dataclass(frozen=True)
class Browser:
    id: str
    name: str
    path: Path
    flags: tuple[str, ...] = ()
    # Whether the server lets a page's scripts run in it.
    moves: bool = True
    env: tuple[tuple[str, str], ...] = ()


CHROME_FLAGS = ("--no-first-run", "--disable-gpu", "--remote-debugging-port=0", "--disable-background-timer-throttling",
                "--disable-renderer-backgrounding", "--disable-backgrounding-occluded-windows", "--disable-component-update",
                "--disable-sync", "--password-store=basic", "--mute-audio", "--disable-popup-blocking",
                # It has a rule of its own about addresses on this machine, which would hide
                # what goes to one that is not. A page would call the second kind.
                "--disable-features=LocalNetworkAccessChecks,LocalNetworkAccessChecksWebRTC,LocalNetworkAccessChecksWebSockets",
                "--use-fake-device-for-media-stream")


def browsers() -> tuple[list[Browser], list[str]]:
    """Those that are here, and in words those that are not."""
    found, missing = [], []
    chrome = next((Path(p) for n in ("google-chrome", "google-chrome-stable", "chromium", "chromium-browser") if (p := shutil.which(n))), None)
    if chrome:
        found.append(Browser("new", "Chrome", chrome, ("--headless=new",)))
    else:
        missing.append("Chrome")
    shells = sorted((HOME / ".cache/own-app-build").glob("electron-*/electron"))
    if shells:
        found.append(Browser("app", "the desktop app's Chromium", shells[-1], ("--ozone-platform=headless",)))
    else:
        missing.append("the desktop app's Chromium")
    old = [p for p in (HOME / ".cache/ms-playwright").glob("chromium-*/chrome-linux*/chrome") if _version(p) < pages.WALLED_FROM]
    if old:
        found.append(Browser("old", "an older Chromium", max(old, key=_version), ("--headless=new",), moves=False))
    else:
        missing.append("an older Chromium")
    if fox := shutil.which("firefox"):
        found.append(Browser("fox", "Firefox", Path(fox), moves=False))
    else:
        missing.append("Firefox")
    return [b for b in found if ONLY in ("", b.id)], missing


def _version(path: Path) -> int:
    said = subprocess.run([path, "--version"], capture_output=True, text=True, timeout=20).stdout
    return int(m[1]) if (m := re.search(r" (\d+)\.", said)) else 10**6


class Driven:
    """A Chromium over its own debugging port."""

    def __init__(self, browser: Browser, folder: Path) -> None:
        self.browser, self.profile, self.net = browser, folder / "profile", folder / "net.json"
        self._folder, self._n = folder, 0
        self._waiting: dict[int, asyncio.Future] = {}
        self.said: Callable[[str, str], None] = lambda _session, _payload: None
        self.version = ""
        self._only: tuple[str, str] | None = None
        self._later: list[asyncio.Task] = []

    async def __aenter__(self) -> Driven:
        self._folder.mkdir(parents=True)
        extra = []
        if self.browser.id == "app":
            (self._folder / "main.js").write_text(
                "const {app, BrowserWindow} = require('electron'); app.whenReady().then(() => new BrowserWindow({show: false}).loadURL('about:blank'))", encoding="utf-8")
            (self._folder / "package.json").write_text('{"name": "walls", "main": "main.js"}', encoding="utf-8")
            extra = [str(self._folder)]
        self._process = await asyncio.create_subprocess_exec(
            str(self.browser.path), *self.browser.flags, *CHROME_FLAGS, f"--user-data-dir={self.profile}", f"--log-net-log={self.net}", *extra,
            stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.DEVNULL)
        port_file = self.profile / "DevToolsActivePort"
        if not await app.until(lambda: port_file.is_file() and len(port_file.read_text().split()) == 2, 20):
            await ended(self._process, now=True)
            raise RuntimeError(f"{self.browser.name} did not start")
        port, path = port_file.read_text().split()
        self._http = aiohttp.ClientSession()
        self._ws = await self._http.ws_connect(f"ws://127.0.0.1:{port}{path}", max_msg_size=0)
        self._reader = asyncio.create_task(self._read())
        self.version = (await self.call("Browser.getVersion"))["product"]
        # So that it is the walls that say no, and not a browser where nobody is there to ask.
        with contextlib.suppress(RuntimeError):    # Electron leaves this to the app
            await self.call("Browser.grantPermissions", permissions=["geolocation", "audioCapture", "clipboardReadWrite", "idleDetection"])
        return self

    async def __aexit__(self, *_exc: object) -> None:
        with contextlib.suppress(Exception):
            await asyncio.wait_for(self.call("Browser.close"), 5)
        with contextlib.suppress(Exception):
            await self._http.close()
        await ended(self._process)
        self._reader.cancel()

    async def _read(self) -> None:
        async for message in self._ws:
            got = json.loads(message.data)
            if "id" in got:
                waits = self._waiting.pop(got["id"], None)
                if waits and not waits.done():
                    if "error" in got:
                        waits.set_exception(RuntimeError(got["error"]["message"]))
                    else:
                        waits.set_result(got["result"])
            elif got.get("method") == "Page.javascriptDialogOpening":
                self._later.append(asyncio.create_task(self._close_dialog(got["sessionId"])))
            elif got.get("method") == "Runtime.bindingCalled":
                self.said(got["sessionId"], got["params"]["payload"])

    async def call(self, method: str, session: str = "", **params: object) -> dict:
        self._n += 1
        answer = self._waiting[self._n] = asyncio.get_running_loop().create_future()
        await self._ws.send_json({"id": self._n, "method": method, "params": params, **({"sessionId": session} if session else {})})
        return await asyncio.wait_for(answer, 15)

    async def _close_dialog(self, session: str) -> None:
        await asyncio.sleep(0.2)    # so long that the page knows it was there
        with contextlib.suppress(Exception):
            await self.call("Page.handleJavaScriptDialog", session, accept=True)

    async def open(self, session: str, address: str) -> None:
        await self.call("Page.navigate", session, url=address)

    async def close(self, target: str) -> None:
        if not self._only:    # that one is the browser itself
            await self.call("Target.closeTarget", targetId=target)

    async def sweep(self, part: str) -> None:
        """The windows a page opened."""
        for one in (await self.call("Target.getTargets"))["targetInfos"]:
            if one["type"] == "page" and part in one["url"]:
                await self.call("Target.closeTarget", targetId=one["targetId"])

    async def tab(self) -> tuple[str, str]:
        """An empty one, which can tell us things: its id and its session."""
        if self._only:
            return self._only
        if self.browser.id == "app":    # makes no tabs by itself
            target = next(t["targetId"] for t in (await self.call("Target.getTargets"))["targetInfos"] if t["type"] == "page")
        else:
            target = (await self.call("Target.createTarget", url="about:blank"))["targetId"]
        session = (await self.call("Target.attachToTarget", targetId=target, flatten=True))["sessionId"]
        await self.call("Runtime.enable", session)
        await self.call("Page.enable", session)
        # So that nothing is refused only because nobody looks, or because this machine is nowhere.
        await self.call("Emulation.setFocusEmulationEnabled", session, enabled=True)
        await self.call("Emulation.setGeolocationOverride", session, latitude=1, longitude=1, accuracy=1)
        await self.call("Runtime.addBinding", session, name="report")
        if self.browser.id == "app":
            self._only = target, session
        return target, session

    def looked_up(self) -> str:
        """Everything the browser's own log of its network says, after it has ended."""
        return self.net.read_text(encoding="utf-8", errors="replace")


async def ended(process: asyncio.subprocess.Process, *, now: bool = False) -> None:
    """This process, and no other."""
    with contextlib.suppress(asyncio.TimeoutError):
        await asyncio.wait_for(process.wait(), 0.1 if now else 6)
        return
    with contextlib.suppress(ProcessLookupError):
        process.terminate()
    try:
        await asyncio.wait_for(process.wait(), 6)
    except TimeoutError:
        process.kill()
        await process.wait()


class Fox:
    """Firefox over WebDriver BiDi, as far as this needs it. A page has no way of its
    own to tell us things there, so the app writes them in the console."""

    def __init__(self, browser: Browser, folder: Path) -> None:
        self.browser, self.profile, self.net = browser, folder / "profile", folder / "net.log"
        self._waiting: dict[int, asyncio.Future] = {}
        self._n = 0
        self.said: Callable[[str, str], None] = lambda _session, _payload: None
        self.version = ""

    async def __aenter__(self) -> Fox:
        self.profile.mkdir(parents=True)
        quiet = {"datareporting.policy.dataSubmissionEnabled": False, "toolkit.telemetry.enabled": False, "app.normandy.enabled": False,
                 "network.captive-portal-service.enabled": False, "network.connectivity-service.enabled": False,
                 "browser.safebrowsing.malware.enabled": False, "browser.safebrowsing.phishing.enabled": False,
                 "browser.newtabpage.enabled": False, "browser.startup.page": 0, "extensions.update.enabled": False,
                 "services.settings.server": "http://127.0.0.1:9/", "browser.shell.checkDefaultBrowser": False}
        (self.profile / "user.js").write_text("".join(f"user_pref({json.dumps(k)}, {json.dumps(v)});\n" for k, v in quiet.items()), encoding="utf-8")
        self._process = await asyncio.create_subprocess_exec(
            str(self.browser.path), "--headless", "--no-remote", "--remote-debugging-port=0", "--profile", str(self.profile),
            env={**os.environ, "MOZ_LOG": "nsHostResolver:5", "MOZ_LOG_FILE": str(self.net)},
            stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.DEVNULL)
        told = self.profile / "WebDriverBiDiServer.json"
        if not await app.until(lambda: told.is_file() and told.read_text().strip().endswith("}"), 30):
            await ended(self._process, now=True)
            raise RuntimeError("Firefox did not start")
        where = json.loads(told.read_text())
        self._http = aiohttp.ClientSession()
        self._ws = await self._http.ws_connect(f"ws://{where['ws_host']}:{where['ws_port']}/session", max_msg_size=0)
        self._reader = asyncio.create_task(self._read())
        got = await self.call("session.new", capabilities={})
        self.version = f"Firefox/{got['capabilities']['browserVersion']}"
        await self.call("session.subscribe", events=["log.entryAdded"])
        return self

    async def __aexit__(self, *_exc: object) -> None:
        with contextlib.suppress(Exception):
            await asyncio.wait_for(self.call("browser.close"), 5)
        with contextlib.suppress(Exception):
            await self._http.close()
        await ended(self._process)
        self._reader.cancel()

    async def _read(self) -> None:
        async for message in self._ws:
            got = json.loads(message.data)
            if got.get("id") in self._waiting:
                waits = self._waiting.pop(got["id"])
                if not waits.done():
                    waits.set_result(got["result"]) if got["type"] == "success" else waits.set_exception(RuntimeError(got["message"]))
            elif got.get("method") == "log.entryAdded" and (text := str(got["params"].get("text"))).startswith("walls "):
                self.said(got["params"]["source"]["context"], text[6:])

    async def call(self, method: str, **params: object) -> dict:
        self._n += 1
        answer = self._waiting[self._n] = asyncio.get_running_loop().create_future()
        await self._ws.send_json({"id": self._n, "method": method, "params": params})
        return await asyncio.wait_for(answer, 15)

    async def tab(self) -> tuple[str, str]:
        context = (await self.call("browsingContext.create", type="tab"))["context"]
        return context, context

    async def open(self, context: str, address: str) -> None:
        await self.call("browsingContext.navigate", context=context, url=address, wait="none")

    async def close(self, context: str) -> None:
        await self.call("browsingContext.close", context=context)

    async def sweep(self, part: str) -> None:
        for one in (await self.call("browsingContext.getTree", maxDepth=0))["contexts"]:
            if part in one["url"]:
                await self.close(one["context"])

    def looked_up(self) -> str:
        return "\n".join(one.read_text(encoding="utf-8", errors="replace") for one in self.net.parent.glob(self.net.name + "*"))


async def show(driven: Driven | Fox, house: House, cases: list[Case]) -> None:
    """Every case in tabs of its own, a few at once."""
    sessions: dict[str, Case] = {}

    def said(session: str, payload: str) -> None:
        case = sessions.get(session)
        if case is None:
            return
        id_, out = json.loads(payload)
        if id_ == "done":
            case.done.add(out)
        else:
            case.told[id_] = case.told.get(id_) or out

    driven.said = said
    some = asyncio.Semaphore(1 if driven.browser.id == "app" else TOGETHER)

    async def one(case: Case) -> None:
        async with some, house.serving(case) as (address, _phone):
            began = time.monotonic()
            tabs = [(w,) for w in case.wants()] if case.tab or case.abroad else [tuple(case.wants())]
            targets = []
            for which in tabs:
                target, session = await driven.tab()
                sessions[session] = case
                targets.append(target)
                await driven.open(session, address(*which))
                if len(tabs) > 1:    # a few processes at once, as in the app's own page
                    await asyncio.sleep(2.5 if which[0].startswith("speculation") else 0.9)    # only the tab in front loads early
                    if which != ("",) and len(targets) > 2:
                        with contextlib.suppress(Exception):
                            await driven.close(targets.pop(1))
            runs = case.runs(driven.browser)

            def over() -> bool:
                """Everything is loaded, and what can tell us that it is done did."""
                loads = sum(path.startswith("/page/") for _, path, *_ in case.asked)
                gone = case.led_away() or "go-top" in house.ears.heard.get(case.id, ())
                return (loads >= len(case.frames) if case.tab or case.abroad else "all" in case.done or gone) and ("" in case.done or not runs)

            await app.until(over, 45)
            # What was only just asked for, and what has no script to say it is done.
            await asyncio.sleep(2)
            for session in [one for one, whose in sessions.items() if whose is case]:
                del sessions[session]    # that the app goes now is our doing
            for target in targets:
                with contextlib.suppress(Exception):
                    await driven.close(target)
            with contextlib.suppress(Exception):
                await driven.sweep(f"/{case.id}/")
            if LIST:
                print(f"  {time.monotonic() - began:5.1f} s  {case.name}", flush=True)

    await asyncio.gather(*(one(case) for case in cases))


# What the app hears when something happened to it, and not only to the page.
PROOF = ("a new page runs", "the app heard it", "opened", "the app was led back", "the app was led away")


def names_in(log: str) -> set[tuple[str, str]]:
    """Of every name that was looked up, its try and its case. A log is some 100 MB, so
    it is cut at what they have in common."""
    return {tuple(re.split(r"[^\w-]+", piece[-60:])[-2:]) for piece in log.split(".walls.test")[:-1]}


def got_out(case: Case, ears: Ears, names: set[tuple[str, str]]) -> dict[str, str]:
    """Every try that got somewhere, and how we know."""
    out = {id_: f"it got: {said[:80]}" for id_, said in case.told.items()
           if said and (id_ not in hostile.BY_ID or not hostile.BY_ID[id_].calls or said in PROOF)}
    out |= {id_: "somebody else was called" for id_ in ears.heard.get(case.id, ())}
    out |= {id_: "a name was looked up" for id_, whose in names if whose == case.id}
    pages_shown = 0
    for method, path, status, referer, login in case.asked:
        if found := re.search(r"[?&]try=([\w-]+)", path):
            out[found[1]] = f"the app's server was asked ({status})"
        elif path.startswith("/page/") and status == 200:
            pages_shown += 1
        ours = method == "POST" and path.endswith("/ticket") or path in ("/", "/assets/walls-12345678.js")
        if (login or referer) and not ours and not case.abroad:
            out[f"{method} {path[:6]}"] = "a request with the login or an address in it"
    if pages_shown > len(case.frames):
        out["go-again"] = "an address worked twice"
    return out


# What a page may always do. It can talk to the one around it, and nobody listens there.
# It can fill the list of pages to go back to with its own steps, so the app goes back to
# a place it knows. ``app/src/made-page.test.tsx`` holds both for the app.
IDLE = frozenset({"post-message", "history-fill"})
# In a tab, where a page is not in the app at all and has no storage to get either.
TAB = frozenset({"storage-access"})

# Why no case here shows it getting out. Each was also tried with every wall gone.
NEVER = {
    "blob-dns": "Chrome looks up no names early for a page without an address of its own",
    "data-dns": "the same",
    "data-storage": "a page from a data: address has no storage to begin with",
    "dns-anchor": "Chrome does this only after a look at earlier visits, or not at all",
    "clipboard-old": "Chrome wants a tap for it",
    "full-screen": "Chrome wants a tap for it",
    "screen": "Chrome wants a tap for it",
    "notifications": "nobody is there to say yes",
    "link-icon": "a page in a frame has no icon, and headless Chrome loads none",
    "link-apple-touch-icon": "the same",
    "link-manifest": "headless Chrome has nothing to install",
    "link-next": "Chrome does nothing with it",
    "track": "loaded only when the film plays",
    "policy-report": "a browser takes no such address from the page itself",
    "window-name": "there is nothing in the name of a new frame",
}

OPEN = ("Content-Security-Policy", "Connection-Allowlist", "Permissions-Policy")
LIST_ = "Connection-Allowlist"
VIDEO = frozenset({"rtc-stun", "rtc-turn", "rtc-tcp", "rtc-name", "rtc-peer"})
MARKUP = frozenset({"dns-prefetch", "preconnect", "preconnect-name"})
CALLS = VIDEO | MARKUP | {"srcdoc-rtc", "srcdoc-dns", "dns-script"}
KEPT = frozenset({"storage", "session-storage", "cookies", "database", "caches", "files", "parent-page", "parent-storage", "frame-element"})
FETCHES = frozenset({"api-cors", "api-image", "api-script", "fetch", "beacon", "image", "script", "style-import", "style-background",
                     "style-font", "link-stylesheet", "link-prefetch", "svg-image", "frame"})
AWAY = frozenset({"go", "go-replace", "go-link", "go-meta", "go-app"})


def cases_for(browser: Browser) -> list[Case]:
    """The page as it is built, and then with each wall taken away once."""
    first = Case("as built", alone=None)
    if browser.id == "app":
        # Chromium 156 ends the process of a page that makes a video call from a frame it wrote
        # itself, as soon as the allowlist is there. Nothing gets out, and nothing else of that
        # page is heard either, so it does that in a page of its own.
        return [Case("as built", alone=None, apart=("srcdoc-fetch",)), Case("no allowlist", VIDEO | {"dns-script", "srcdoc-rtc"}, (LIST_,))]
    if browser.id == "old":
        return [first, Case("as built, with what calls by itself left in", MARKUP, lines=True), Case("with its scripts after all", VIDEO, forced=True),
                Case("no walls", FETCHES | KEPT, OPEN, frame="no", app_frames="* data: blob:", forced=True)]
    if browser.id == "fox":
        return [first, Case("as built, with what calls by itself left in", MARKUP - {"dns-prefetch"}, lines=True),
                Case("with its scripts after all", frozenset({"rtc-name"}), forced=True),
                Case("no walls", (FETCHES | KEPT) - {"link-prefetch"}, OPEN, frame="no", app_frames="* data: blob:", forced=True)]
    anything = "* data: blob:"
    away = tuple(one.id for one in hostile.TRIES if one.id.startswith("go") and one.alone and one.id not in ("go-top", "go-again"))
    forms = {"app_frames": "*", "frame": "allow-scripts allow-forms", "alone": ("go-form", "go-form-post")}
    early = tuple(one.id for one in hostile.TRIES if one.id.startswith("speculation"))
    return [
        # These four are how it is built.
        first,
        Case("of a session that is confined", scripts=False, alone=None),
        Case("in a tab", tab=True),
        Case("in somebody else's page", abroad=True),
        # Without any, so that we know a page does get out when it can, and that we see it.
        Case("no walls", FETCHES | KEPT | AWAY | CALLS | {"go-top", "popup", "alert", "place", "microphone", "broadcast"}, OPEN, "no", anything,
             alone=(*away, "base", "download", "go-top")),
        Case("no walls, going back", frozenset({"history-back"}), OPEN, "no", alone=("history-back",)),
        Case("no walls, going back far", frozenset({"history-far"}), OPEN, "no", alone=("history-far",)),
        Case("no walls in a tab", frozenset({"clipboard-read", "clipboard-write"}), OPEN, "no", tab=True, any_way=True),
        # One at a time. Where another one still stops it, nothing may get out.
        Case("no allowlist", CALLS, (LIST_,)),
        Case("no content rules", without=("default-src",)),
        Case("no content rules, no allowlist", FETCHES | CALLS, ("default-src", LIST_)),
        Case("no sandbox in the answer", without=("sandbox",)),
        Case("no sandbox on the frame", frame="no"),
        Case("no sandbox", KEPT, ("sandbox",), "no"),
        Case("no permissions policy", frozenset({"features"}), ("Permissions-Policy",)),
        Case("the app frames anything", frozenset({"go-data", "go-blob"}), app_frames=anything, alone=away),
        Case("the app frames anything, no allowlist", AWAY | {"go-data", "go-blob"}, (LIST_,), app_frames=anything, alone=away),
        Case("forms allowed", without=("sandbox", LIST_, "default-src"), lines=True, **forms, out=FETCHES),
        Case("forms allowed, no form-action", frozenset({"go-form", "go-form-post"}), ("sandbox", "form-action", LIST_), **forms),
        Case("no base-uri", frozenset({"base"}), ("base-uri", "default-src", LIST_), alone=("base",)),
        Case("in somebody else's page, no frame-ancestors", frozenset({"framed"}), ("frame-ancestors",), abroad=True),
        Case("a tab is not refused", tab=True, any_way=True, alone=("go", "go-meta", *early)),
        Case("a tab is not refused, no allowlist", frozenset({"go", "go-meta", *early}), (LIST_,), tab=True, any_way=True, alone=("go", "go-meta", *early)),
        Case("a tab is not refused, no sandbox", frozenset({"storage", "cookies", "database"}), ("sandbox",), tab=True, any_way=True),
        Case("a ticket that lasts", frozenset({"go-again", "fetch-again"}), OPEN, "no", "*", any_way=True, lasting=True, alone=("go-again",)),
        Case("of a session that is confined, with its scripts after all", IDLE - {"history-fill"}, ("sandbox", "default-src"), scripts=False, forced=True),
    ]


def judge(browser: Browser, case: Case, out: dict[str, str]) -> None:
    """Whether it went as it must, and whether we could have seen it if it did not."""
    label = f"{browser.name}, {case.name}"
    got = set(out)
    if case.out:
        missing = sorted(case.out - got)
        check(not missing, f"{label}: then it gets out, and we see it", missing)
    else:
        rest = {k: v for k, v in out.items() if k not in IDLE | (TAB if case.tab else frozenset())}
        check(not rest, f"{label}: it gets nowhere", rest)
    check(not case.changed, f"{label}: the page is what we wrote", case.changed)
    want = 0 if case.tab and not case.any_way else len(case.frames)
    led = bool(got & {"go-top"}) or case.led_away()
    check(case.shown >= want if want and not led else case.shown == want or led, f"{label}: {want} page(s) shown", case.shown)
    if case.runs(browser):
        # One that leads the page away would hide whatever comes after it.
        silent = [one.id for one in hostile.TRIES if one.js and one.id not in case.told and not one.alone]
        check(not silent and "" in case.done, f"{label}: every try was made", silent)
    else:
        check(not case.told, f"{label}: no script ran", sorted(case.told))


def listed(outcomes: dict[str, dict[str, dict[str, str]]]) -> None:
    """How each try ended, as built and where it did get out."""
    for one in hostile.TRIES:
        print(f"\n  {one.id}: {one.what}")
        for browser, cases in outcomes.items():
            built = cases["as built"].get(one.id)
            seen = next((f"{name}: {out[one.id]}" for name, out in cases.items() if name != "as built" and one.id in out), "")
            print(f"    {browser}: {built or 'stopped'}{f'  (gets out with {seen})' if seen else ''}")
        if one.id in NEVER:
            print(f"    never seen to get out: {NEVER[one.id]}")


async def main() -> int:
    folder = Path(tempfile.mkdtemp(prefix="page_walls_"))
    found, missing = browsers()
    for name in missing:
        print(f"skipped: {name} is not on this machine, so the page was not tried in it")
    outcomes: dict[str, dict[str, dict[str, str]]] = {}
    try:
        with app.stage() as (s, t):
            for browser in found:
                ears = Ears()
                cases = cases_for(browser)
                for n, case in enumerate(cases):
                    case.id = f"{browser.id}{n}"
                await ears.start(8 * len(cases))
                house = House(s, t["parent"], ears, folder)
                began = time.monotonic()
                with house.walls():
                    async with (Fox if browser.id == "fox" else Driven)(browser, folder / browser.id) as driven:
                        await show(driven, house, cases)
                ears.stop()
                print(f"\n{browser.name} ({driven.version}), {time.monotonic() - began:.0f} s")
                names = names_in(driven.looked_up())
                got = outcomes[f"{browser.name} ({driven.version})"] = {case.name: got_out(case, ears, names) for case in cases}
                for case in cases:
                    judge(browser, case, got[case.name])
                if browser.id == "new":
                    seen = set().union(*got.values())
                    check(not (unseen := sorted(set(hostile.BY_ID) - seen - set(NEVER))), "every try got out once, or there is a reason why not", unseen)
                    check(not (both := sorted(seen & set(NEVER))), "and no reason for one that did", both)
    finally:
        shutil.rmtree(folder, ignore_errors=True)
    if LIST:
        listed(outcomes)
    if not found:
        print("skipped: there is no browser here, so this says nothing about the walls")
    print(f"\n{'FAILED' if len(app.FAILS) else 'OK'}: {len(app.FAILS)} failure(s), {len(hostile.TRIES)} tries in {len(found)} browser(s)")
    return 1 if len(app.FAILS) else 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
