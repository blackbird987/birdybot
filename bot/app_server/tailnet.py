"""This machine's own Tailscale addresses and names, and who may talk to them.

The addresses come from the ``tailscale`` command and are checked against
Tailscale's own ranges before anything binds to them: a wrong answer must never
open the app on another network. Reading is all this does. It never changes
what ``tailscale serve`` has set up.
"""

from __future__ import annotations

import ipaddress
import json
import shutil
from dataclasses import dataclass

from bot.procutil import run_capture

RANGES = (ipaddress.ip_network("100.64.0.0/10"), ipaddress.ip_network("fd7a:115c:a1e0::/48"))
READ_TIMEOUT_SECS = 5.0


class TailnetDown(Exception):
    """No address to listen on. The message is for the owner."""


@dataclass(frozen=True)
class Tailnet:
    addresses: tuple[str, ...]
    # The full name first, then the short one. Empty when MagicDNS is off.
    names: tuple[str, ...] = ()

    @property
    def link_host(self) -> str:
        """What goes in a link: the full name, else an address."""
        host = self.names[0] if self.names else self.addresses[0]
        return f"[{host}]" if ":" in host else host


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


def read() -> Tailnet:
    """Runs ``tailscale``: call it off the loop. Raises ``TailnetDown``."""
    addresses = tuple(a for a in _run("ip").split() if in_tailnet(a))
    if not addresses:
        raise TailnetDown("Tailscale has no address on this machine right now.")
    names: list[str] = []
    try:
        status = json.loads(_run("status", "--json", "--peers=false"))
        if status.get("BackendState") != "Running":
            raise TailnetDown("Tailscale is not connected on this machine.")
        full = str((status.get("Self") or {}).get("DNSName") or "").rstrip(".").lower()
        # The name is in there with MagicDNS off too, and then nothing finds it.
        if full and (status.get("CurrentTailnet") or {}).get("MagicDNSEnabled", True):
            names = [full, full.split(".", 1)[0]]
    except (ValueError, AttributeError):
        pass  # the address alone will do
    return Tailnet(addresses, tuple(names))
