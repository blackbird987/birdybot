"""A small Discord on 127.0.0.1 that does what a test tells it, and the real bot on it.

``Discord`` is the server: the REST routes the bot uses and a gateway with resume,
spoken to by the installed discord.py. It can refuse, answer 503 or 500, be slow,
not answer at all, or take a message and break the line before the answer. It keeps
every message with its order and nonce, so lost, double and out of order are counted
and not guessed.

``Machine`` is a copy of this checkout in a scratch folder with the whole bot started
in it (``bot.app.run``), an invented token, a stand-in for the CLI and the own app's
server on a free port. It never starts on a real token, a readable ``.env`` that is not
its own, or an address that is not 127.0.0.1.

Run as ``python _scripted_discord.py --bot`` it is that bot's process.
"""

from __future__ import annotations

import _bootstrap  # noqa: F401  -- relaunches under .venv if deps are missing

import ast
import asyncio
import contextlib
import json
import os
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path

import aiohttp
from aiohttp import web

ROOT = Path(__file__).resolve().parents[1]
TOKEN = "invented-token-of-a-test"
GUILD, CATEGORY, LOBBY, FORUM = (f"9000000000000000{n}" for n in (10, 11, 12, 13))
CONTROL, ARCHIVE, BOT, OWNER, GUEST = (f"9000000000000000{n}" for n in (14, 15, 16, 17, 18))
A, B, C = (f"9000000000000000{n}" for n in (20, 21, 22))
EPOCH = 1420070400000
REPO = "harbor"


def free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def _json(data: object, status: int = 200) -> web.Response:
    """With the very header discord.py looks for: without a charset in it."""
    return web.Response(body=json.dumps(data).encode(), status=status,
                        headers={"Content-Type": "application/json"})


def _iso(when: float | None = None) -> str:
    return datetime.fromtimestamp(when or time.time(), timezone.utc).isoformat()


# --- Discord ---

class Discord:
    def __init__(self) -> None:
        self.port = free_port()
        self.road_port = free_port()    # stands in for the API of Claude
        self.road_open, self.road_asked = True, 0
        self.mode = "ok"                # ok, refuse, 503, 500, slow, hang
        self.only_gateway_down = False
        self.wrong_token = False
        self.guild_away = False
        self.take_and_break = 0         # so many sends are kept, but the line breaks
        self.slow_secs = 3.0
        self.next: list[tuple[int, dict]] = []  # an answer for each of the next calls to the API
        self.messages: dict[str, list[dict]] = {}
        self.nonces: dict[tuple[str, str], dict] = {}
        self.sent: list[dict] = []      # what the bot posted, in the order it came
        self.calls: list[tuple[float, str, str, int]] = []
        self.unknown: list[str] = []
        self.sessions: dict[str, list[dict]] = {}
        self.identifies = self.resumes = 0
        self._sockets: set[web.WebSocketResponse] = set()
        self._of: dict[web.WebSocketResponse, str] = {}
        self._last = 0
        self._runner: web.AppRunner | None = None
        self._site: web.TCPSite | None = None
        self._open: dict[int, web.Request] = {}
        self._let_go = asyncio.Event()
        self.channels: dict[str, dict] = {}
        self._channel(CATEGORY, 4, "Bot")
        self._channel(LOBBY, 0, "the-ark", CATEGORY)
        self._channel(FORUM, 15, REPO, CATEGORY, available_tags=[], default_reaction_emoji=None)
        for tid, name in ((CONTROL, "Control Room"), (ARCHIVE, "Archive"),
                          (A, "First"), (B, "Second"), (C, "Third")):
            self.thread(tid, name)

    # What is there

    def snowflake(self) -> str:
        self._last = max(self._last + 1, (int(time.time() * 1000) - EPOCH) << 22)
        return str(self._last)

    def _channel(self, cid: str, type_: int, name: str, parent: str | None = None, **more) -> dict:
        self.channels[cid] = {
            "id": cid, "type": type_, "name": name, "guild_id": GUILD, "position": 0,
            "permission_overwrites": [], "parent_id": parent, "nsfw": False, "topic": None,
            "rate_limit_per_user": 0, "last_message_id": None, "flags": 0, **more}
        return self.channels[cid]

    def thread(self, tid: str, name: str, parent: str = FORUM, **more) -> dict:
        self.messages.setdefault(tid, [])
        made = self._channel(
            tid, 11, name, parent, owner_id=BOT, message_count=0, member_count=1,
            total_message_sent=0, applied_tags=[], thread_metadata={
                "archived": False, "auto_archive_duration": 10080, "locked": False,
                "archive_timestamp": _iso(), "create_timestamp": _iso()}, **more)
        self._tell("THREAD_CREATE", {**made, "newly_created": True})
        return made

    def _user(self, uid: str) -> dict:
        name = {BOT: "the-bot", OWNER: "owner", GUEST: "guest"}.get(uid, "somebody")
        return {"id": uid, "username": name, "discriminator": "0", "avatar": None,
                "global_name": name, "bot": uid == BOT}

    def _member(self, uid: str) -> dict:
        return {"user": self._user(uid), "roles": [], "joined_at": _iso(), "deaf": False,
                "mute": False, "flags": 0, "nick": None}

    def guild(self) -> dict:
        return {
            "id": GUILD, "name": "Harbor", "owner_id": OWNER, "member_count": 3, "large": False,
            "roles": [{"id": GUILD, "name": "@everyone", "permissions": str(2 ** 50 - 1), "position": 0,
                       "color": 0, "hoist": False, "managed": False, "mentionable": False, "flags": 0}],
            "emojis": [], "stickers": [], "features": [], "verification_level": 0,
            "default_message_notifications": 0, "explicit_content_filter": 0, "mfa_level": 0,
            "nsfw_level": 0, "premium_tier": 0, "preferred_locale": "en-US", "afk_timeout": 0,
            "system_channel_id": None, "system_channel_flags": 0, "rules_channel_id": None,
            "public_updates_channel_id": None, "afk_channel_id": None, "premium_progress_bar_enabled": False,
            "channels": [c for c in self.channels.values() if c["type"] != 11],
            "threads": [c for c in self.channels.values()
                        if c["type"] == 11 and not c["thread_metadata"]["archived"]],
            "members": [self._member(u) for u in (BOT, OWNER, GUEST)],
            "presences": [], "voice_states": [], "stage_instances": [], "guild_scheduled_events": []}

    def _message(self, cid: str, author: str, body: dict, files: list[dict] = ()) -> dict:
        mid = self.snowflake()
        embeds = body.get("embeds") or ([body["embed"]] if body.get("embed") else [])
        new = {
            "id": mid, "channel_id": cid, "guild_id": GUILD, "author": self._user(author),
            "content": body.get("content") or "", "timestamp": _iso(), "edited_timestamp": None,
            "tts": False, "mention_everyone": False, "mentions": [], "mention_roles": [],
            "attachments": list(files), "embeds": [{"type": "rich", **e} for e in embeds],
            "pinned": False, "type": 0, "components": body.get("components") or [],
            "flags": body.get("flags") or 0, "nonce": body.get("nonce")}
        self.messages.setdefault(cid, []).append(new)
        return new

    def type(self, cid: str, text: str, author: str = OWNER) -> dict:
        """Somebody types in Discord itself."""
        new = self._message(cid, author, {"content": text})
        self._tell("MESSAGE_CREATE", {**new, "member": self._member(author)})
        return new

    def by_bot(self, cid: str, text: str = "") -> list[dict]:
        """What the bot has in a thread now that shows *text*."""
        return [m for m in self.messages.get(cid, [])
                if m["author"]["id"] == BOT and text in self.reads(m)]

    @staticmethod
    def reads(message: dict) -> str:
        parts = [message["content"]]
        for e in message["embeds"]:
            parts += [e.get("title") or "", e.get("description") or ""]
            parts += [f"{f['name']} {f['value']}" for f in e.get("fields") or []]
            parts.append((e.get("footer") or {}).get("text") or "")
        return "\n".join(filter(None, parts))

    # On and off

    async def start(self) -> Discord:
        app = web.Application(client_max_size=30 * 2 ** 20)
        app.router.add_get("/gateway-socket/", self._gateway)
        app.router.add_route("*", "/{path:.*}", self._rest)
        self._runner = web.AppRunner(app, access_log=None, shutdown_timeout=0.2)
        await self._runner.setup()
        await self._listen()
        road = web.Application()
        road.router.add_route("*", "/", self._road)
        self._road_runner = web.AppRunner(road, access_log=None, shutdown_timeout=0.2)
        await self._road_runner.setup()
        await web.TCPSite(self._road_runner, "127.0.0.1", self.road_port).start()
        return self

    async def _road(self, request: web.Request) -> web.Response:
        self.road_asked += 1
        if not self.road_open and request.transport is not None:
            request.transport.abort()
        return web.Response(status=404)

    async def _listen(self) -> None:
        if self._site is None:
            self._site = web.TCPSite(self._runner, "127.0.0.1", self.port, reuse_address=True)
            await self._site.start()

    async def away(self, how: str = "refuse", *, gateway: bool = True) -> None:
        """Gone from now on, in the way *how* says, also for what is under way."""
        self.mode = how
        if how == "refuse" and self._site is not None:
            await self._site.stop()
            self._site = None
        if how in ("refuse", "503", "500"):
            self._abort()
        if gateway:
            await self.drop_gateway()

    async def back(self) -> None:
        self.mode, self.only_gateway_down = "ok", False
        self._let_go.set()
        self._let_go = asyncio.Event()
        await self._listen()

    def _abort(self) -> None:
        for request in list(self._open.values()):
            if request.transport is not None:
                request.transport.abort()

    async def drop_gateway(self, code: int | None = None, *, forget: bool = False) -> None:
        """The line goes. *forget*: and cannot be resumed afterwards."""
        if forget:
            self.sessions.clear()
        for ws in list(self._sockets):
            if code is not None:
                with contextlib.suppress(Exception):
                    await asyncio.wait_for(ws.close(code=code), 1)
            elif ws._req is not None and ws._req.transport is not None:
                ws._req.transport.abort()

    async def stop(self) -> None:
        self._let_go.set()
        await self.drop_gateway()
        if self._runner is not None:
            await self._runner.cleanup()
            await self._road_runner.cleanup()

    # The gateway

    def _tell(self, kind: str, data: dict) -> None:
        for sid, log in self.sessions.items():
            event = {"op": 0, "t": kind, "s": len(log) + 1, "d": data}
            log.append(event)
            for ws, its in self._of.items():
                if its == sid and not ws.closed:
                    asyncio.ensure_future(self._put(ws, event))

    @staticmethod
    async def _put(ws, event: dict) -> None:  # noqa: ANN001
        with contextlib.suppress(Exception):
            await ws.send_str(json.dumps(event))

    async def _gateway(self, request: web.Request) -> web.StreamResponse:
        if self.mode != "ok" or self.only_gateway_down:
            return await self._trouble(request) or web.Response(status=503)
        ws = web.WebSocketResponse(compress=False)
        await ws.prepare(request)
        self._sockets.add(ws)
        try:
            await ws.send_json({"op": 10, "d": {"heartbeat_interval": 2000}})
            async for msg in ws:
                if msg.type is not aiohttp.WSMsgType.TEXT:
                    continue
                said = msg.json()
                if said["op"] == 1:
                    await ws.send_json({"op": 11})
                elif said["op"] == 2:
                    if self.wrong_token:
                        await ws.close(code=4004)
                        break
                    self.identifies += 1
                    sid = uuid.uuid4().hex
                    self.sessions[sid], self._of[ws] = [], sid
                    ready = {"v": 10, "user": self._user(BOT), "session_id": sid, "session_type": "normal",
                             "resume_gateway_url": f"ws://127.0.0.1:{self.port}/gateway-socket/",
                             "application": {"id": BOT, "flags": 0},
                             "guilds": [{"id": GUILD, "unavailable": True}], "private_channels": []}
                    for kind, data in [("READY", ready)] + (
                            [] if self.guild_away else [("GUILD_CREATE", self.guild())]):
                        event = {"op": 0, "t": kind, "s": len(self.sessions[sid]) + 1, "d": data}
                        self.sessions[sid].append(event)
                        await ws.send_str(json.dumps(event))
                elif said["op"] == 6:
                    sid, seq = said["d"]["session_id"], said["d"]["seq"] or 0
                    if sid not in self.sessions:
                        await ws.send_json({"op": 9, "d": False})
                        continue
                    self.resumes += 1
                    self._of[ws] = sid
                    for event in self.sessions[sid][seq:]:
                        await ws.send_str(json.dumps(event))
                    event = {"op": 0, "t": "RESUMED", "s": len(self.sessions[sid]) + 1, "d": {}}
                    self.sessions[sid].append(event)
                    await ws.send_str(json.dumps(event))
                elif said["op"] == 8:       # members
                    await self._put(ws, {"op": 0, "t": "GUILD_MEMBERS_CHUNK", "s": None, "d": {
                        "guild_id": GUILD, "members": [self._member(u) for u in (BOT, OWNER, GUEST)],
                        "chunk_index": 0, "chunk_count": 1, "nonce": said["d"].get("nonce")}})
        finally:
            self._sockets.discard(ws)
            self._of.pop(ws, None)
        return ws

    # REST

    async def _trouble(self, request: web.Request) -> web.StreamResponse | None:
        if self.next and request.headers.get("User-Agent", "").startswith("DiscordBot"):
            status, body = self.next.pop(0)
            answer = _json(body, status=status)
            answer.headers["Via"] = "1.1 scripted"     # without it a 429 counts as Cloudflare's
            return answer
        if self.mode in ("503", "500"):
            return _json({"message": "scripted"}, status=int(self.mode))
        if self.mode == "slow":
            await asyncio.sleep(self.slow_secs)
        elif self.mode == "hang":
            self._open[id(request)] = request
            try:
                await self._let_go.wait()
            finally:
                self._open.pop(id(request), None)
            return _json({"message": "late"}, status=504)
        return None

    async def _rest(self, request: web.Request) -> web.StreamResponse:
        path = "/" + request.match_info["path"].split("api/v10/", 1)[-1]
        started = time.time()
        self._open[id(request)] = request
        try:
            answer = await self._trouble(request)
            if answer is None:
                if self.wrong_token or request.headers.get("Authorization", "") not in ("", f"Bot {TOKEN}"):
                    answer = _json({"message": "401: Unauthorized", "code": 0}, status=401)
                else:
                    answer = await self._answer(request, path)
        finally:
            self._open.pop(id(request), None)
        self.calls.append((started, request.method, path, answer.status))
        return answer

    @staticmethod
    def _gone(code: int = 10003, status: int = 404, text: str = "Unknown Channel") -> web.Response:
        return _json({"message": text, "code": code}, status=status)

    async def _body(self, request: web.Request) -> tuple[dict, list[dict]]:
        if "multipart" not in request.headers.get("Content-Type", ""):
            raw = await request.read()
            return (json.loads(raw) if raw else {}), []
        body, files = {}, []
        async for part in await request.multipart():
            if part.name == "payload_json":
                body = json.loads(await part.text())
            else:
                raw = await part.read()
                files.append({"id": self.snowflake(), "filename": part.filename, "size": len(raw),
                              "url": f"http://127.0.0.1:{self.port}/files/{part.filename}",
                              "proxy_url": "", "content_type": "application/octet-stream"})
        return body, files

    async def _answer(self, request: web.Request, path: str) -> web.Response:
        say, method = _json, request.method
        parts = path.strip("/").split("/")
        match parts:
            case ["users", "@me"]:
                return say({**self._user(BOT), "verified": True, "mfa_enabled": True, "flags": 0})
            case ["gateway"] | ["gateway", "bot"]:
                return say({"url": f"ws://127.0.0.1:{self.port}/gateway-socket/", "shards": 1,
                            "session_start_limit": {"total": 9, "remaining": 9, "reset_after": 1,
                                                    "max_concurrency": 1}})
            case ["oauth2", "applications", "@me"] | ["applications", "@me"]:
                return say({"id": BOT, "name": "the-bot", "icon": None, "description": "", "summary": "",
                            "bot_public": False, "bot_require_code_grant": False, "verify_key": "x",
                            "flags": 0, "owner": self._user(OWNER), "team": None})
            case ["applications", _, *_, "commands"]:
                body, _files = await self._body(request)
                return say([{**c, "id": self.snowflake(), "application_id": BOT, "version": "1",
                             "default_member_permissions": None, "description": c.get("description", ""),
                             "type": c.get("type", 1)} for c in (body or [])])
            case ["guilds", _]:
                return say(self.guild())
            case ["guilds", _, "channels"] if method == "GET":
                return say([c for c in self.channels.values() if c["type"] != 11])
            case ["guilds", _, "threads", "active"]:
                live = [c for c in self.channels.values() if c["type"] == 11]
                return say({"threads": live, "members": []})
            case ["guilds", _, "members", uid]:
                return say(self._member(uid))
            case ["guilds", _, "members"]:
                return say([self._member(u) for u in (BOT, OWNER, GUEST)])
            case ["guilds", _, "roles"]:
                return say(self.guild()["roles"] if method == "GET" else
                           {**self.guild()["roles"][0], "id": self.snowflake(), "name": "role"})
            case ["channels", cid, *rest]:
                if cid not in self.channels:
                    return self._gone()
                return await self._in_channel(request, self.channels[cid], rest)
        self.unknown.append(f"{method} {path}")
        return self._gone(0, 404, "404: Not Found")

    async def _in_channel(self, request: web.Request, ch: dict, rest: list[str]) -> web.Response:
        say, method, cid = _json, request.method, ch["id"]
        meta = ch.get("thread_metadata")
        match rest:
            case []:
                if method == "PATCH":
                    body, _files = await self._body(request)
                    if meta and meta["archived"] and "archived" not in body:
                        return self._gone(50083, 400, "Thread is archived")
                    for key in ("archived", "locked", "auto_archive_duration"):
                        if meta and key in body:
                            meta[key] = body[key]
                    for key in ("name", "applied_tags", "topic", "parent_id", "available_tags", "flags"):
                        if key in body:
                            ch[key] = body[key]
                    for n, tag in enumerate(ch.get("available_tags") or []):
                        tag.setdefault("id", f"9000000000000001{n:02d}")
                        tag.setdefault("moderated", False)
                        tag.setdefault("emoji_id", None)
                        tag.setdefault("emoji_name", None)
                    self._tell("THREAD_UPDATE" if meta else "CHANNEL_UPDATE", ch)
                elif method == "DELETE":
                    del self.channels[cid]
                return say(ch)
            case ["messages"] if method == "GET":
                asked, found = request.query, list(self.messages.get(cid, []))
                limit = int(asked.get("limit", 50))
                if "after" in asked:
                    found = [m for m in found if int(m["id"]) > int(asked["after"])][:limit][::-1]
                else:
                    if "before" in asked:
                        found = [m for m in found if int(m["id"]) < int(asked["before"])]
                    elif "around" in asked:
                        found = [m for m in found if abs(int(m["id"]) - int(asked["around"])) < 10 ** 12]
                    found = found[-limit:][::-1]
                return say(found)
            case ["messages"]:
                if meta and meta["locked"]:
                    return self._gone(50001, 403, "Missing Access")
                body, files = await self._body(request)
                nonce = (cid, str(body.get("nonce")))
                known = self.nonces.get(nonce) if body.get("enforce_nonce") else None
                new = known or self._message(cid, BOT, body, files)
                if known is None:
                    self.nonces[nonce] = new
                    self.sent.append({"thread": cid, "id": new["id"], "text": self.reads(new),
                                      "nonce": new["nonce"], "at": time.time(), "files": len(files)})
                    if meta:
                        meta["archived"] = False
                    self._tell("MESSAGE_CREATE", new)
                if self.take_and_break > 0:
                    self.take_and_break -= 1
                    request.transport.abort()
                return say(new)
            case ["messages", "pins"]:
                return say({"items": [], "has_more": False})
            case ["pins"]:
                return say([])
            case ["messages", "pins", _] | ["pins", _] | ["thread-members", *_] | ["typing"]:
                return web.Response(status=204) if method != "GET" else say([])
            case ["messages", "bulk-delete"]:
                body, _files = await self._body(request)
                self.messages[cid] = [m for m in self.messages.get(cid, []) if m["id"] not in body["messages"]]
                return web.Response(status=204)
            case ["messages", mid, *more]:
                found = next((m for m in self.messages.get(cid, []) if m["id"] == mid), None)
                if found is None:
                    if mid == cid:          # a forum post's first message
                        return self._gone(10008, 404, "Unknown Message")
                    return self._gone(10008, 404, "Unknown Message")
                if more:
                    return web.Response(status=204)
                if method == "DELETE":
                    self.messages[cid].remove(found)
                    return web.Response(status=204)
                if method == "PATCH":
                    body, _files = await self._body(request)
                    for key in ("content", "embeds", "components"):
                        if key in body:
                            found[key] = body[key] if body[key] is not None else ("" if key == "content" else [])
                    found["embeds"] = [{"type": "rich", **e} for e in found["embeds"]]
                    found["edited_timestamp"] = _iso()
                return say(found)
            case ["threads"] if method == "POST":
                body, files = await self._body(request)
                tid = self.snowflake()
                new = self.thread(tid, body.get("name", "new"), cid)
                new["message"] = self._message(tid, BOT, body.get("message") or {}, files)
                return say(new)
            case ["threads", "archived", *_] | ["users", "@me", "threads", "archived", *_]:
                return say({"threads": [], "members": [], "has_more": False})
            case ["webhooks"]:
                return say([])
        self.unknown.append(f"{method} /channels/…/{'/'.join(rest)}")
        return self._gone(0, 404, "404: Not Found")


# --- The bot ---

def _fake_cli(box: Path) -> str:
    """The stand-in of `_cut_off_world.py`, read and not imported: importing it reads
    the settings of this machine's real bot."""
    tree = ast.parse((ROOT / "scripts/_cut_off_world.py").read_text())
    body = next(ast.literal_eval(n.value) for n in tree.body
                if isinstance(n, ast.Assign) and n.targets[0].id == "FAKE_CLI")
    script = body.format(python=sys.executable, box=str(box))
    first, rest = script.split("\n", 1)
    return (f"{first}\nimport sys\nif '--version' in sys.argv:\n"
            f"    print('9.9.9 (Claude Code)'); sys.exit(0)\n{rest}")


class Machine:
    """The whole bot in a scratch folder, as a process of its own."""

    def __init__(self, discord: Discord, *, code: Path = ROOT, seams: dict | None = None, **env: str) -> None:
        self.tmp = Path(tempfile.mkdtemp(prefix="bot-away-"))
        self.discord, self.proc, self.log = discord, None, self.tmp / "out.log"
        self.code, self.box, self.data = self.tmp / "code", self.tmp / "box", self.tmp / "data"
        # The way to Claude is asked of the stand-in, never of the internet.
        self.port, self.seams = free_port(), {
            "bot.claude.road.URL": f"http://127.0.0.1:{discord.road_port}/", **(seams or {})}
        self.claude = self.tmp / "home/.claude"
        for folder in (self.code, self.box, self.data, self.claude, self.tmp / "bin"):
            folder.mkdir(parents=True)
        # What the bot would ask of this machine, or of the internet.
        for name in ("npx", "tailscale", "systemctl", "systemd-run", "gh", "ccusage"):
            (self.tmp / "bin" / name).write_text("#!/bin/sh\nexit 1\n")
            (self.tmp / "bin" / name).chmod(0o755)
        for part in ("bot", "scripts", "pyproject.toml"):
            subprocess.run(["cp", "-rp", str(code / part), str(self.code)], check=True)
        # The stand-in may be newer than the code it tries.
        for name in ("_scripted_discord.py", "_bootstrap.py"):
            shutil.copy(ROOT / "scripts" / name, self.code / "scripts" / name)
        self.repo = self.tmp / REPO
        self.repo.mkdir()
        for args in (["init", "-q", "-b", "master"], ["commit", "-q", "--allow-empty", "-m", "first"]):
            subprocess.run(["git", *args], cwd=self.repo, check=True, env=self._env())
        (self.claude / ".credentials.json").write_text(json.dumps({"claudeAiOauth": {
            "accessToken": "invented", "refreshToken": "invented", "expiresAt": 4 * 10 ** 12}}))
        cli = self.box / "claude"
        cli.write_text(_fake_cli(self.box))
        cli.chmod(0o755)
        (self.code / ".env").write_text("".join(f"{k}={v}\n" for k, v in {
            "DISCORD_BOT_TOKEN": TOKEN, "DISCORD_GUILD_ID": GUILD, "DISCORD_CATEGORY_ID": CATEGORY,
            "DISCORD_LOBBY_CHANNEL_ID": LOBBY, "DISCORD_USER_ID": OWNER, "DATA_DIR": self.data,
            "CLAUDE_BINARY": cli, "CLAUDE_CONFIG_DIR": self.claude,
            "CLAUDE_ACCOUNTS": self.claude, "APP_HOST": "127.0.0.1",
            "APP_PORT": self.port, "SESSION_SCOPES_ENABLED": "0", "MEM_ADMISSION_ENABLED": "0",
            "QUIET_HOURS": "off", "AUTO_UPDATE_ENABLED": "0", "OOMD_AWARE_ENABLED": "0", **env}.items()))
        self._pair()
        self._state()

    def _env(self) -> dict[str, str]:
        keep = {k: os.environ[k] for k in ("PATH", "LANG", "LC_ALL", "TERM") if k in os.environ}
        who = {f"GIT_{w}_{k}": v for w in ("AUTHOR", "COMMITTER")
               for k, v in (("NAME", "t"), ("EMAIL", "t@example.invalid"))}
        keep["PATH"] = f"{self.tmp / 'bin'}:{keep['PATH']}"
        return {**keep, **who, "HOME": str(self.tmp / "home"), "XDG_RUNTIME_DIR": str(self.tmp / "home"),
                "PYTHONPATH": str(self.code), "SCRIPTED_DATA": str(self.data),
                "GIT_CONFIG_GLOBAL": "/dev/null", "SCRIPTED_DISCORD": str(self.discord.port),
                "SCRIPTED_SEAMS": json.dumps(self.seams)}

    def _pair(self) -> None:
        sys.path.insert(0, str(ROOT))
        from bot.app_server.access import Access
        access = Access(self.data / "app_devices.json")
        paired = access.redeem(access.new_code(), "phone")
        self.token = paired.token

    def _state(self) -> None:
        make = (
            "from bot.store.state import StateStore\nfrom bot import config\n"
            "from bot.discord.forums import ForumProject, ThreadInfo\n"
            "store = StateStore(state_file=config.STATE_FILE, results_dir=config.RESULTS_DIR)\n"
            f"store.add_repo({REPO!r}, {str(self.repo)!r})\n"
            f"p = ForumProject(repo_name={REPO!r}, forum_channel_id={FORUM!r})\n"
            f"p.control_thread_id, p.archive_thread_id = {CONTROL!r}, {ARCHIVE!r}\n"
            f"for t, n in (({A!r}, 'First'), ({B!r}, 'Second'), ({C!r}, 'Third')):\n"
            "    p.threads[t] = ThreadInfo(thread_id=t, origin='bot', topic=n, _title_generated=True)\n"
            f"store.set_platform_state('discord', {{'forum_projects': {{{REPO!r}: p.to_dict()}}}})\n"
            "store.save(wait=True)\n")
        subprocess.run([sys.executable, "-P", "-c", make], cwd=self.code, env=self._env(), check=True)

    # On and off

    def start(self) -> Machine:
        """Starts the process, and waits for nothing."""
        self._out = open(self.log, "a")
        self.started = time.monotonic()
        self.proc = subprocess.Popen(
            [sys.executable, str(self.code / "scripts/_scripted_discord.py"), "--bot"],
            cwd=self.code, env=self._env(), stdout=self._out, stderr=self._out, stdin=subprocess.DEVNULL)
        return self

    async def stop(self, how: signal.Signals = signal.SIGTERM, secs: float = 60) -> float:
        """Ends this very process. Gives how long that took."""
        at = time.monotonic()
        if self.proc is not None and self.proc.poll() is None:
            self.proc.send_signal(how)
            await asyncio.to_thread(self.proc.wait, secs)
        return time.monotonic() - at

    async def close(self) -> None:
        with contextlib.suppress(subprocess.TimeoutExpired):
            await self.stop()
        if self.proc is not None and self.proc.poll() is None:
            self.proc.kill()
            self.proc.wait(10)
        for pid in {r["pid"] for r in self.journal("start")} - {r["pid"] for r in self.journal("end")}:
            with contextlib.suppress(OSError, ValueError):
                # Only when it is still our own stand-in.
                if str(self.box) in Path(f"/proc/{pid}/cmdline").read_text():
                    os.kill(pid, signal.SIGKILL)
        if not os.environ.get("KEEP"):
            shutil.rmtree(self.tmp, ignore_errors=True)

    # The app

    async def ask(self, path: str, body: dict | None = None, *, form=None, secs: float = 20):  # noqa: ANN001,ANN201
        """(status, answer) of the own app's server, (0, None) when nobody answers."""
        head = {"Authorization": f"Bearer {self.token}", "Origin": f"http://127.0.0.1:{self.port}"}
        try:
            async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=secs)) as http:
                how = {"json": body} if body is not None else ({"data": form} if form is not None else {})
                method = "GET" if not how else "POST"
                async with http.request(method, f"http://127.0.0.1:{self.port}{path}",
                                        headers=head, **how) as got:
                    raw = await got.read()
                    return got.status, (json.loads(raw) if raw[:1] in b"{[" and raw else raw)
        except (aiohttp.ClientError, TimeoutError, OSError):
            return 0, None

    async def say(self, thread: str, text: str) -> tuple[int, dict | None, str]:
        sid = str(uuid.uuid4())
        status, got = await self.ask(f"/api/v1/threads/{thread}/messages", {"id": sid, "text": text})
        return status, got, sid

    def cli(self, *runs: list) -> None:
        """What the next runs do, in the order they start."""
        with open(self.box / "todo", "a") as f:
            f.writelines(json.dumps(run) + "\n" for run in runs)

    def open_gate(self) -> None:
        (self.box / "gate").touch()

    def journal(self, event: str = "start") -> list[dict]:
        path = self.box / "journal"
        lines = path.read_text().splitlines() if path.exists() else []
        return [e for e in map(json.loads, lines) if e["event"] == event]

    async def inside(self, body: str, secs: float = 30):  # noqa: ANN201
        """What `async def look(bot): <body>` gives in the bot's own process, as JSON."""
        lines = "\n".join("    " + line for line in body.strip("\n").splitlines())
        ask, answer = self.box / "look", self.box / "looked"
        answer.unlink(missing_ok=True)
        (self.box / "look.new").write_text(f"async def look(bot):\n{lines}\n")
        (self.box / "look.new").replace(ask)
        assert await until(answer.exists, secs), "the bot's process gave no answer"
        got = json.loads(answer.read_text())
        assert "fault" not in got, got
        return got["gives"]

    def log_text(self) -> str:
        """What the process printed, which has every log line."""
        return self.log.read_text(errors="replace") if self.log.exists() else ""

    def memory(self) -> dict:
        return json.loads((self.data / "state.json").read_text())


async def until(what, secs: float = 20, every: float = 0.05):  # noqa: ANN001,ANN201
    """What *what* gives once it is true, or its last answer when the time is up."""
    end = time.monotonic() + secs
    while True:
        got = what()
        if asyncio.iscoroutine(got):
            got = await got
        if got or time.monotonic() > end:
            return got
        await asyncio.sleep(every)


# --- The bot's own process ---

def _stay_here() -> None:
    """Nothing in this process reaches anything but this machine."""
    near = ("127.0.0.1", "localhost", "::1", "", None)

    def look(event: str, args: tuple) -> None:
        if event == "socket.connect" and isinstance(args[1], tuple) and args[1][0] not in near:
            raise ConnectionRefusedError("not in a test")
        if event == "socket.getaddrinfo" and args[0] not in near:
            raise socket.gaierror("not in a test")

    sys.addaudithook(look)


def _let_it_look(box: Path) -> None:
    """Runs what `Machine.inside` asks on the bot's own loop, from the moment there
    is a bot object."""
    import threading

    from bot.discord import bot as module
    first = module.ClaudeBot.__init__

    def made(self, *args, **kwargs) -> None:  # noqa: ANN001,ANN002,ANN003
        first(self, *args, **kwargs)
        loop = asyncio.get_running_loop()

        async def run(code: str) -> object:
            names: dict = {}
            exec(compile(code, "look", "exec"), names)
            return await names["look"](self)

        def watch() -> None:
            while loop.is_running():
                time.sleep(0.03)
                if not (box / "look").exists():
                    continue
                code = (box / "look").read_text()
                (box / "look").unlink()
                try:
                    answer = {"gives": asyncio.run_coroutine_threadsafe(run(code), loop).result(60)}
                except Exception as exc:
                    answer = {"fault": f"{type(exc).__name__}: {exc}"}
                (box / "looked.new").write_text(json.dumps(answer))
                (box / "looked.new").replace(box / "looked")

        threading.Thread(target=watch, daemon=True).start()

    module.ClaudeBot.__init__ = made


def _be_the_bot() -> None:
    port = int(os.environ["SCRIPTED_DISCORD"])
    data = Path(os.environ["SCRIPTED_DATA"]).resolve()
    here = Path(__file__).resolve().parents[1]
    if data.parent != here.parent or (here / ".git").exists():
        sys.exit("This is not a scratch copy.")
    _stay_here()
    import yarl
    from discord import gateway, http

    http.Route.BASE = f"http://127.0.0.1:{port}/api/v10"
    gateway.DiscordWebSocket.DEFAULT_GATEWAY = yarl.URL(f"ws://127.0.0.1:{port}/gateway-socket/")
    from bot import config
    if config.DISCORD_BOT_TOKEN != TOKEN or config.DATA_DIR.resolve() != data:
        sys.exit("These are not the settings of a test.")
    import importlib
    for name, value in json.loads(os.environ.get("SCRIPTED_SEAMS") or "{}").items():
        module, _, attr = name.rpartition(".")
        # An older version that is tried does not have every clock.
        with contextlib.suppress(ImportError):
            if hasattr(importlib.import_module(module), attr):
                setattr(importlib.import_module(module), attr, value)
    _let_it_look(data.parent / "box")
    from bot.__main__ import main
    sys.argv = ["bot"]
    main()


if __name__ == "__main__":
    if sys.argv[1:] == ["--bot"]:
        _be_the_bot()
    else:
        sys.exit(__doc__)
