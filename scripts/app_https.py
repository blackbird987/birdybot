#!/usr/bin/env python3
"""Put https in front of the own app, with ``tailscale serve``.

Usage::

    python scripts/app_https.py status     # what there is now, changes nothing
    python scripts/app_https.py on         # an https address, only on the tailnet
    python scripts/app_https.py off        # takes that address away again

A browser gives a page the microphone only over https. Tailscale has the
certificate, renews it, and passes everything on to the bot on this machine
(127.0.0.1). The plain http address keeps working next to it.

``on`` needs three things: HTTPS switched on for the tailnet (Tailscale admin
console, DNS page), a bot that listens (a paired device or an open pairing
code), and ``sudo`` without a password for ``tailscale``. It is safe to run
twice. Other projects have ports in ``tailscale serve`` too, so this only ever
touches the app's own, and it never opens anything to the public internet.

The new address counts as a new place for the browser, so every device pairs once
more: with ``/app pair`` in Discord, or with a code from a device that is in already
(Devices and apps).

Harness: ``python scripts/test_app_https.py``. ``docs/design/app-server.md``.
"""

from __future__ import annotations

import _bootstrap  # noqa: F401  -- relaunches under .venv if deps are missing

import argparse
import json
import os
import socket
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from bot import config  # noqa: E402
from bot.app_server import tailnet  # noqa: E402
from bot.app_server.tailnet import LOOPBACK, Serve, Tailnet, TailnetDown  # noqa: E402
from bot.procutil import run_capture  # noqa: E402

FIRST_PORT = 8443
PORTS = range(FIRST_PORT, FIRST_PORT + 10)
CHANGE_SECS = 30.0
# The first visit makes Tailscale fetch the certificate, which takes a while.
ANSWER_SECS = 90.0
ASK_SECS = 20.0
AGAIN_SECS = 3.0


class Problem(Exception):
    """Why it can't be done, in words for the owner."""


def look(port: int) -> tuple[Tailnet, Serve]:
    try:
        net = tailnet.read(port)
        if not net.names:
            raise Problem("This machine has no name on the tailnet. Switch MagicDNS on in the Tailscale admin "
                          "console (DNS page), and run this again.")
        return net, tailnet.read_serve(net.names[0], port)
    except TailnetDown as exc:
        raise Problem(str(exc)) from None


def is_the_app(address: str, host: str = "") -> bool:
    """Whether the bot's app answers there. Without a login it says so in a way
    nothing else does, and that shows that its own checks let the address in."""
    request = urllib.request.Request(f"{address}/api/v1/home", headers={"Host": host} if host else {})
    try:
        urllib.request.build_opener(urllib.request.ProxyHandler({})).open(request, timeout=ASK_SECS).close()
    except urllib.error.HTTPError as exc:
        with exc:
            try:
                return exc.code == 401 and json.loads(exc.read(10_000))["error"]["code"] == "unauthorized"
            except (ValueError, KeyError, TypeError, OSError):
                return False
    except (OSError, ValueError):
        return False
    return False


def is_free(port: int, net: Tailnet) -> bool:
    """Whether no program on this machine has the port on the tailnet."""
    for address in net.addresses:
        with socket.socket(socket.AF_INET6 if ":" in address else socket.AF_INET) as s:
            try:
                s.bind((address, port))
            except OSError:
                return False
    return True


def change(*args: str) -> None:
    """The one place that changes what ``tailscale serve`` has."""
    root = [] if getattr(os, "geteuid", lambda: 0)() == 0 else ["sudo", "-n"]
    command = [*root, "tailscale", "serve", *args]
    try:
        done = run_capture(command, timeout=CHANGE_SECS)
    except Exception as exc:
        raise Problem(f"`{' '.join(command)}` did not finish ({type(exc).__name__}).") from None
    if done.returncode != 0:
        said = (done.stderr or done.stdout or "").strip()[-600:]
        raise Problem(f"`{' '.join(command)}` failed: {said or 'it did not say why'}")


def turn_on(port: int) -> str:
    net, serve = look(port)
    there = next(iter(serve.app), None)
    if there in serve.public:
        raise Problem(f"Port {there} leads to the app and is open to the whole internet (Funnel). Close that first: "
                      f"`sudo tailscale funnel --https={there} off`.")
    if not net.has_certs:
        raise Problem("Tailscale has no certificate for this machine yet, so nothing was changed. Open "
                      "https://login.tailscale.com/admin/dns, press Enable HTTPS, and run this again.")
    if not is_the_app(f"http://{LOOPBACK}:{port}", net.names[0]):
        raise Problem(f"The app does not answer on {LOOPBACK}:{port}, so nothing was changed. The bot opens it while "
                      "a device is paired or a code is open: run `/app pair` in Discord, or restart a bot that is older "
                      "than this script.")
    if there is None:
        chosen = next((p for p in PORTS if p not in serve.taken | serve.public and is_free(p, net)), None)
        if chosen is None:
            raise Problem(f"The ports {PORTS[0]} to {PORTS[-1]} are all in use on this machine.")
        change("--bg", f"--https={chosen}", f"http://{LOOPBACK}:{port}")
        net, serve = look(port)
        if net.https_port is None:
            raise Problem("Tailscale took the change, but does not list the app's https address. "
                          "See `tailscale serve status`.")
    until = time.monotonic() + ANSWER_SECS
    while not is_the_app(net.https_link):
        if time.monotonic() > until:
            raise Problem(f"{net.https_link} is set up but does not answer yet. A first certificate can take a few "
                          "minutes: look again with `status`, or take it away with `off`.")
        time.sleep(AGAIN_SECS)
    return (f"The app is on {net.https_link}, only on your tailnet. Every device has to connect once more: with "
            "/app pair in Discord, or with a code from a device that is in already (Devices and apps).")


def turn_off(port: int) -> str:
    _, serve = look(port)
    if not serve.app:
        return "There is no https address for the app."
    for there in serve.app:
        # With the path: whatever else is on that port stays.
        change(f"--https={there}", "--set-path=/", "off")
    if look(port)[1].app:
        raise Problem("Tailscale still lists the app's https address. See `tailscale serve status`.")
    return "The https address is gone. The plain http address still works, without voice."


def show(port: int) -> tuple[str, bool]:
    net, serve = look(port)
    public = [p for p in serve.app if p in serve.public]
    lines = [f"Certificates: {'yes' if net.has_certs else 'no, press Enable HTTPS on https://login.tailscale.com/admin/dns'}",
             f"The app on this machine: {'answers' if is_the_app(f'http://{LOOPBACK}:{port}', net.names[0]) else 'does not answer'}"]
    works = net.https_link is not None and is_the_app(net.https_link)
    lines.append(f"Https: {net.https_link}, {'answers' if works else 'does not answer'}" if net.https_link else "Https: off")
    lines += [f"Port {p} leads to the app and is open to the whole internet (Funnel). Close it." for p in public]
    return "\n".join(lines), works and not public


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("what", choices=("status", "on", "off"))
    what, port = parser.parse_args(argv).what, config.APP_PORT
    try:
        if not port:
            raise Problem("The app is turned off on this machine (APP_PORT is 0).")
        if what == "status":
            text, good = show(port)
            print(text)
            return 0 if good else 1
        print(turn_on(port) if what == "on" else turn_off(port))
    except Problem as exc:
        print(exc, file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
