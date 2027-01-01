"""Does the real app stay in charge with a page of a session open? By hand.

The app as it is built, on an own server with invented sessions, in every browser
that is here. It opens a page with a real tap, closes it in each way there is, and
looks where the app ends and where its next Back leads: also for a page that fills
the history and one that never stops. Then pictures of the three examples, at the
size of a phone and of a computer, with and without scripts.

    python scripts/app_build.py --out /tmp/an-app
    python scripts/page_open_check.py --app-dir /tmp/an-app [--only=new] [--shots DIR [--looks]]

Not in the suite: it needs a build of the app. The rules are held there by
``app/src/made-page.test.tsx``, and the walls by ``test_page_walls.py``, whose
browsers these are. Each has one tab at a time. Nothing in it is real.
"""

from __future__ import annotations

import _bootstrap  # noqa: F401

import argparse
import asyncio
import base64
import contextlib
import json
import sys
import tempfile
import time
from dataclasses import replace
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parent
sys.path[:0] = [str(SCRIPTS.parent), str(SCRIPTS)]

import test_app_server as app  # noqa: E402
import test_page_walls as walls  # noqa: E402
from _app_world import MIN, Postbox, with_pages  # noqa: E402

check = app.check
LOOKS = "--looks" in sys.argv
PHONE, DESK = (360, 780), (1280, 860)

WORDS = "<!doctype html><meta name=viewport content='width=device-width'><style>body{{font:16px sans-serif;background:#111;color:#eee}}a{{display:block;height:400px;color:#fff}}</style><p>{}</p>"
FILL = "for (let n = 0; n < {n}; n++) setTimeout(() => {{ location.hash = 'p' + n }}, n * 12);"
TROUBLE = {
    "quiet": WORDS.format("Nothing happens here."),
    "fills": WORDS.format("It adds ten.") + f"<script>{FILL.format(n=10)}</script>",
    "fills-all": WORDS.format("It adds seventy, and a browser keeps fifty.") + f"<script>{FILL.format(n=70)}</script>",
    "goes": WORDS.format("It adds ten, and goes back and forth.")
    + f"<script>{FILL.format(n=10)} setTimeout(() => {{ setInterval(() => {{ try {{ history.go(-3) }} catch {{}} try {{ history.back() }} catch {{}} }}, 150) }}, 300)</script>",
    "links": WORDS.format("Links.") + "".join(f"<a href='#l{n}' id=l{n}>Link {n}</a>" for n in range(6)),
    "never-stops": WORDS.format("It never stops.") + "<script>setTimeout(() => { while (true); }, 400)</script>",
    "never-starts": WORDS.format("It never gets there.") + "<script>while (true);</script><p>Never",
}


class Seat:
    """One tab, and the hands and eyes of somebody in front of it."""

    def __init__(self, browser: walls.Driven | walls.Fox, target: str, session: str) -> None:
        self.browser, self.target, self.session = browser, target, session
        self.fox = isinstance(browser, walls.Fox)

    async def ask(self, js: str, secs: float = 12):
        """What the app's own page says. Waits for it, so it also tells whether that is stuck."""
        whole = f"(async () => JSON.stringify(await (async () => {{ {js} }})() ?? null))()"
        if self.fox:
            got = await asyncio.wait_for(self.browser.call(
                "script.evaluate", expression=whole, target={"context": self.session}, awaitPromise=True), secs)
            if got["type"] != "success":
                raise RuntimeError(str(got["exceptionDetails"]["text"]))
            return json.loads(got["result"]["value"])
        got = await asyncio.wait_for(self.browser.call(
            "Runtime.evaluate", self.session, expression=whole, awaitPromise=True, returnByValue=True), secs)
        if "exceptionDetails" in got:
            raise RuntimeError(json.dumps(got["exceptionDetails"])[:300])
        return json.loads(got["result"]["value"])

    async def size(self, width: int, height: int) -> None:
        if self.fox:
            await self.browser.call("browsingContext.setViewport", context=self.session, viewport={"width": width, "height": height})
            return
        small = width < 600
        # Not with a scale of its own: a frame in a process of its own does not hear of that, and is drawn at half the size.
        await self.browser.call("Emulation.setDeviceMetricsOverride", self.session, width=width, height=height, deviceScaleFactor=0, mobile=small)
        await self.browser.call("Emulation.setTouchEmulationEnabled", self.session, enabled=small)

    async def tap(self, x: float, y: float) -> None:
        if self.fox:
            await self.browser.call("input.performActions", context=self.session, actions=[{
                "type": "pointer", "id": "hand", "actions": [
                    {"type": "pointerMove", "x": round(x), "y": round(y)}, {"type": "pointerDown", "button": 0}, {"type": "pointerUp", "button": 0}]}])
            return
        for kind in ("mousePressed", "mouseReleased"):
            await self.browser.call("Input.dispatchMouseEvent", self.session, type=kind, x=x, y=y, button="left", clickCount=1)

    async def tap_on(self, js: str) -> None:
        """In the middle of an element, which ``js`` finds."""
        at = await self.ask(f"const e = {js}; if (!e) return null; e.scrollIntoView({{block: 'center'}}); "
                            "await new Promise(f => setTimeout(f, 400)); const b = e.getBoundingClientRect(); return [b.x + b.width / 2, b.y + b.height / 2]")
        assert at, f"nothing there: {js}"
        await self.tap(*at)

    async def press(self, key: str, code: int, bidi: str) -> None:
        if self.fox:
            await self.browser.call("input.performActions", context=self.session, actions=[{
                "type": "key", "id": "keys", "actions": [{"type": "keyDown", "value": bidi}, {"type": "keyUp", "value": bidi}]}])
            return
        for kind in ("rawKeyDown", "keyUp"):
            await self.browser.call("Input.dispatchKeyEvent", self.session, type=kind, key=key, code=key, windowsVirtualKeyCode=code)

    async def until(self, js: str, secs: float = 8) -> bool:
        end = time.monotonic() + secs
        while time.monotonic() < end:
            with contextlib.suppress(RuntimeError):
                if await self.ask(f"return !!({js})"):
                    return True
            await asyncio.sleep(0.1)
        return False

    async def shot(self, to: Path) -> None:
        got = (await self.browser.call("browsingContext.captureScreenshot", context=self.session) if self.fox
               else await self.browser.call("Page.captureScreenshot", self.session, format="png"))
        to.write_bytes(base64.b64decode(got["data"]))


DIALOG = "document.querySelector('dialog.viewer[open]')"
FRAME = f"{DIALOG}?.querySelector('iframe')"
CARD = "[...document.querySelectorAll('article button[aria-haspopup=dialog]')].filter(e => e.innerText.includes('Open the page')).at(-1)"
CLOSE = f"{DIALOG}?.querySelector('button[aria-label=Close]')"
LOADED = f"{FRAME} && !{DIALOG}.querySelector('[role=status] svg.lucide-loader-circle')"
WHERE = "return {hash: location.hash, state: history.state, open: !!document.querySelector('dialog[open]'), frames: document.querySelectorAll('iframe').length, entries: history.length}"


async def enter(seat: Seat, server, token: str, tid: str) -> None:
    """At the home page first, and from there to the session, as somebody would."""
    own = f"http://{app.HOST}:{server._port}/"
    await seat.browser.open(seat.session, own)
    await seat.until(f"location.href.startsWith('{own}') && document.querySelector('h1, h2')", 15)
    await seat.ask(f"localStorage.setItem('own-app:device', {json.dumps(token)}); setTimeout(() => location.replace('/?new'), 50)")
    await asyncio.sleep(0.3)
    assert await seat.until("document.querySelector('h1, h2') && !document.body.innerText.includes('Loading')", 15), "the app did not start"
    await seat.ask(f"location.hash = '#/thread/{tid}'")
    assert await seat.until(CARD, 15), "no card"
    await asyncio.sleep(0.5)


async def opened(seat: Seat, *, loads: bool = True) -> bool:
    await seat.tap_on(CARD)
    return await seat.until(LOADED if loads else FRAME)


async def after(seat: Seat, what: str, tid: str) -> None:
    """Closed, at the same session, and the next Back is the home page."""
    await asyncio.sleep(0.8)
    now = await seat.ask(WHERE)
    fine = now["hash"] == f"#/thread/{tid}" and not now["open"] and not now["frames"] and not (now["state"] or {}).get("step")
    check(fine, f"{what}: the app is at the same session, with nothing open {'' if fine else now}")
    # The app's own Back, which knows what to do when it has nothing before this.
    if await seat.ask("return innerWidth < 1024"):
        await seat.tap_on("document.querySelector('header a[aria-label=Back]')")
    else:    # a computer has the list next to it, and only the browser's Back
        await seat.ask("history.back()")
    home = await seat.until("location.hash === '#/' || location.hash === ''", 4)
    check(home, f"{what}: and its next Back is the home page {'' if home else await seat.ask(WHERE)}")


async def try_closing(seat: Seat, server, token: str, t: dict[str, str]) -> None:
    moves = seat.browser.browser.moves

    async def close_button() -> None:
        await seat.tap_on(CLOSE)

    async def back() -> None:
        await seat.ask("history.back()")

    async def escape() -> None:
        await seat.ask(f"{CLOSE}.focus()")
        await seat.press("Escape", 27, "\ue00c")

    ways = {"Close": close_button, "Back": back, "Escape": escape}
    for page in ("quiet", "links", *(("fills", "fills-all", "goes") if moves else ())):
        for way, close in ways.items():
            what = f"{page}, {way}"
            await enter(seat, server, token, t[page])
            check(await opened(seat), f"{what}: it opens")
            before = (await seat.ask(WHERE))["entries"]
            if page == "links":
                box = await seat.ask(f"const b = {FRAME}.getBoundingClientRect(); return [b.x + b.width / 2, b.y + b.height / 2]")
                for _ in range(3):
                    await seat.tap(*box)
                    await asyncio.sleep(0.3)
            await asyncio.sleep(2.2 if page in ("fills-all", "goes") else 1)
            still = await seat.ask(WHERE)
            print(f"        {before} entries when it opened, {still['entries']} after a while", flush=True)
            if way == "Back":
                # Some go to what the page wrote first. Every one of them counts for the owner.
                n = 0
                while (await seat.ask(WHERE))["open"] and n < 80:
                    await close()
                    await asyncio.sleep(0.25)
                    n += 1
                left = (await seat.ask(WHERE))["open"]
                print(f"  MEASURED  {what}: {'still there' if left else 'gone'} after {n} times Back", flush=True)
                if left:    # the app's own steps fell off the end, so there is nothing to go back to
                    await close_button()
            else:
                await close()
            await after(seat, what, t[page])
    # Twice in a row without leaving.
    await enter(seat, server, token, t["quiet"])
    for _ in range(3):
        check(await opened(seat), "again: it opens")
        await close_button()
        check(await seat.until(f"!{DIALOG}", 3), "again: and it closes")
        await asyncio.sleep(0.4)
    await after(seat, "three times after each other", t["quiet"])
    # A new start at this place has no page open.
    await enter(seat, server, token, t["quiet"])
    await opened(seat)
    await seat.ask("setTimeout(() => location.reload(), 50)")
    await asyncio.sleep(1)
    check(await seat.until(CARD, 15), "after a reload the session is there")
    now = await seat.ask(WHERE)
    check(not now["open"] and not now["frames"], "and the page is not")
    await after(seat, "after a reload", t["quiet"])


async def try_stuck(seat: Seat, server, token: str, t: dict[str, str], label: str) -> bool:
    """A page that never stops: does the app still answer, and how soon? False leaves the tab unusable."""
    for page in ("never-stops", "never-starts"):
        await enter(seat, server, token, t[page])
        await opened(seat, loads=page == "never-stops")
        await asyncio.sleep(1.5)
        began = time.monotonic()
        try:
            await seat.ask(WHERE, 5)
        except TimeoutError:
            print(f"  MEASURED  {label}, {page}: the app does not answer either", flush=True)
            return False
        answers = time.monotonic() - began
        await seat.tap_on(CLOSE)
        began = time.monotonic()
        closes = await seat.until(f"!{DIALOG}", 8)
        print(f"  MEASURED  {label}, {page}: the app answers in {answers * 1000:.0f} ms and closes in {(time.monotonic() - began) * 1000:.0f} ms", flush=True)
        check(closes, f"{label}, {page}: Close takes it away")
        await after(seat, f"{label}, {page}", t[page])
    return True


async def look(seat: Seat, server, token: str, t: dict[str, str], shots: Path) -> None:
    for key in ("page_designs", "page_chart", "page_report"):
        for size, (width, height) in (("phone", PHONE), ("desk", DESK)):
            await seat.size(width, height)
            await enter(seat, server, token, t[key])
            await asyncio.sleep(0.6)
            await seat.shot(shots / f"{seat.browser.browser.id}-{key[5:]}-{size}-card.png")
            check(await opened(seat), f"{key[5:]}, {size}: it opens")
            await asyncio.sleep(1)
            await seat.shot(shots / f"{seat.browser.browser.id}-{key[5:]}-{size}.png")
            if key == "page_chart" and seat.browser.browser.moves:    # a bar says its number, and only a picture can tell
                x, y = await seat.ask(f"const b = {FRAME}.getBoundingClientRect(); return [b.x + 155, b.y + 250]")
                await seat.tap(x, y)
                await asyncio.sleep(0.5)
                await seat.shot(shots / f"{seat.browser.browser.id}-chart-{size}-tapped.png")
            got = await seat.ask(f"""const d = {DIALOG}, f = d.querySelector('iframe').getBoundingClientRect(), b = [...d.querySelectorAll('button')].map(e => [e.innerText || e.ariaLabel, e.getBoundingClientRect()]);
                return {{frame: [f.x, f.y, f.width, f.height].map(Math.round), wide: d.scrollWidth - d.clientWidth,
                        buttons: b.map(([name, r]) => [name, Math.round(r.top), Math.round(r.bottom), Math.round(r.height)]), tall: innerHeight}}""")
            over = [name for name, top, bottom, _ in got["buttons"] if top < got["frame"][1] + got["frame"][3] and bottom > got["frame"][1]]
            small = [name for name, _, _, h in got["buttons"] if h < 44]
            out = [name for name, _, bottom, _ in got["buttons"] if bottom > got["tall"]]
            check(not over and not small and not out and got["wide"] <= 0,
                  f"{key[5:]}, {size}: nothing over the page, every button 44 px and on the screen {(over, small, out, got['wide']) if over or small or out or got['wide'] > 0 else ''}")
            print(f"        the page has {got['frame'][2]} x {got['frame'][3]} of {width} x {height}", flush=True)


async def one(browser: walls.Browser, built: Path, folder: Path, shots: Path | None, *, loose: bool = False) -> None:
    label = browser.name + (", every site in one process" if loose else "")
    with app.stage(now=time.time()) as (s, t):
        real = s.look
        s.look = lambda: replace(real(), now=time.time())
        with_pages(s, t)
        for name, html in TROUBLE.items():
            tid = t[name] = s.thread("signal-box", f"The page that {name}", 20 * MIN, turn=5 * MIN, human=9 * MIN)
            s.say(tid, "inbound", "Show me.", 9 * MIN, actor="owner", source="user_message", message_id=s.id_at(9 * MIN))
            s.a_page(tid, f"{name}.html", html, 5 * MIN + 5, title=f"A page that {name}")
            s.say(tid, "result", "Here it is.", 5 * MIN, message_id=s.id_at(5 * MIN), status="completed", origin="direct", shape="inline", meta={})
        async with app.serving(s, app_dir=built, inbox=Postbox(s)) as server:
            token = (await app.paired(server)).token
            drive = walls.Fox if browser.id == "fox" else walls.Driven
            async with drive(browser, folder) as driven:
                print(f"\n{label}, {driven.version}", flush=True)
                seat = Seat(driven, *await driven.tab())
                await seat.size(*PHONE)
                if not loose and not LOOKS:
                    await try_closing(seat, server, token, t)
                if browser.moves and not LOOKS:
                    for size in (PHONE, DESK):
                        await seat.size(*size)
                        if not await try_stuck(seat, server, token, t, f"{label}, {size[0]} px"):
                            check(loose, f"{label}: only with every site in one process may a page hold up the app")
                            break
                if shots and not loose and browser.id != "app":    # that one's window is never drawn
                    await look(seat, server, token, t, shots)


async def main(built: Path, shots: Path | None) -> None:
    found, missing = walls.browsers()
    for name in missing:
        print(f"skipped: {name} is not here")
    found = [b if b.id == "fox" else replace(b, flags=(*b.flags, "--force-device-scale-factor=2")) for b in found]
    with tempfile.TemporaryDirectory(prefix="page_walls_", ignore_cleanup_errors=True) as tmp:
        for browser in found:
            await one(browser, built, Path(tmp) / browser.id, shots)
            if browser.id == "new" and not LOOKS:
                # As near as this machine gets to a phone that has no memory to keep them apart.
                together = replace(browser, flags=(*browser.flags, "--disable-site-isolation-trials", "--disable-features=IsolateSandboxedIframes,IsolateOrigins,site-per-process"))
                await one(together, built, Path(tmp) / "loose", None, loose=True)


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--app-dir", type=Path, required=True, help="a build, from scripts/app_build.py --out")
    ap.add_argument("--shots", type=Path, help="where the pictures go")
    ap.add_argument("--looks", action="store_true", help="only the pictures, not the closing")
    ap.add_argument("--only", help="one browser: new, app, old, fox")
    args = ap.parse_args()
    if args.shots:
        args.shots.mkdir(parents=True, exist_ok=True)
    asyncio.run(main(args.app_dir.resolve(), args.shots))
    print("\n" + (f"FAILED: {len(app.FAILS)}\n  " + "\n  ".join(app.FAILS) if app.FAILS else "All good."))
    sys.exit(1 if app.FAILS else 0)
