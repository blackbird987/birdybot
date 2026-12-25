"""This machine's own Tailscale addresses and names, and who may talk to them.

The addresses come from the ``tailscale`` command and are checked against
Tailscale's own ranges before anything binds to them: a wrong answer must never
open the app on another network. Reading is all this does. It never changes
what ``tailscale serve`` has set up: ``scripts/app_https.py`` does that, by hand.
"""

from __future__ import annotations

import ipaddress
import json
import shutil
from dataclasses import dataclass
from urllib.parse import urlsplit

from bot.procutil import run_capture

RANGES = (ipaddress.ip_network("100.64.0.0/10"), ipaddress.ip_network("fd7a:115c:a1e0::/48"))
READ_TIMEOUT_SECS = 5.0
# Where the https proxy of ``tailscale serve`` finds the app.
LOOPBACK = "127.0.0.1"
# Tailscale sets it, and takes it off when a client sends it, on everything that
# comes in from the public internet (ipn/ipnlocal/serve.go).
FUNNEL_HEADER = "Tailscale-Funnel-Request"


class TailnetDown(Exception):
    """No address to listen on. The message is for the owner."""


@dataclass(frozen=True)
class Tailnet:
    addresses: tuple[str, ...]
    # The full name first, then the short one. Empty when MagicDNS is off.
    names: tuple[str, ...] = ()
    # Where ``tailscale serve`` has the app behind https, or None.
    https_port: int | None = None
    # Whether Tailscale can get a certificate for this machine at all.
    has_certs: bool = False

    @property
    def link_host(self) -> str:
        """What goes in a link: the full name, else an address."""
        host = self.names[0] if self.names else self.addresses[0]
        return f"[{host}]" if ":" in host else host

    @property
    def https_link(self) -> str | None:
        """The app's address for a browser that wants a secure page."""
        if self.https_port is None or not self.names:
            return None
        return f"https://{self.names[0]}" + ("" if self.https_port == 443 else f":{self.https_port}")


@dataclass(frozen=True)
class Serve:
    """What ``tailscale serve`` has set up on this machine, for whatever project."""
    taken: frozenset[int] = frozenset()     # every port that something has
    app: tuple[int, ...] = ()               # the https ports that lead to the app
    public: frozenset[int] = frozenset()    # open to the whole internet (Funnel)


def parse_address(text: str) -> ipaddress.IPv4Address | ipaddress.IPv6Address | None:
    try:
        address = ipaddress.ip_address(text.split("%", 1)[0])
    except ValueError:
        return None
    return getattr(address, "ipv4_mapped", None) or address


def in_tailnet(text: str) -> bool:
    address = parse_address(text)
    return address is not None and any(address in net for net in RANGES if net.version == address.version)


def may_connect(peer: str) -> bool:
    """A tailnet peer, or this machine itself."""
    address = parse_address(peer)
    return address is not None and (address.is_loopback or in_tailnet(peer))


def _run(*args: str) -> str:
    exe = shutil.which("tailscale")
    if exe is None:
        raise TailnetDown("Tailscale is not installed on this machine.")
    try:
        done = run_capture([exe, *args], timeout=READ_TIMEOUT_SECS)
    except Exception:
        raise TailnetDown("Tailscale did not answer on this machine.") from None
    if done.returncode != 0:
        raise TailnetDown("Tailscale is not running on this machine, or is signed out.")
    return done.stdout or ""


def _port_of(place: str) -> int:
    return int(place.rpartition(":")[2])


def _leads_to(handler: dict, app_port: int) -> bool:
    try:
        to = urlsplit(str(handler.get("Proxy") or ""))
        return (to.scheme, to.port, to.path.strip("/")) == ("http", app_port, "") and to.hostname in (LOOPBACK, "localhost")
    except ValueError:
        return False


def read_serve(name: str, app_port: int) -> Serve:
    """Runs ``tailscale``: call it off the loop. ``name`` is this machine's full
    name. Raises ``TailnetDown``, also for an answer that makes no sense."""
    try:
        config = json.loads(_run("serve", "status", "--json") or "{}") or {}
        # One that somebody started in a terminal has its settings of its own.
        parts = [config, *(config.get("Foreground") or {}).values()]
        taken: set[int] = set()
        app: set[int] = set()
        public: set[int] = set()
        for part in parts:
            tcp, sites = part.get("TCP") or {}, part.get("Web") or {}
            taken |= {int(port) for port in tcp} | {_port_of(place) for place in sites}
            public |= {_port_of(place) for place, on in (part.get("AllowFunnel") or {}).items() if on}
            for place, site in sites.items():
                host, _, port = place.rpartition(":")
                whole = (site.get("Handlers") or {}).get("/") or {}
                if host.lower() == name and (tcp.get(port) or {}).get("HTTPS") and _leads_to(whole, app_port):
                    app.add(int(port))
    except (ValueError, AttributeError, TypeError):
        raise TailnetDown("Tailscale gave an answer about `tailscale serve` that I can't read.") from None
    return Serve(frozenset(taken), tuple(sorted(app)), frozenset(public))


def read(app_port: int = 0) -> Tailnet:
    """Runs ``tailscale``: call it off the loop. Raises ``TailnetDown``."""
    addresses = tuple(a for a in _run("ip").split() if in_tailnet(a))
    if not addresses:
        raise TailnetDown("Tailscale has no address on this machine right now.")
    names: list[str] = []
    has_certs, https = False, None
    try:
        status = json.loads(_run("status", "--json", "--peers=false"))
        if status.get("BackendState") != "Running":
            raise TailnetDown("Tailscale is not connected on this machine.")
        full = str((status.get("Self") or {}).get("DNSName") or "").rstrip(".").lower()
        # The name is in there with MagicDNS off too, and then nothing finds it.
        if full and (status.get("CurrentTailnet") or {}).get("MagicDNSEnabled", True):
            names = [full, full.split(".", 1)[0]]
            has_certs = full in {str(domain).lower() for domain in status.get("CertDomains") or ()}
    except (ValueError, AttributeError):
        pass  # the address alone will do
    if names and app_port:
        try:
            serve = read_serve(names[0], app_port)
            https = next((port for port in serve.app if port not in serve.public), None)
        except TailnetDown:
            pass  # plain http will do
    return Tailnet(addresses, tuple(names), https, has_certs)
