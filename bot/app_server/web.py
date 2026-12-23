"""The HTTP side: who may ask, what is answered, and with which headers.

Every request passes the same three questions before anything else happens.
Does it come from this tailnet (or this machine), is it meant for this machine
by name, and, for anything but the app's own files and the pairing itself, does
it carry the token of a paired device. Tailscale's identity headers are never
looked at: without ``tailscale serve`` in front anybody can send them.

Errors are ``ErrorResponse`` in app/contract/api.ts. Only a 401 means "pair
again", so a refused address gets a 403. The path of a request, the code and the
token never reach a log.
"""

from __future__ import annotations

import asyncio
import gzip
import hashlib
import json
import logging
import re
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import Any
from urllib.parse import urlsplit

from aiohttp import web

from bot.app_server.access import Access, DevicesFull, DevicesUnreadable, TooManyTries
from bot.app_server.events import MAX_LIMIT, LogUnavailable
from bot.app_server.model import BadCursor, World
from bot.app_server.source import Source
from bot.app_server.tailnet import may_connect
from bot.fsutil import open_contained

log = logging.getLogger(__name__)
# aiohttp puts pieces of a broken request in its messages, so it gets a logger
# that says nothing. What goes wrong in a handler is logged here, by type.
SILENT_LOG = logging.getLogger("bot.app_server.aiohttp")
SILENT_LOG.disabled = True

SHUTDOWN_SECS = 2.0
PAIR_BYTES = 4096
PAIR_READ_SECS = 10.0
GZIP_FROM = 1024
DEFAULT_LIMIT = 100

HEADERS = {
    "Content-Security-Policy": (
        "default-src 'none'; script-src 'self'; connect-src 'self'; font-src 'self'; "
        "style-src 'self'; img-src 'self' data:; base-uri 'none'; form-action 'none'; "
        "frame-ancestors 'none'"
    ),
    "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "no-referrer",
}
_TYPES = {
    ".html": "text/html; charset=utf-8", ".js": "text/javascript; charset=utf-8",
    ".css": "text/css; charset=utf-8", ".json": "application/json", ".svg": "image/svg+xml",
    ".woff2": "font/woff2", ".png": "image/png", ".ico": "image/x-icon",
}
_PACKED = frozenset({".woff2", ".png", ".ico"})
_HASHED = re.compile(r"assets/[\w.-]+-[\w-]{8,}\.\w+")
# They change on every read, or with every event in any thread. An answer that
# is otherwise the same is not news.
_NOT_NEWS = ("generated_at", "latest_id", "next_after")


class Refused(Exception):
    """Becomes an ``ErrorResponse``."""

    def __init__(self, status: int, code: str, message: str, retry_after: int | None = None) -> None:
        super().__init__(code)
        self.status, self.code, self.message, self.retry_after = status, code, message, retry_after


@dataclass(frozen=True)
class Answer:
    """A body that is ready to go out, made in a worker."""
    etag: str
    body: bytes
    packed: bytes | None
    content_type: str = "application/json; charset=utf-8"
    cache: str = "no-store"


def _pack(body: bytes) -> bytes | None:
    return gzip.compress(body, 6, mtime=0) if len(body) > GZIP_FROM else None


def _dump(value: Any) -> bytes:
    return json.dumps(value, ensure_ascii=False, separators=(",", ":")).encode("utf-8", "replace")


def _etag(body: bytes) -> str:
    return f'W/"{hashlib.sha256(body).hexdigest()[:32]}"'


def _json_answer(value: dict, known: str) -> Answer:
    etag = _etag(_dump({k: v for k, v in value.items() if k not in _NOT_NEWS}))
    if etag == known:
        return Answer(etag, b"", None)
    body = _dump(value)
    return Answer(etag, body, _pack(body))


def _respond(request: web.Request, answer: Answer) -> web.Response:
    headers = {"ETag": answer.etag, "Cache-Control": answer.cache, "Vary": "Accept-Encoding"}
    if request.headers.get("If-None-Match") == answer.etag:
        return web.Response(status=304, headers=headers)
    headers["Content-Type"] = answer.content_type
    body = answer.body
    if answer.packed is not None and "gzip" in request.headers.get("Accept-Encoding", "").lower():
        headers["Content-Encoding"], body = "gzip", answer.packed
    return web.Response(body=body, headers=headers)


def _error(exc: Refused) -> web.Response:
    error: dict[str, Any] = {"code": exc.code, "message": exc.message}
    headers = {"Cache-Control": "no-store"}
    if exc.retry_after is not None:
        error["retry_after"] = exc.retry_after
        headers["Retry-After"] = str(exc.retry_after)
    if exc.status == 401:
        headers["WWW-Authenticate"] = "Bearer"
    return web.json_response({"error": error}, status=exc.status, headers=headers)


def _host_name(host: str) -> str:
    """The name in a Host header, without its port."""
    try:
        return (urlsplit(f"//{host}").hostname or "").rstrip(".")
    except ValueError:
        return ""


def _from_the_app(request: web.Request) -> bool:
    """Whether the page that asks came from this server."""
    try:
        origin = urlsplit(request.headers.get("Origin", ""))
    except ValueError:
        return False
    return origin.scheme in ("http", "https") and origin.netloc.lower() == request.headers["Host"].lower()


def _whole(query: Any, name: str, *, low: int, high: int) -> int | None:
    raw = query.get(name)
    if raw is None:
        return None
    # Not int() alone: it also takes "1_0", signs and other scripts.
    if not (raw.isascii() and raw.isdigit() and len(raw) <= 19 and low <= int(raw) <= high):
        raise Refused(400, "bad_request", f"{name} is not a number in range.")
    return int(raw)


# --- The app's own files ---


class Files:
    """The build that ``current`` points at. Nothing in it is private."""

    def __init__(self, app_dir: Path) -> None:
        self._dir = app_dir.resolve()
        self._cached: dict[Path, Answer] = {}

    def get(self, name: str) -> Answer | None:
        """Runs in a worker."""
        name = name or "index.html"
        path = PurePosixPath(name)
        if path.is_absolute() or ".." in path.parts or "\\" in name or "\0" in name:
            return None
        current = (self._dir / "current").resolve()
        if current.parent != self._dir / "builds":
            return None
        roots = [current]
        if _HASHED.fullmatch(name):
            # A page that is open since before a new build still asks for its
            # own files. Their names have their content in them.
            roots += sorted((p for p in (self._dir / "builds").iterdir()
                             if p.is_dir() and p != current), reverse=True)
        for root in roots:
            file = root / path
            answer = self._cached.get(file) or self._read(file, root, bool(_HASHED.fullmatch(name)))
            if answer is None:
                continue
            if root == current and answer.cache != "no-cache":
                # Two workers can be here at once, so the dict is replaced whole.
                self._cached = {p: a for p, a in self._cached.items() if p.is_relative_to(current)} | {file: answer}
            return answer
        return None

    @staticmethod
    def _read(file: Path, root: Path, hashed: bool) -> Answer | None:
        opened = open_contained(file, root)
        if opened is None:
            return None
        with opened:
            body = opened.read()
        return Answer(
            _etag(body), body, None if file.suffix in _PACKED else _pack(body),
            _TYPES.get(file.suffix, "application/octet-stream"),
            "public, max-age=31536000, immutable" if hashed else "no-cache",
        )


# --- The questions ---


class Api:
    def __init__(self, access: Access, source: Source, files: Files, hosts: Callable[[], frozenset[str]]) -> None:
        self._access = access
        self._source = source
        self._files = files
        self._hosts = hosts

    def make_app(self) -> web.Application:
        app = web.Application(middlewares=[self._guard], client_max_size=PAIR_BYTES, logger=SILENT_LOG)
        app.on_response_prepare.append(self._add_headers)
        for path, handler in {
            "/api/v1/home": self.home,
            "/api/v1/repos/{name}": self.repo,
            "/api/v1/repos/{name}/archive": self.archive,
            "/api/v1/threads/{id}": self.thread,
            "/api/v1/threads/{id}/family": self.family,
        }.items():
            app.router.add_get(path, handler, allow_head=False)
        app.router.add_post("/api/v1/pair", self.pair)
        app.router.add_get("/{file:(?!api/).*}", self.file, allow_head=False)
        return app

    @staticmethod
    async def _add_headers(request: web.Request, response: web.StreamResponse) -> None:
        response.headers.update(HEADERS)
        response.headers.pop("Server", None)

    @web.middleware
    async def _guard(
        self, request: web.Request, handler: Callable[[web.Request], Awaitable[web.StreamResponse]],
    ) -> web.StreamResponse:
        try:
            if not may_connect(request.remote or ""):
                raise Refused(403, "bad_request", "This address is not on the tailnet.")
            if _host_name(request.headers.get("Host", "")) not in self._hosts():
                raise Refused(403, "bad_request", "This is not a name of this machine.")
            if request.path.startswith("/api/") and request.path != "/api/v1/pair":
                self._authorize(request)
            return await handler(request)
        except Refused as exc:
            return _error(exc)
        except web.HTTPException as exc:
            missing = exc.status == 404
            return _error(Refused(exc.status, "not_found" if missing else "bad_request",
                                  "There is nothing here." if missing else "That is not a question this server takes."))
        except LogUnavailable:
            return _error(Refused(503, "unavailable", "The bot is not recording conversations right now."))
        except Exception as exc:
            log.warning("App: a request failed (%s)", type(exc).__name__)
            return _error(Refused(500, "internal", "Something went wrong in the bot."))

    def _authorize(self, request: web.Request) -> None:
        kind, _, token = request.headers.get("Authorization", "").partition(" ")
        if kind.lower() != "bearer" or not self._access.check(token.strip()):
            raise Refused(401, "unauthorized", "This device is not paired. Run /app pair in Discord.")

    async def _ask(self, request: web.Request, question: Callable[[World], dict | None]) -> web.Response:
        known = request.headers.get("If-None-Match", "")

        def answer(world: World) -> Answer | None:
            value = question(world)
            return None if value is None else _json_answer(value, known)

        try:
            ready = await self._source.ask(answer)
        except BadCursor:
            raise Refused(400, "bad_request", "That is not a cursor from this server.") from None
        if ready is None:
            raise Refused(404, "not_found", "The bot does not know this one.")
        return _respond(request, ready)

    async def home(self, request: web.Request) -> web.Response:
        return await self._ask(request, World.home)

    async def repo(self, request: web.Request) -> web.Response:
        name = request.match_info["name"]
        return await self._ask(request, lambda world: world.repo(name))

    async def archive(self, request: web.Request) -> web.Response:
        name, cursor = request.match_info["name"], request.query.get("cursor")
        return await self._ask(request, lambda world: world.archive(name, cursor))

    async def family(self, request: web.Request) -> web.Response:
        tid, query = request.match_info["id"], request.query
        # "none" asks for the members without a round, which is not the same as
        # not asking for a round.
        any_round, none = "round" not in query, query.get("round") == "none"
        number = None if any_round or none else _whole(query, "round", low=1, high=1_000_000)
        return await self._ask(request, lambda world: world.family(
            tid, any_round=any_round, round_=number, cursor=query.get("cursor")))

    async def thread(self, request: web.Request) -> web.Response:
        tid, query = request.match_info["id"], request.query
        after, before = (_whole(query, n, low=0, high=2**63 - 1) for n in ("after", "before"))
        if after is not None and before is not None:
            raise Refused(400, "bad_request", "Ask for after or before, not both.")
        limit = _whole(query, "limit", low=1, high=MAX_LIMIT) or DEFAULT_LIMIT

        def question(world: World) -> dict | None:
            if not world.has_thread(tid):
                return None
            if not world.log_on:
                raise LogUnavailable("the log is off")
            return world.thread(tid, self._source.events.page(tid, after=after, before=before, limit=limit))

        return await self._ask(request, question)

    async def file(self, request: web.Request) -> web.Response:
        answer = await self._source.run(self._files.get, request.match_info["file"])
        if answer is None:
            raise web.HTTPNotFound
        return _respond(request, answer)

    async def pair(self, request: web.Request) -> web.Response:
        """A browser sends a JSON body to another site only after asking, and
        nothing here answers that question. The Origin says the same once more."""
        if request.content_type != "application/json":
            raise Refused(415, "bad_request", "Send JSON.")
        if not _from_the_app(request):
            raise Refused(403, "bad_request", "Pairing works from the app itself only.")
        try:
            asked = json.loads(await asyncio.wait_for(request.read(), PAIR_READ_SECS))
            code, name = asked["code"], asked.get("name") or ""
        except (ValueError, KeyError, TypeError, AttributeError, TimeoutError):
            raise Refused(400, "bad_request", "Send a code.") from None
        if not (isinstance(code, str) and isinstance(name, str)):
            raise Refused(400, "bad_request", "Send a code.")
        try:
            got = await self._source.run(self._access.redeem, code, name)
        except TooManyTries as exc:
            raise Refused(429, "rate_limited", "Too many tries. Wait a moment.", exc.retry_after) from None
        except DevicesFull:
            raise Refused(503, "unavailable", "There are too many devices already. Forget one with /app forget.") from None
        except (DevicesUnreadable, OSError):
            raise Refused(503, "unavailable", "The bot could not save this device.") from None
        if got is None:
            raise Refused(401, "unauthorized", "This code is wrong or no longer valid.")
        token, name = got
        log.info("App: a device was paired")
        return web.json_response({"token": token, "name": name}, headers={"Cache-Control": "no-store"})
