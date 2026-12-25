#!/usr/bin/env python3
"""Harness for the own app's https: what ``tailscale serve`` says, and the script.

Usage: ``python scripts/test_app_https.py``. Never runs ``tailscale`` or ``sudo``:
their answers are made up here, and a change is written down instead of made.
How the server itself behaves behind the proxy is in ``test_app_server.py``.
"""

from __future__ import annotations

import _bootstrap  # noqa: F401  -- relaunches under .venv if deps are missing

import contextlib
import http.server
import io
import json
import socket
import subprocess
import sys
import threading
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT))

import app_https  # noqa: E402

from bot import config  # noqa: E402
from bot.app_server import tailnet  # noqa: E402

NAME = "harbor.example.ts.net"
APP = 8082
FAILS: list[str] = []


def check(cond: object, label: str, detail: object = "") -> None:
    print(f"  {'PASS' if cond else 'FAIL'}  {label}" + (f"  ({detail})" if detail and not cond else ""))
    if not cond:
        FAILS.append(label)


class Box:
    """A machine with other people's things in ``tailscale serve``."""

    def __init__(self, *, certs: bool = True, answers: bool = True) -> None:
        self.certs, self.answers = certs, answers
        self.busy: set[int] = set()
        self.ran: list[list[str]] = []
        self.refuse = self.ignore = False
        self.serve = {
            "TCP": {"8080": {"HTTP": True}, "8081": {"HTTP": True}},
            "Web": {f"{NAME}:8080": {"Handlers": {"/film.mp4": {"Path": "/srv/film.mp4"}}},
                    f"{NAME}:8081": {"Handlers": {"/": {"Proxy": "http://127.0.0.1:8733"}}}},
        }

    def put(self, port: int, to: str, path: str = "/") -> None:
        self.serve["TCP"][str(port)] = {"HTTPS": True}
        self.serve["Web"].setdefault(f"{NAME}:{port}", {"Handlers": {}})["Handlers"][path] = {"Proxy": to}

    def say(self, *args: str) -> str:
        if args == ("ip",):
            return "100.64.0.7\n"
        if args[0] == "status":
            return json.dumps({"BackendState": "Running", "Self": {"DNSName": f"{NAME}."},
                               "CertDomains": [NAME] if self.certs else None})
        assert args == ("serve", "status", "--json"), args
        return json.dumps(self.serve)

    def run(self, command: list[str], **_kw: object) -> subprocess.CompletedProcess:
        self.ran.append(command)
        if self.refuse:
            return subprocess.CompletedProcess(command, 1, "", "sudo: a password is required")
        *_, last = command
        port = next(a.partition("=")[2] for a in command if a.startswith("--https="))
        if self.ignore:
            pass
        elif last == "off":
            handlers = self.serve["Web"][f"{NAME}:{port}"]["Handlers"]
            del handlers["/"]
            if not handlers:
                del self.serve["Web"][f"{NAME}:{port}"], self.serve["TCP"][port]
        else:
            self.put(int(port), last)
        return subprocess.CompletedProcess(command, 0, "", "")

    def is_the_app(self, address: str, host: str = "") -> bool:
        if address == f"http://127.0.0.1:{APP}":
            return self.answers and host == NAME
        return self.answers and address in (f"https://{NAME}:{p}" for p in tailnet.read_serve(NAME, APP).app)

    @contextlib.contextmanager
    def here(self):  # noqa: ANN201
        with (mock.patch.object(tailnet, "_run", self.say), mock.patch.object(app_https, "run_capture", self.run),
              mock.patch.object(app_https, "is_the_app", self.is_the_app), mock.patch.object(config, "APP_PORT", APP),
              mock.patch.object(app_https, "is_free", lambda port, _net: port not in self.busy),
              mock.patch.object(app_https.os, "geteuid", lambda: 1000, create=True),
              mock.patch.multiple(app_https, ANSWER_SECS=0.05, AGAIN_SECS=0.01)):
            yield self

    def call(self, what: str) -> tuple[int, str]:
        said = io.StringIO()
        with self.here(), contextlib.redirect_stdout(said), contextlib.redirect_stderr(said):
            code = app_https.main([what])
        return code, said.getvalue()


def test_reading() -> None:
    print("\nWhat tailscale serve says")
    box = Box()
    with box.here():
        check(tailnet.read_serve(NAME, APP) == tailnet.Serve(frozenset({8080, 8081})), "other projects' ports are not the app")
        check(tailnet.read(APP) == tailnet.Tailnet(("100.64.0.7",), (NAME, "harbor"), None, True), "without https there is no https")
        for to, ours in {f"http://127.0.0.1:{APP}": True, f"http://localhost:{APP}/": True, "http://127.0.0.1:8733": False,
                         f"http://127.0.0.1:{APP}/api": False, f"http://192.168.1.5:{APP}": False, f"https+insecure://127.0.0.1:{APP}": False,
                         "http://127.0.0.1:bad": False, "": False}.items():
            box.put(8443, to)
            check((tailnet.read(APP).https_port == 8443) is ours, f"{'the app' if ours else 'not the app'}: {to or 'a folder'}")
        box.put(8443, f"http://127.0.0.1:{APP}")
        check(tailnet.read(APP).https_link == f"https://{NAME}:8443", "the link has the full name and the port")
        check(tailnet.read().https_port is None, "and nobody asks without a port")
        box.serve["AllowFunnel"] = {f"{NAME}:8443": True}
        check(tailnet.read(APP).https_port is None, "one that is open to the internet is not offered")
        box.serve["AllowFunnel"] = {f"{NAME}:8443": False}
        check(tailnet.read(APP).https_port == 8443, "and one where that is off is")
        box.serve["TCP"]["8443"] = {"HTTP": True}
        check(tailnet.read(APP).https_port is None, "plain http on another port is not https")
        del box.serve["TCP"]["8443"], box.serve["Web"][f"{NAME}:8443"]
        box.put(443, f"http://127.0.0.1:{APP}")
        check(tailnet.read(APP).https_link == f"https://{NAME}", "443 needs no port in the link")
        box.serve = {"Foreground": {"abc": {"TCP": {"8443": {"HTTPS": True}}, "Web": {f"{NAME}:8443": {"Handlers": {}}}}}}
        check(8443 in tailnet.read_serve(NAME, APP).taken, "one that runs in a terminal has its port as well")
        box.serve = {}
        check(tailnet.read_serve(NAME, APP) == tailnet.Serve(), "nothing set up is an answer too")
        for odd in ([], {"Web": 5}, {"TCP": {"x": {}}}, {"Web": {"a": {}}}):
            box.serve = odd  # type: ignore[assignment]
            net = tailnet.read(APP)
            check(net.addresses and net.https_port is None, f"an answer that makes no sense leaves plain http: {odd}")
        box.certs = False
        check(not tailnet.read(APP).has_certs, "a tailnet without certificates says so")


def test_on() -> None:
    print("\non")
    box = Box()
    others = json.dumps(box.serve)
    code, said = box.call("on")
    want = ["sudo", "-n", "tailscale", "serve", "--bg", "--https=8443", f"http://127.0.0.1:{APP}"]
    check(code == 0 and box.ran == [want] and f"https://{NAME}:8443" in said, "switches it on, with one command", (said, box.ran))
    check("/app pair" in said, "and says that every device pairs again")
    code, said = box.call("on")
    check(code == 0 and len(box.ran) == 1, "a second time changes nothing", (said, box.ran))
    code, said = box.call("status")
    check(code == 0 and "answers" in said and f"https://{NAME}:8443" in said, "status says it works", said)

    code, said = box.call("off")
    check(code == 0 and box.ran[-1] == ["sudo", "-n", "tailscale", "serve", "--https=8443", "--set-path=/", "off"], "off takes that one port", box.ran[-1])
    check(json.dumps(box.serve) == others, "and the other projects still have theirs")
    ran = len(box.ran)
    check(box.call("off")[0] == 0 and len(box.ran) == ran, "off with nothing on changes nothing")

    box.put(8443, "http://127.0.0.1:9999")
    box.busy = {8444}
    code, said = box.call("on")
    check(code == 0 and "--https=8445" in box.ran[-1], "a port that something else has is left alone", box.ran[-1])
    box.put(8445, "http://127.0.0.1:9999", "/other")
    box.call("off")
    check(f"{NAME}:8445" in box.serve["Web"], "off leaves what else is on the app's port")

    print("\nWhat it refuses")

    def refuses(label: str, says: str, *, ran: int = 0, what: str = "on", **more: object) -> None:
        box = Box(**{k: v for k, v in more.items() if k in ("certs", "answers")})  # type: ignore[arg-type]
        for name, value in more.items():
            if name == "funnel":
                box.put(8443, f"http://127.0.0.1:{APP}")
                box.serve["AllowFunnel"] = {f"{NAME}:8443": True}
            elif name not in ("certs", "answers"):
                setattr(box, name, value)
        code, said = box.call(what)
        check(code == 1 and says in said and len(box.ran) == ran, label, (code, said, box.ran))

    refuses("no certificates yet", "press Enable HTTPS", certs=False)
    refuses("a port that is open to the internet", "whole internet", funnel=True)
    refuses("an app that does not answer", "nothing was changed", answers=False)
    refuses("no free port", "all in use", busy=set(app_https.PORTS))
    refuses("no right to change it", "a password is required", ran=1, refuse=True)
    refuses("a change that did not happen", "does not list", ran=1, ignore=True)
    refuses("status without https", "Https: off", what="status")
    refuses("status of a port that is open to the internet", "Close it", what="status", funnel=True)
    box = Box()
    look = box.is_the_app
    box.is_the_app = lambda address, host="": address.startswith("http://") and look(address, host)  # type: ignore[method-assign]
    code, said = box.call("on")
    check(code == 1 and "does not answer yet" in said and len(box.ran) == 1, "a certificate that is not there yet is said", said)
    with mock.patch.object(config, "APP_PORT", 0):
        said_ = io.StringIO()
        with contextlib.redirect_stderr(said_):
            check(app_https.main(["on"]) == 1 and "turned off" in said_.getvalue(), "an app that is turned off")


def test_answer() -> None:
    print("\nWho answers")

    class Other(http.server.BaseHTTPRequestHandler):
        status, body, hosts = 401, b"", []

        def do_GET(self) -> None:  # noqa: N802
            Other.hosts.append(self.headers["Host"])
            self.send_response(Other.status)
            self.send_header("Content-Length", str(len(Other.body)))
            self.end_headers()
            self.wfile.write(Other.body)

        def log_message(self, *_a: object) -> None:
            pass

    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Other)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    address = f"http://127.0.0.1:{server.server_port}"
    ours = json.dumps({"error": {"code": "unauthorized", "message": "x"}}).encode()
    for status, body, is_ours in ((401, ours, True), (200, ours, False), (401, b"<html>", False), (401, b"[]", False), (403, ours, False), (502, b"", False)):
        Other.status, Other.body = status, body
        check(app_https.is_the_app(address, NAME) is is_ours, f"{'the app' if is_ours else 'something else'}: {status} {body[:12]!r}")
    check(set(Other.hosts) == {NAME}, "asked under the name of this machine", Other.hosts)
    server.shutdown()
    server.server_close()
    check(not app_https.is_the_app(address, NAME), "nobody there is not the app")
    with socket.socket() as taken:
        taken.bind(("127.0.0.1", 0))
        taken.listen()
        net = tailnet.Tailnet(("127.0.0.1",))
        check(not app_https.is_free(taken.getsockname()[1], net), "a port that is taken is seen")
        port = taken.getsockname()[1]
    check(app_https.is_free(port, net), "and a free one too")


if __name__ == "__main__":
    for test in (test_reading, test_on, test_answer):
        test()
    print(f"\n{'FAIL' if FAILS else 'OK'}: {len(FAILS)} failure(s)")
    for failed in FAILS:
        print(f"  - {failed}")
    sys.exit(1 if FAILS else 0)
