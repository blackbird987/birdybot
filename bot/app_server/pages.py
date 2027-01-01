"""A page a session made, on its way to the app: the walls around it.

The one place where this server answers with HTML that somebody else wrote. What a
session puts in it is a stranger's: it may come from a web page the session read. So
it is shown in a frame without an origin of its own, and its own answer says again
what the frame says, for a browser that gets there another way.

Rules that must hold (``docs/design/app-server.md``, "A page a session made"):

- **No address of a page lasts.** The app asks for a ticket with its login, and the
  ticket is good for one load, by that device, within ``TICKET_SECS``. It is in memory
  only and in no log. The page can read its own address, and by then it is used up.
- **Only ``PageAnswer`` has the loose policy**, and only the handler of ``/page/`` makes
  one. Nothing looks at the path of a request to find out which policy it gets.
- **Scripts run only where the browser keeps them inside.** A content policy stops
  neither WebRTC nor the name of a host from being looked up. ``Connection-Allowlist``
  does, and only Chromium has it, from ``WALLED_FROM`` on. Everywhere else, and for a
  session that is confined, a page is shown without its scripts. Everywhere else it is
  also shown without the two kinds of element that call somebody by themselves.
"""

from __future__ import annotations

import asyncio
import re
import secrets
import time
from collections.abc import Callable
from dataclasses import dataclass, field

from aiohttp import web

from bot.app_server.tailnet import parse_address

TICKET_SECS = 60.0
# Each holds its page, 5 MB at most, until it is used or too old.
OPEN_EACH = 2
OPEN_TOGETHER = 8
WALLED_FROM = 152

_CHROMIUM = re.compile(r"(?:Chrome|Chromium)/(\d{1,6})", re.ASCII)
_NAME = re.compile(r"[a-z0-9]([a-z0-9.-]*[a-z0-9])?", re.ASCII)

# What a browser would otherwise let a page ask for. Most of it a frame without an
# origin does not get anyway. An unknown name is only a line in the browser's console.
_NOTHING = (
    "accelerometer", "ambient-light-sensor", "aria-notify", "attribution-reporting", "autoplay", "bluetooth",
    "browsing-topics", "camera", "captured-surface-control", "clipboard-read", "clipboard-write", "compute-pressure",
    "cross-origin-isolated", "deferred-fetch", "deferred-fetch-minimal", "digital-credentials-create",
    "digital-credentials-get", "display-capture", "encrypted-media", "focus-without-user-activation", "fullscreen",
    "gamepad", "geolocation", "gyroscope", "hid", "identity-credentials-get", "idle-detection", "interest-cohort",
    "join-ad-interest-group", "keyboard-map", "language-detector", "language-model", "local-fonts", "local-network",
    "local-network-access", "loopback-network", "magnetometer", "media-playback-while-not-visible", "microphone",
    "midi", "on-device-speech-recognition", "otp-credentials", "payment", "picture-in-picture", "private-aggregation",
    "private-state-token-issuance", "private-state-token-redemption", "proofreader", "publickey-credentials-create",
    "publickey-credentials-get", "record-ad-auction-events", "rewriter", "run-ad-auction", "screen-wake-lock",
    "serial", "shared-storage", "shared-storage-select-url", "speaker-selection", "storage-access", "summarizer",
    "sync-xhr", "translator", "unload", "usb", "web-app-installation", "web-share", "window-management", "writer",
    "xr-spatial-tracking",
)


# A ``<link>`` has a name looked up or a line opened, and no content policy stops that. A
# frame written in the page can have one in its ``srcdoc``. Without scripts these are
# all there is, and neither shows anything here. ``<meta>`` because that is never closed
# either. The bytes are UTF-8, by the header, so this is how a browser reads them too.
_LINES = re.compile(rb"<(?:link|iframe)(?=[\s/>])", re.IGNORECASE)


def headers(scripts: bool) -> dict[str, str]:
    """Of the answer with a page in it, and of no other."""
    sandbox, inline = ("sandbox allow-scripts", "'unsafe-inline'") if scripts else ("sandbox", "'none'")
    return {
        "Content-Security-Policy": (
            f"{sandbox}; default-src 'none'; script-src {inline}; style-src 'unsafe-inline'; "
            "img-src data:; font-src data:; base-uri 'none'; form-action 'none'; frame-ancestors 'self'"),
        # Nothing at all, so not even this server. https://w3c.github.io/connection-allowlists/
        "Connection-Allowlist": "()",
        "Permissions-Policy": ", ".join(f"{name}=()" for name in _NOTHING),
        "Cross-Origin-Resource-Policy": "same-origin",
        "Cache-Control": "no-store",
        "X-Content-Type-Options": "nosniff",
        "Referrer-Policy": "no-referrer",
        "X-DNS-Prefetch-Control": "off",
        "Content-Type": "text/html; charset=utf-8",
    }


# In the frame, in the place of the page: the app can't see what became of a frame.
TOO_LATE = (
    b'<!doctype html><html lang="en"><meta name="viewport" content="width=device-width"><title>Not loaded</title>'
    b'<body style="margin:0;padding:25vh 1.5rem;background:#050506;color:#d8d8dc;font:1rem/1.5 system-ui,sans-serif;text-align:center">'
    b"<p>This took too long, so the page was not loaded.<p>Close this and open the page again.")


class PageAnswer(web.Response):
    """The one answer that does not get the app's own policy. ``scripts``: this page may
    have them. ``inside``: this browser keeps a page off the network."""

    def __init__(self, html: bytes, *, scripts: bool, inside: bool, status: int = 200) -> None:
        super().__init__(body=html if inside else _LINES.sub(b"<meta", html), status=status)
        self.policy = headers(scripts and inside)


def keeps_in(user_agent: str) -> bool:
    """Whether this browser keeps the scripts of a page off the network."""
    found = [int(number) for number in _CHROMIUM.findall(user_agent)]
    return bool(found) and min(found) >= WALLED_FROM


def frame_source(name: str, port: int | None) -> str:
    """What the app may show in a frame: the pages of this server and nothing else of
    it. The scheme is not known here, because the one in front does the https."""
    if not _NAME.fullmatch(name) or ".." in name:
        return "'none'"    # also an IPv6 address: a policy can't name one
    at = name if port is None else f"{name}:{int(port)}"
    return f"http://{at}/page/ https://{at}/page/"


@dataclass(frozen=True)
class Ticket:
    html: bytes = field(repr=False)
    scripts: bool
    device: str = field(repr=False)
    who: str
    until: float


class TooManyOpen(Exception):
    """Others are opening theirs right now."""


class Tickets:
    """Used on the event loop only. Gone with the process."""

    def __init__(self, still_paired: Callable[[str], bool], clock: Callable[[], float] = time.monotonic) -> None:
        self._still_paired = still_paired
        self._clock = clock
        self._open: dict[str, Ticket] = {}

    def give(self, html: bytes, *, scripts: bool, device: str, who: str) -> str:
        """The ticket for one load of this page. A device that asks for more has
        left the first ones behind."""
        self._tidy()
        own = [key for key, one in self._open.items() if one.device == device]
        for key in own[:max(0, len(own) - OPEN_EACH + 1)]:
            del self._open[key]
        if len(self._open) >= OPEN_TOGETHER:
            raise TooManyOpen
        key = secrets.token_urlsafe(32)
        self._open[key] = Ticket(html, scripts, device, who, self._clock() + TICKET_SECS)
        # So that a page nobody came for does not stay in memory.
        asyncio.get_running_loop().call_later(TICKET_SECS + 1, self._tidy)
        return key

    def take(self, key: str, who: str) -> Ticket | None:
        """Whoever shows a ticket uses it up, also when it was not for them."""
        one = self._open.pop(key, None)
        if one is None or self._clock() >= one.until or not _may_be(one.who, who) or not self._still_paired(one.device):
            return None
        return one

    def drop(self) -> None:
        self._open.clear()

    def _tidy(self) -> None:
        now = self._clock()
        self._open = {key: one for key, one in self._open.items() if now < one.until}


def _may_be(one: str, other: str) -> bool:
    """Whether these can be one device. It has an IPv4 and an IPv6 address on the
    tailnet, and the browser may take the other one for the frame: that says nothing."""
    first, second = parse_address(one), parse_address(other)
    return one == other or (first is not None and second is not None and first.version != second.version)
