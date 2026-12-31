"""An invented Discord for the harnesses around the older messages: threads of
every kind in Discord's own JSON, and a server that answers like the real one.

Every name, word and id is invented. Used by ``test_older_copy.py`` and
``test_event_log.py``.
"""

from __future__ import annotations

import json
import threading
import time
from collections.abc import Callable
from contextlib import closing
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlsplit

import discord

ME, OWNER, FRIEND, OTHER_BOT = (900000000000000000 + n for n in range(1, 5))
FIRST_THREAD = 900000000000000100
TOKEN = "an-invented-token-that-opens-nothing"
_NAMES = {ME: "Almanac", OWNER: "Robin", FRIEND: "Sam", OTHER_BOT: "Weather"}
_CDN = "https://cdn.discordapp.com/attachments/1/2"


def id_after(thread: int, seconds: float, n: int = 0) -> int:
    """A message id from so long after the thread was made."""
    return ((thread >> 22) + int(seconds * 1000) << 22) + n


def raw(id_: int, by: int, content: str = "", **more: Any) -> dict:
    """One message as Discord's API gives it."""
    at = discord.utils.snowflake_time(id_).isoformat()
    return {
        "id": str(id_), "type": 0, "content": content, "channel_id": "1", "timestamp": at, "edited_timestamp": None,
        "author": {"id": str(by), "username": _NAMES[by].lower(), "global_name": _NAMES[by], "discriminator": "0",
                   "avatar": None, "bot": by in (ME, OTHER_BOT)},
        "attachments": [], "embeds": [], "components": [], "mentions": [], "mention_roles": [],
        "mention_everyone": False, "pinned": False, "tts": False, "flags": 0,
    } | more


def attachment(name: str, size: int = 1000, **more: Any) -> dict:
    return {"id": "900000000000000050", "filename": name, "size": size, "url": f"{_CDN}/{name}?ex=1&hm=2",
            "proxy_url": f"{_CDN}/{name}"} | more


def button(custom_id: str, label: str) -> list[dict]:
    return [{"type": 1, "id": 1, "components": [{"type": 2, "id": 2, "style": 2, "custom_id": custom_id, "label": label}]}]


def status(text: str = "Reading the tables") -> dict:
    return {"type": "rich", "description": text, "color": discord.Color.blurple().value}


class Talk:
    """A thread that is being written, a message every ten seconds."""

    def __init__(self, thread: int) -> None:
        self.thread, self.messages = thread, []

    def add(self, by: int, content: str = "", *, after: float | None = None, **more: Any) -> dict:
        n = len(self.messages) + 1
        self.messages.append(raw(id_after(self.thread, 10 * n if after is None else after, n), by, content, **more))
        return self.messages[-1]

    def fill(self, count: int) -> Talk:
        """Up to so many messages, in turns."""
        while len(self.messages) < count:
            n = len(self.messages)
            self.add(OWNER if n % 2 else FRIEND, f"The tide of day {n} comes at {n % 24}:00.")
        return self

    def answer(self, pieces: int, *, facts: str = "") -> Talk:
        """The card of a run, and its answer in so many messages."""
        self.add(ME, embeds=[status()])
        for n in range(pieces):
            last = n == pieces - 1
            self.add(ME, f"Part {n}. " + ("The end." if last else "tide " * 390) + (f"\n{facts}" if last and facts else ""),
                     components=button(f"branch:q-{n}", "Branch") if last and not facts else [])
        return self


def as_discord(messages: list[dict], thread: int) -> list[discord.Message]:
    """discord.py's own objects, with no login. By one private name of its."""
    client = discord.Client(intents=discord.Intents.none())
    channel = client.get_partial_messageable(thread)
    return [discord.Message(state=client._connection, channel=channel, data=m) for m in messages]


def kinds(facts: str) -> dict[str, list[dict]]:
    """Threads of every kind, by what is special about them. ``facts``: the grey
    line under an answer."""
    names = ("empty", "one", "100", "101", "250", "cards only", "across 50", "across 100", "mixed", "labels")
    talks = {name: Talk(FIRST_THREAD + (n << 30)) for n, name in enumerate(names)}
    talks["one"].fill(1)
    talks["100"].fill(100)
    talks["101"].fill(101)
    talks["250"].fill(250)
    for n in range(130):
        talks["cards only"].add(ME, embeds=[status(f"Step {n}")])
    # The newest page is the last 100, and shows the last 50: the answers lie across both.
    talks["across 50"].fill(57).answer(6, facts=facts).fill(110)
    talks["across 100"].fill(20).answer(5).fill(121)

    mixed = talks["mixed"]
    mixed.add(OWNER, f"<@{FRIEND}> look at <#{FIRST_THREAD}>", mentions=[{"id": str(FRIEND), "username": "sam", "global_name": "Sam"}])
    mixed.add(FRIEND, "The quay", attachments=[attachment("quay.png", width=800, height=600), attachment("tides.csv")])
    mixed.add(ME, "", attachments=[attachment("moon.jpg", width=10, height=20)])
    mixed.add(OWNER, "https://almanac.example/tides", embeds=[
        {"type": "link", "title": "Tides", "description": "A page about tides", "url": "https://almanac.example/tides"}])
    mixed.add(OWNER, "tides and moon", type=4)    # the thread's name was changed
    mixed.add(FRIEND, "Yes.", type=19, message_reference={"type": 0, "message_id": mixed.messages[0]["id"], "channel_id": "1"})
    mixed.add(OWNER, "", message_reference={"type": 1, "message_id": "5", "channel_id": "6"}, message_snapshots=[
        {"message": {"type": 0, "content": "The harbour is closed.", "embeds": [], "timestamp": mixed.messages[0]["timestamp"],
                     "edited_timestamp": None, "flags": 0, "mentions": [], "mention_roles": [], "components": [],
                     "attachments": [attachment("notice.pdf")]}}])
    mixed.add(OTHER_BOT, "Rain at noon.", webhook_id="900000000000000077")
    mixed.add(OWNER, "", sticker_items=[{"id": "7", "name": "Wave", "format_type": 1}])
    mixed.add(OWNER, "", attachments=[attachment("voice-message.ogg", duration_secs=3.5, content_type="audio/ogg", waveform="AA==")], flags=8192)
    mixed.add(ME, embeds=[{"type": "rich", "title": "Session", "color": 0, "description": "The tides are in.",
                           "author": {"name": "Almanac"}, "footer": {"text": "page 1"},
                           "image": {"url": f"{_CDN}/chart.png?ex=1", "width": 640, "height": 480},
                           "fields": [{"name": "Duration", "value": "1m", "inline": True}, {"name": "Next", "value": "The moon", "inline": False}]}])
    mixed.add(ME, "Sent from the app: go on.")
    mixed.add(ME, "🌊 Done, ✅ and é.", edited_timestamp="2026-05-01T10:00:00+00:00")
    mixed.answer(1, facts=facts).answer(3, facts=facts)

    hash_, key = "0x" + "ab12" * 16, "0x" + "cd34" * 16
    labels = talks["labels"]
    labels.add(ME, embeds=[{"type": "rich", "title": "Paid", "description": "It went out.", "fields": [
        {"name": "Tx hash", "value": hash_, "inline": False}, {"name": "private key", "value": key, "inline": False}]}])
    labels.add(ME, embeds=[{"type": "rich", "title": "Tx hash", "description": hash_}])
    labels.add(ME, embeds=[{"type": "rich", "title": "Paid", "fields": [
        {"name": "tx", "value": hash_, "inline": True}, {"name": "secret", "value": key, "inline": True}]}])
    return {name: talk.messages for name, talk in talks.items()}


def thread_of(name: str) -> int:
    """The id of a thread out of ``kinds``."""
    names = ("empty", "one", "100", "101", "250", "cards only", "across 50", "across 100", "mixed", "labels")
    return FIRST_THREAD + (names.index(name) << 30)


# --- The server ---


class Discord:
    """Answers the two reads there are over HTTP, on this machine only.

    ``fault(path, count)`` may give another answer for a request: a status with a
    body, and headers if it has any, or "cut" for a connection that breaks. ``asked`` is everything that came in.
    """

    def __init__(self, threads: dict[int, list[dict]]) -> None:
        self.threads = threads
        self.asked: list[tuple[str, str]] = []
        self.at: list[float] = []
        self.fault: Callable[[str, int], tuple | str | None] = lambda path, count: None
        self.gone: set[int] = set()
        self.closed: set[int] = set()
        self.me = ME
        self.delay = 0.0
        outer = self

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, *_args: object) -> None:
                pass

            def answer(self) -> None:
                outer._answer(self)

            do_GET = do_POST = do_PUT = do_PATCH = do_DELETE = answer

        self._server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self._server.daemon_threads = True
        self.port = self._server.server_address[1]
        threading.Thread(target=self._server.serve_forever, args=(0.02,), daemon=True).start()

    def stop(self) -> None:
        self._server.shutdown()
        self._server.server_close()

    def pages(self) -> list[str]:
        return [path for _, path in self.asked if "/messages" in path]

    def _answer(self, on: BaseHTTPRequestHandler) -> None:
        self.asked.append((on.command, on.path))
        self.at.append(time.monotonic())
        if self.delay:
            time.sleep(self.delay)
        found = self.fault(on.path, len(self.asked)) or self._found(on)
        if found == "cut":
            on.close_connection = True
            on.connection.close()
            return
        status_, body, *headers = found
        data = body if isinstance(body, bytes) else json.dumps(body).encode()
        on.send_response(status_)
        on.send_header("Content-Type", "application/json")
        on.send_header("Content-Length", str(len(data)))
        for name, value in dict(*headers).items():
            on.send_header(name, value)
        on.end_headers()
        on.wfile.write(data)

    def _found(self, on: BaseHTTPRequestHandler) -> tuple[int, Any]:
        if on.command != "GET":
            return 405, {"message": "405: Method Not Allowed"}
        if on.headers.get("Authorization") != f"Bot {TOKEN}":
            return 401, {"message": "401: Unauthorized"}
        url = urlsplit(on.path)
        parts = url.path.removeprefix("/api/v10/").split("/")
        if parts == ["users", "@me"]:
            return 200, {"id": str(self.me), "username": "almanac"}
        if len(parts) != 3 or parts[0] != "channels" or parts[2] != "messages":
            return 404, {"message": "404: Not Found"}
        thread = int(parts[1])
        if thread in self.closed:
            return 403, {"message": "Missing Access", "code": 50001}
        if thread in self.gone or thread not in self.threads:
            return 404, {"message": "Unknown Channel", "code": 10003}
        asked = parse_qs(url.query)
        before = int(asked.get("before", [str(2**63)])[0])
        limit = int(asked.get("limit", ["50"])[0])
        if not 1 <= limit <= 100:
            return 400, {"message": "Invalid Form Body"}
        return 200, [m for m in self.threads[thread] if int(m["id"]) < before][:-limit - 1:-1]


def forum_projects(threads: dict[int, str], repo: str = "almanac") -> dict:
    """``platform_state.discord.forum_projects`` with these threads and their titles."""
    return {repo: {"repo_name": repo, "forum_channel_id": "900000000000000090", "threads": {
        str(id_): {"thread_id": str(id_), "session_id": None, "origin": "bot", "topic": title} for id_, title in threads.items()}}}


def write_log(file: Path, events: list[tuple[int, float, list[int]]]) -> None:
    """An event log with these: thread, when, and the ids of its messages."""
    from bot.store import event_log
    with closing(event_log._open(file)) as db:
        db.executemany(
            event_log._INSERT, [(ts, str(thread), "inbound", "owner", "typed", str(ids[0]) if ids else None, None, "hello",
                                 json.dumps({"message_ids": [str(i) for i in ids]})) for thread, ts, ids in events])
