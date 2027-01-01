"""The HTTP side: who may ask, what is answered, and with which headers.

Every request passes the same three questions before anything else happens.
Does it come from this tailnet (or this machine), is it meant for this machine
by name, and, for anything but the app's own files and the pairing itself, does
it carry the token of a paired device. What sends something (a message, a tap, a
merge, a stop or another action, the answer to what is on hold, a setting, a new
session, a device to add or forget, an account to sign in, where to send this
device's pings, a test ping, the pairing) must also come from a page of this
server and be JSON, or a form for a message with voice or pictures in it. The one
exception is ``/share``, which changes nothing and reads nothing. And one address
has no login, because a frame can't send one: a page a session made, which goes by a
ticket that is good for one load (``pages.py``).
Tailscale's identity headers are never looked at: without ``tailscale serve`` in
front anybody can send them.

Errors are ``ErrorResponse`` in app/contract/api.ts. Only a 401 means "pair
again", so a refused address gets a 403. The path of a request, the code, the
token and what somebody wrote never reach a log.
"""

from __future__ import annotations

import asyncio
import gzip
import hashlib
import hmac
import json
import logging
import re
import secrets
from collections.abc import Awaitable, Callable, Iterable, Sequence
from dataclasses import asdict, dataclass, replace
from pathlib import Path, PurePosixPath
from typing import Any, Literal, TypeVar, get_args
from urllib.parse import urlsplit

from aiohttp import BodyPartReader, web
from aiohttp.http_exceptions import BadHttpMessage

from bot import config
from bot.app_server import live_page, pages
from bot.app_server.access import (
    PINGS, Access, AppProblem, DevicesFull, DevicesUnreadable, LastDevice, NotPaired, Offer, Paired, Push,
    TooManyTries, with_added,
)
from bot.app_server.bot_settings import AtTime, Every, NewSchedule, Once, ScheduleAction, Times, When
from bot.app_server.events import MAX_LIMIT, LogUnavailable
from bot.app_server.inbox import (
    ACTIONS, HELD, HOLD_CHOICES, NO_VOICE, SENT, AccountAction, Clip, File, Inbox, NewProject, NotSent, Picture, Remark, Remarks, Settings, Start, State, Stayed, ToClose,
)
from bot.app_server.model import BadCursor, World
from bot.app_server.offers import ITEM_ACTIONS
from bot.app_server.older import NotThere, Older, Unreachable
from bot.app_server.pictures import Gone, NotNow, Pictures, SentFiles
from bot.app_server.pings import Pings
from bot.app_server.push import BadAddress, NoKey, Pusher
from bot.app_server.search import BadPlace, Question, Search, Superseded
from bot.app_server.source import Source
from bot.app_server.tailnet import FUNNEL_HEADER, Whereabouts, may_connect, parse_address
from bot.app_server.thread_fold import stands
from bot.engine.images import MAX_IMAGE_BYTES
from bot.engine.schedules import DAYS
from bot.engine.usage_brake import MAX_RESERVE_PCT
from bot.fsutil import open_contained
from bot.pictures import TYPES, Kind, kind_of
from bot.platform.modes import MODEL_CLEAR_WORDS, VALID_EFFORTS, VALID_MODES, normalize_model
from bot.services.account_login import good_code
from bot.textutil import parse_iso_utc

log = logging.getLogger(__name__)
K = TypeVar("K", bound=str)
T = TypeVar("T")
# aiohttp puts pieces of a broken request in its messages, so it gets a logger
# that says nothing. What goes wrong in a handler is logged here, by type.
SILENT_LOG = logging.getLogger("bot.app_server.aiohttp")
SILENT_LOG.disabled = True

LIVE_PAGE_SCRIPT = config.CHECKOUT_ROOT / "scripts" / "live_page.py"

SHUTDOWN_SECS = 2.0
PAIR_BYTES = 4096
# More than anybody types. Only the first words of it count (``search_words.py``).
SEARCH_BYTES = 80_000
MANY_BYTES = 64 * 1024   # a list of sessions, or the text of a schedule
SCHEDULE_CHARS = 8_000
MOST_HOURS = 7 * 24       # between two runs
# A long message in a script that takes four bytes for each character, and JSON.
SAY_CHARS = 16_000
SAY_BYTES = 80_000
# Remarks on parts of an answer in one message, and how much of a part goes along.
# The app sends one character more than that, so that the bot can say it goes on.
REMARKS = 20
PIECE_CHARS = 600
READ_SECS = 10.0
# A message with voice or pictures, all of it together. The app keeps to the same
# limits (app/src/lib/clips.ts and pictures.ts), and waits longer than UPLOAD_SECS
# and inbox.HEAR_SECS together.
FORM_BYTES = 25_000_000
VOICE_CLIPS = 10
PICTURES = 10
PICTURE_BYTES = MAX_IMAGE_BYTES  # what the copy in Discord can hold
FILES = 10
APK_TYPE = "application/vnd.android.package-archive"
VOICE_KINDS = frozenset({"audio/webm", "audio/ogg", "audio/mp4"})
UPLOAD_SECS = 180.0
GZIP_FROM = 1024
DEFAULT_LIMIT = 100

HEADERS = {
    "Content-Security-Policy": (
        "default-src 'none'; script-src 'self'; connect-src 'self'; font-src 'self'; "
        "style-src 'self'; img-src 'self' data: blob:; media-src blob:; manifest-src 'self'; "
        "base-uri 'none'; form-action 'none'; frame-ancestors 'none'"
    ),
    "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "no-referrer",
}
# It never changes, so the phone may hold on to it for a day. Only for the device
# that asked: the next one has another token.
PICTURE_HEADERS = {
    "Cache-Control": "private, max-age=86400", "Vary": "Authorization", "Content-Disposition": "inline",
}
# The type is always one of these two and never what the file says it is, and it is
# never a page to show: a transcript or a drawing the bot sent can hold whatever a session
# read. Kept by nobody, because what is hidden in it can change.
SENT_TYPES = {"txt": "text/plain; charset=utf-8", "bin": "application/octet-stream"}
SENT_HEADERS = {"Cache-Control": "no-store", "Content-Disposition": "attachment"}
_TYPES = {
    ".html": "text/html; charset=utf-8", ".js": "text/javascript; charset=utf-8",
    ".css": "text/css; charset=utf-8", ".json": "application/json", ".svg": "image/svg+xml",
    ".woff2": "font/woff2", ".png": "image/png", ".ico": "image/x-icon",
    ".webmanifest": "application/manifest+json",
}
_PACKED = frozenset({".woff2", ".png", ".ico"})
_HASHED = re.compile(r"assets/[\w.-]+-[\w-]{8,}\.\w+")
# They change on every read, or with every event in any thread. An answer that
# is otherwise the same is not news.
_NOT_NEWS = ("generated_at", "latest_id", "next_after")

# The app makes one for every message, and sends it again with every retry.
_CLIENT_ID = re.compile(r"[A-Za-z0-9_-]{16,64}")
_CLOCK = re.compile(r"([01][0-9]|2[0-3]):[0-5][0-9]", re.ASCII)
_MOMENT = re.compile(r"2[0-9]{3}-[0-9]{2}-[0-9]{2}T([01][0-9]|2[0-3]):[0-5][0-9]", re.ASCII)
_NOT_SENT = {
    "not_found": (404, "The bot does not know this session."),
    "unavailable": (503, "The bot can't take messages right now. Try again in a moment."),
    "stale": (409, "That is out of date."),
    "similar": (409, "There is something like that already."),
    "bad_request": (400, "That is not something this session takes."),
}


class Refused(Exception):
    """Becomes an ``ErrorResponse``."""

    def __init__(self, status: int, code: str, message: str, retry_after: int | None = None) -> None:
        super().__init__(code)
        self.status, self.code, self.message, self.retry_after = status, code, message, retry_after


def _no(exc: NotSent) -> Refused:
    status, message = _NOT_SENT[exc.code]
    return Refused(status, exc.code, exc.message or message)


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


def _frame_source(request: web.Request) -> str:
    """For the policy of the app. Made of the parts of the Host header that were
    understood, and never of the header: it can have a policy of its own in it."""
    host = request.headers.get("Host", "")
    try:
        port = urlsplit(f"//{host}").port
    except ValueError:
        return "'none'"
    return pages.frame_source(_host_name(host), port)


def _who(request: web.Request) -> str:
    """The address that asks, and only for counting. Behind `tailscale serve`
    everybody comes from this machine, and the proxy says who it really is.
    A program on this machine can make that up, so it opens no door."""
    remote = parse_address(request.remote or "")
    if remote is not None and remote.is_loopback:
        remote = parse_address(request.headers.get("X-Forwarded-For", "")) or remote
    return str(remote)


def _from_the_app(request: web.Request) -> bool:
    """Whether the page that asks came from this server."""
    try:
        origin = urlsplit(request.headers.get("Origin", ""))
    except ValueError:
        return False
    return origin.scheme in ("http", "https") and origin.netloc.lower() == request.headers["Host"].lower()


def _check_sender(request: web.Request, content_type: str, otherwise: str) -> None:
    if request.content_type != content_type:
        raise Refused(415, "bad_request", otherwise)
    if not _from_the_app(request):
        raise Refused(403, "bad_request", "This works from the app itself only.")


async def _sent_json(request: web.Request, limit: int, *, too_long: str = "That is too long.") -> dict:
    """The body of a request that changes something.

    A browser sends JSON to another site only after asking, and nothing here
    answers that question. The Origin says the same once more.
    """
    _check_sender(request, "application/json", "Send JSON.")
    refused = Refused(413, "bad_request", too_long)
    if (request.content_length or 0) > limit:
        raise refused
    try:
        body = await asyncio.wait_for(request.read(), READ_SECS)
    except web.HTTPRequestEntityTooLarge:
        raise refused from None
    except TimeoutError:
        raise Refused(400, "bad_request", "The message did not arrive in time.") from None
    if len(body) > limit:
        raise refused
    return _json_object(body)


def _client_id(asked: dict) -> str:
    """The app's own id of a tap: with the same one it is done once."""
    client_id = asked.get("id")
    if not (isinstance(client_id, str) and _CLIENT_ID.fullmatch(client_id)):
        raise Refused(400, "bad_request", "Send an id.")
    return client_id


def _moment(once: Any) -> str:
    """On the owner's clock. Whether it is still to come is for the inbox to say."""
    if isinstance(once, str) and _MOMENT.fullmatch(once) and parse_iso_utc(once):
        return once
    raise Refused(400, "bad_request", "Pick a day and a time.")


def _when(asked: Any) -> When:
    """One of the three ways a schedule can be made here, and only that."""
    match asked:
        case {"at": str(at), "days": list(days), **rest} if not rest and _CLOCK.fullmatch(at):
            if len({*map(str, days)}) == len(days) and all(day in DAYS for day in days):
                # Every one of them is every day, and that is written one way.
                return AtTime(at, () if len(days) == len(DAYS) else tuple(d for d in DAYS if d in days))
        case {"every_secs": int(secs), **rest} if not rest and not isinstance(secs, bool):
            if secs % 3600 == 0 and 1 <= secs // 3600 <= MOST_HOURS:
                return Every(secs)
        case {"once": once, **rest} if not rest:
            return Once(_moment(once))
    raise Refused(400, "bad_request", "Say when it has to run.")


def _json_object(body: bytes) -> dict:
    try:
        value = json.loads(body)
    except (ValueError, RecursionError):
        value = None
    if not isinstance(value, dict):
        raise Refused(400, "bad_request", _NO_JSON)
    return value


def _not_paired() -> Refused:
    return Refused(401, "unauthorized", "This device is not paired. Get a code on one that is, "
                                        "or with /app pair in Discord.")


_LONG_SCHEDULE = f"That is too long for a schedule, {SCHEDULE_CHARS:,} characters is the most."
_NO_REMARK = "Send remarks on the parts of one answer."
_PIECE_GONE = ("A part you made a remark on does not stand in that answer any more, so nothing was sent. "
               "Take that remark out, or make it again.")
_BEING_BUILT = "A newer version of the app is being built, so reload it in a few minutes."
_NO_LIST = "The list of paired devices can't be read, so nothing changed."
_TOO_LONG = f"That message is too long. {SAY_CHARS:,} characters is the most."
_NOTHING_IN_IT = "There is nothing in that message."
_TOO_MUCH = f"That is too much for one message, {FORM_BYTES // 1_000_000} MB is the most. Send it in parts."
_TOO_LARGE = f"One picture can be {PICTURE_BYTES // 1_000_000} MB at most."
_TOO_SLOW = "The message did not arrive in time."
_NO_FORM = "Send a form with a text, voice clips, pictures and files."
_NO_JSON = "Send a JSON object."


def _typed(text: str) -> str:
    # Half an emoji cannot be written to a file, and a NUL ends an argument.
    text = text.encode("utf-8", "replace").decode("utf-8").replace("\0", "").strip()
    if len(text) > SAY_CHARS:
        raise Refused(413, "bad_request", _TOO_LONG)
    return text


@dataclass(frozen=True)
class How:
    """What a message says about itself, next to what is in it."""
    interrupt: bool = False   # stop what the session does now
    suggested: str | None = None   # the suggested reply it was made from
    remarks: Remarks | None = None   # on parts of an answer, not yet compared with it


def _remarks(sent: Any) -> Remarks | None:
    if sent is None:
        return None
    answer, items = (sent.get("answer"), sent.get("items")) if isinstance(sent, dict) else (None, None)
    if type(answer) is not int or not 0 < answer < 2**63 or not isinstance(items, list) or not items:
        raise Refused(400, "bad_request", _NO_REMARK)
    if len(items) > REMARKS:
        raise Refused(413, "bad_request", f"{REMARKS} remarks is the most for one message.")
    read = []
    for one in items:
        piece, text, clip = ((one.get("piece"), one.get("text"), one.get("clip"))
                             if isinstance(one, dict) else (None, None, None))
        # Typed or said, and never both.
        said = type(clip) is int and clip >= 0 if text is None else clip is None and isinstance(text, str)
        if not (said and isinstance(piece, str) and piece.strip()):
            raise Refused(400, "bad_request", _NO_REMARK)
        if text is not None and not (text := _typed(text)):
            raise Refused(400, "bad_request", _NOTHING_IN_IT)
        read.append(Remark(piece, text or "", clip))
    clips = [one.clip for one in read if one.clip is not None]
    if len(set(clips)) != len(clips):
        raise Refused(400, "bad_request", _NO_REMARK)
    return Remarks(answer, tuple(read))


def _how(asked: dict) -> How:
    interrupt, suggested = asked.get("interrupt", False), asked.get("suggested")
    if not isinstance(interrupt, bool):
        raise Refused(400, "bad_request", "Say whether it interrupts with true or false.")
    if suggested is not None and not isinstance(suggested, str):
        raise Refused(400, "bad_request", "Name the suggested reply by its id.")
    return How(interrupt, suggested, _remarks(asked.get("remarks")))


async def _sent_text(request: web.Request, *, remarks: bool = False) -> tuple[dict, str]:
    """The body of a request that sends something the owner typed, and those words.
    Those can be missing where it may have ``remarks`` in it, and has."""
    asked = await _sent_json(request, SAY_BYTES, too_long=_TOO_LONG)
    text = asked.get("text")
    if not isinstance(text, str):
        raise Refused(400, "bad_request", "Send a text.")
    if not (text := _typed(text)) and not (remarks and asked.get("remarks")):
        raise Refused(400, "bad_request", _NOTHING_IN_IT)
    return asked, text


@dataclass(frozen=True)
class Opening:
    """What a new session is about and what it is set to: all but the words."""
    about: Literal["new", "page"] | tuple[str, str]   # or the card and the row
    settings: Settings


@dataclass(frozen=True)
class Form:
    """A message with more than words in it."""
    text: str
    clips: list[Clip]
    pictures: list[Picture]
    files: list[File]
    opening: Opening | None   # only of a new session
    how: How = How()


async def _sent_form(request: web.Request, *, opens: bool, hears: bool) -> Form:
    """The form of a message with voice, pictures or files: what was typed, if
    anything, then all of those in the order they were added. One that
    ``opens`` a session starts with what it is about, so a wrong one is refused
    before the rest is read, and so is a clip when the bot can't listen to it."""
    left, opening, how = FORM_BYTES, None, How()

    async def whole(part: BodyPartReader, limit: int, too_long: str) -> bytes:
        nonlocal left
        body = bytearray()
        while chunk := await part.read_chunk():
            left -= len(chunk)
            body += chunk
            if left < 0 or len(body) > limit:
                raise Refused(413, "bad_request", too_long if len(body) > limit else _TOO_MUCH)
        return bytes(body)

    text, clips, pictures, files = "", [], [], []
    try:
        async for part in await request.multipart():
            if not isinstance(part, BodyPartReader):
                raise Refused(400, "bad_request", _NO_FORM)
            kind = part.headers.get("Content-Type", "").partition(";")[0].strip().lower()
            if opens and opening is None:
                if part.name != "start":
                    raise Refused(400, "bad_request", _NO_FORM)
                opening = _opening(_json_object(await whole(part, PAIR_BYTES, _NO_FORM)))
            elif part.name == "how" and not (opens or text or clips or pictures or files):
                how = _how(_json_object(await whole(part, SAY_BYTES, _TOO_LONG)))
            elif part.name == "text" and not (text or clips or pictures or files):
                text = _typed((await whole(part, SAY_BYTES, _TOO_LONG)).decode("utf-8", "replace"))
            elif part.name == "picture":
                if len(pictures) == PICTURES:
                    raise Refused(413, "bad_request", f"{PICTURES} pictures is the most for one message.")
                data = await whole(part, PICTURE_BYTES, _TOO_LARGE)
                # Not the type or the name that came with it: both can say anything.
                if (sort := kind_of(data)) is None:
                    raise Refused(415, "bad_request", "The bot can't take this kind of picture.")
                pictures.append(Picture(data, sort))
            elif part.name == "file":
                if len(files) == FILES:
                    raise Refused(413, "bad_request", f"{FILES} files is the most for one message.")
                # What it is and whether that fits, the inbox finds out from the bytes.
                files.append(File(await whole(part, FORM_BYTES, _TOO_MUCH), part.filename or ""))
            elif part.name != "clip":
                raise Refused(400, "bad_request", _NO_FORM)
            elif not hears:
                raise NotSent("unavailable", NO_VOICE)
            elif kind not in VOICE_KINDS:
                raise Refused(415, "bad_request", "The bot can't listen to this kind of recording.")
            elif len(clips) == VOICE_CLIPS:
                raise Refused(413, "bad_request", f"{VOICE_CLIPS} voice clips is the most for one message.")
            else:
                clips.append(Clip(await whole(part, FORM_BYTES, _TOO_MUCH), kind))
    except ConnectionError:  # nobody reads this answer any more
        raise Refused(400, "bad_request", _TOO_SLOW) from None
    except (ValueError, AssertionError, BadHttpMessage, web.RequestPayloadError):
        raise Refused(400, "bad_request", _NO_FORM) from None
    if not (clips or pictures or files) or not all(clip.audio for clip in clips):
        raise Refused(400, "bad_request", _NOTHING_IN_IT)
    if how.remarks and any(one.clip is not None and one.clip >= len(clips) for one in how.remarks.items):
        raise Refused(400, "bad_request", _NO_REMARK)
    return Form(text, clips, pictures, files, opening, how)


def _opening(asked: dict) -> Opening:
    about = asked.get("about")
    if isinstance(about, dict):
        kind, card, row = about.get("kind"), about.get("card"), about.get("row")
        if kind in ("new", "page"):
            return Opening(kind, _settings(asked))
        if kind == "row" and isinstance(card, str) and isinstance(row, str):
            return Opening((card, row), _settings(asked))
    raise Refused(400, "bad_request", "Say what it is about.")


def _model(value: str) -> str | None:
    # A word that takes the pin off in /model would be a model here.
    return None if value in MODEL_CLEAR_WORDS else normalize_model(value)


# What each one can be set to. The lists are the bot's own.
_FITS: dict[str, Callable[[str], str | None]] = {
    "mode": lambda value: value if value in VALID_MODES else None,
    "effort": lambda value: value if value in VALID_EFFORTS else None,
    "model": _model,
}


def _settings(asked: dict) -> Settings:
    """The mode, effort and model that were sent. Null is back to the default."""
    chosen: dict[str, str | None] = {}
    for name, fits in _FITS.items():
        if name not in asked:
            continue
        value = asked[name]
        chosen[name] = fits(value) if isinstance(value, str) else None
        if chosen[name] is None and value is not None:
            raise Refused(400, "bad_request", f"The bot has no such {name}.")
    return chosen


def _until(asked: dict) -> float | None:
    until = asked.get("until", "")
    if until is not None and (isinstance(until, bool) or not isinstance(until, int | float)):
        raise Refused(400, "bad_request", "Send until when.")
    return until


def _stayed(stayed: Iterable[Stayed]) -> list[dict]:
    return [{"thread": s.thread_id, "title": s.title, "why": s.why} for s in stayed]


def _to_close(sent: Any) -> list[ToClose]:
    """The sessions of a request to close, each with what its Close was offered for."""
    asked = []
    for one in sent if isinstance(sent, list) else ():
        thread, target, confirmed = (
            (one.get("thread"), one.get("target"), one.get("confirmed", False)) if isinstance(one, dict)
            else (None, None, None))
        if not (isinstance(thread, str) and isinstance(target, str) and isinstance(confirmed, bool)):
            raise Refused(400, "bad_request", "Send the sessions to close.")
        asked.append(ToClose(thread, target, confirmed))
    if not asked:
        raise Refused(400, "bad_request", "Send the sessions to close.")
    return asked


def _live_page(world: World, repo: str) -> dict | None:
    path = world.repo_path(repo)
    return live_page.count(path) if path else None


async def _found(asked: Awaitable[tuple[bytes, K] | None], what: str) -> tuple[bytes, K]:
    """The bytes of one, or why there are none. ``what``: a picture or a file."""
    try:
        found = await asked
    except Gone:
        raise Refused(410, "not_found", f"The bot has no copy of this {what}, and the message does not have it any more.") from None
    except NotNow:
        raise Refused(503, "unavailable", f"The bot can't get this {what} right now. Try again in a moment.") from None
    if found is None:
        raise _nothing(what)
    return found


def _no_place() -> Refused:
    """The same for one that never was there, was taken away or is of another thread."""
    return Refused(404, "not_found", "That message is not there any more.")


def _nothing(what: str) -> Refused:
    return Refused(404, "not_found", f"There is no {what} here.")


async def _shown(asked: Awaitable[tuple[bytes, Kind] | None]) -> web.Response:
    data, kind = await _found(asked, "picture")
    return web.Response(body=data, headers={"Content-Type": TYPES[kind], **PICTURE_HEADERS})


def _whole(query: Any, name: str, *, low: int, high: int) -> int | None:
    raw = query.get(name)
    if raw is None:
        return None
    # Not int() alone: it also takes "1_0", signs and other scripts.
    if not (raw.isascii() and raw.isdigit() and len(raw) <= 19 and low <= int(raw) <= high):
        raise Refused(400, "bad_request", f"{name} is not a number in range.")
    return int(raw)


def _question(asked: dict) -> Question:
    typed, mine = asked.get("words"), asked.get("mine", False)
    project, thread, cursor = (asked.get(name) for name in ("project", "thread", "cursor"))
    if not isinstance(typed, str) or not isinstance(mine, bool):
        raise Refused(400, "bad_request", "Send the words to look for.")
    if any(value is not None and not isinstance(value, str) for value in (project, thread, cursor)):
        raise Refused(400, "bad_request", "That is not a question this server takes.")
    if thread is not None and not (thread.isascii() and thread.isdigit() and len(thread) <= 19):
        raise Refused(400, "bad_request", "That is not a session.")
    return Question(typed, project=project, mine=mine, thread=thread, cursor=cursor)


# --- The app's own files ---


class Files:
    """The build that ``current`` points at, and the Android app next to it.
    Nothing in either is private."""

    def __init__(self, app_dir: Path) -> None:
        self._dir = app_dir.resolve()
        self._cached: dict[Path, Answer] = {}
        # Written by scripts/shell_build.py.
        self.apk = self._dir / "shells" / "own-app.apk"

    def android(self) -> dict | None:
        """The Android app this machine hands out, or None. Runs in a worker."""
        try:
            about = json.loads((self.apk.parent / "own-app.json").read_text(encoding="utf-8"))
            return {"version": str(about["version"]), "bytes": self.apk.stat().st_size}
        except (OSError, ValueError, KeyError, TypeError):
            return None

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
    def __init__(self, access: Access, source: Source, inbox: Inbox, files: Files,
                 hosts: Callable[[], frozenset[str]], *, offer: Callable[[str], Awaitable[Offer]],
                 paired: Callable[[Paired], None],
                 forgotten: Callable[[], None] = lambda: None, push: Pusher | None = None,
                 pings: Pings | None = None, whereabouts: Whereabouts | None = None,
                 search: Search | None = None) -> None:
        self._access = access
        self._source = source
        self._inbox = inbox
        self._files = files
        self._hosts = hosts
        self._offer = offer     # a code for one more device, asked for by this one
        self._paired = paired   # told of each device that came in
        self._forgotten = forgotten     # and that some are out
        self._push = push       # None: this bot sends no pings
        self._pings = pings     # told what a device has seen, and that it wants no more
        self._whereabouts = whereabouts     # told where each device asks from
        self._search = search   # None: this bot can't look anything up
        # The form each device is uploading: its message's id, and the reading.
        self._uploads: dict[str, tuple[str, asyncio.Task]] = {}
        self._pictures = Pictures(source, inbox)
        self._sent_files = SentFiles(source, inbox)
        self._older = Older(source, inbox)

        self._tickets = pages.Tickets(lambda device: bool(access.id_of(device)))

    def stop(self) -> None:
        self._pictures.stop()
        self._sent_files.stop()
        self._tickets.drop()

    def make_app(self) -> web.Application:
        app = web.Application(middlewares=[self._guard], client_max_size=SAY_BYTES, logger=SILENT_LOG)
        app.on_response_prepare.append(self._add_headers)
        for path, handler in {
            "/api/v1/home": self.home,
            "/api/v1/repos/{name}": self.repo,
            "/api/v1/repos/{name}/archive": self.archive,
            "/api/v1/repos/{name}/latest": self.latest,
            "/api/v1/repos/{name}/live": self.live_page,
            "/api/v1/repos/{name}/live/{card}/{row}": self.live_row,
            "/api/v1/threads/{id}": self.thread,
            "/api/v1/threads/{id}/older": self.older,
            "/api/v1/threads/{id}/older/{message}/{at}": self.older_picture,
            "/api/v1/threads/{id}/family": self.family,
            "/api/v1/threads/{id}/events/{event}/pictures/{at}": self.picture,
            "/api/v1/threads/{id}/events/{event}/files/{at}": self.sent_file,
            "/api/v1/sends/{id}": self.send_state,
            "/api/v1/devices": self.devices,
            "/api/v1/accounts": self.accounts,
            "/api/v1/settings": self.settings,
            "/api/v1/projects/folders": self.project_folders,
            "/api/v1/push": self.push_key,
        }.items():
            app.router.add_get(path, handler, allow_head=False)
        app.router.add_post("/api/v1/pair", self.pair)
        app.router.add_post("/api/v1/repos/{name}/sessions", self.start)
        app.router.add_post("/api/v1/repos/{name}/sessions/{send}/voice", self.start_with)
        app.router.add_post("/api/v1/threads/{id}/messages", self.say)
        app.router.add_post("/api/v1/threads/{id}/voice/{send}", self.say_with)
        app.router.add_post("/api/v1/threads/{id}/waiting/{message}", self.change)
        app.router.add_post("/api/v1/threads/{id}/choice", self.pick)
        app.router.add_post("/api/v1/threads/{id}/action", self.act)
        app.router.add_post("/api/v1/sessions/close", self.close)
        app.router.add_post("/api/v1/sessions/close/undo", self.undo_close)
        app.router.add_post("/api/v1/sessions/snooze", self.put_off)
        app.router.add_post("/api/v1/items/action", self.item)
        app.router.add_post("/api/v1/sends/{id}/answer", self.answer)
        app.router.add_post("/api/v1/threads/{id}/snooze", self.snooze)
        app.router.add_post("/api/v1/threads/{id}/settings", self.change_settings)
        app.router.add_post("/api/v1/threads/{id}/pin", self.pin)
        app.router.add_post("/api/v1/threads/{id}/name", self.rename)
        app.router.add_post("/api/v1/devices", self.add_device)
        app.router.add_post("/api/v1/devices/{id}/forget", self.forget_device)
        app.router.add_post("/api/v1/accounts/{id}/action", self.on_account)
        app.router.add_post("/api/v1/sign-in/{id}/code", self.sign_in_code)
        app.router.add_post("/api/v1/sign-in/{id}/stop", self.stop_sign_in)
        app.router.add_post("/api/v1/settings/restart", self.restart)
        app.router.add_post("/api/v1/settings/quiet", self.set_quiet)
        app.router.add_post("/api/v1/settings/brake", self.set_brake)
        app.router.add_post("/api/v1/settings/schedules", self.add_schedule)
        app.router.add_post("/api/v1/settings/schedules/{id}", self.on_schedule)
        app.router.add_post("/api/v1/projects", self.add_project)
        app.router.add_post("/api/v1/repos/{name}/settings", self.set_project)
        # In a body and not in an address: those are kept in more places.
        app.router.add_post("/api/v1/search", self.search)
        app.router.add_post("/api/v1/push", self.set_push)
        app.router.add_post("/api/v1/push/off", self.end_push)
        app.router.add_post("/api/v1/push/test", self.test_push)
        app.router.add_post("/api/v1/threads/{id}/events/{event}/pages/{at}/ticket", self.page_ticket)
        app.router.add_post("/share", self.shared)
        app.router.add_get("/page/{ticket}", self.made_page, allow_head=False)
        app.router.add_get("/shells/own-app.apk", self.apk, allow_head=False)
        app.router.add_get("/{file:(?!api/).*}", self.file, allow_head=False)
        return app

    @staticmethod
    async def _add_headers(request: web.Request, response: web.StreamResponse) -> None:
        if isinstance(response, pages.PageAnswer):
            response.headers.update(response.policy)
        else:
            response.headers.update(HEADERS)
            response.headers["Content-Security-Policy"] += f"; frame-src {_frame_source(request)}"
        response.headers.pop("Server", None)

    @web.middleware
    async def _guard(
        self, request: web.Request, handler: Callable[[web.Request], Awaitable[web.StreamResponse]],
    ) -> web.StreamResponse:
        try:
            if not may_connect(request.remote or ""):
                raise Refused(403, "bad_request", "This address is not on the tailnet.")
            if FUNNEL_HEADER in request.headers:
                raise Refused(403, "bad_request", "The app is not for the public internet.")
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
        device = self._access.check(token.strip()) if kind.lower() == "bearer" else None
        if device is None:
            raise _not_paired()
        request["device"] = device
        if self._whereabouts is not None:
            self._whereabouts.came_from(device, _who(request))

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

    def _takes(self) -> dict:
        """What can go with a message here."""
        return {"voice": self._inbox.hears,
                "files": [{"name": k.name, "endings": list(k.endings), "most": k.most}
                          for k in self._inbox.file_kinds]}

    async def home(self, request: web.Request) -> web.Response:
        return await self._ask(request, lambda world: world.home() | self._takes())

    async def repo(self, request: web.Request) -> web.Response:
        name = request.match_info["name"]

        def question(world: World) -> dict | None:
            found = world.repo(name)
            return found and found | {"live_page": _live_page(world, name)} | self._takes()

        return await self._ask(request, question)

    async def latest(self, request: web.Request) -> web.Response:
        name = request.match_info["name"]
        return await self._ask(request, lambda world: world.latest(name))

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
        after, before, around = (_whole(query, n, low=0, high=2**63 - 1) for n in ("after", "before", "around"))
        if sum(place is not None for place in (after, before, around)) > 1:
            raise Refused(400, "bad_request", "Ask for one of after, before and around.")
        # Not on the screen, or a piece of the thread away from its end.
        apart = around is not None or query.get("apart") == "1"
        limit = _whole(query, "limit", low=1, high=MAX_LIMIT) or DEFAULT_LIMIT
        at = 0.0

        def question(world: World) -> dict | None:
            nonlocal at
            at = world.now
            if not world.has_thread(tid):
                return None
            if not world.log_on:
                raise LogUnavailable("the log is off")
            events = self._source.events
            if around is not None:
                with events.connection() as conn:
                    if not stands(conn, tid, around):
                        raise NotThere
            page = events.page(tid, after=after, before=before, around=around, apart=apart, limit=limit)
            found = world.thread(tid, page) | {"live_page": _live_page(world, world.repo_of(tid)) is not None} | self._takes()
            if apart:
                found["later"] = page.later
            if around is not None:
                found["around"] = around
            if not page.has_earlier and found["log_started_at"] is not None:
                found["older_here"] = self._older.here(tid)
            return found

        try:
            answer = await self._ask(request, question)
        except NotThere:
            raise _no_place() from None
        # Only who looks at the end of it has seen what is new.
        if self._pings is not None and before is None and after is None and not apart:
            self._pings.seen(request["device"], tid, at)
        return answer

    async def search(self, request: web.Request) -> web.Response:
        """What was said with these words in it. Changes nothing, and what somebody
        looks for goes into no log line."""
        asked = _question(await _sent_json(request, SEARCH_BYTES))
        if self._search is None:
            raise Refused(503, "unavailable", "This bot can't search.")
        world = await self._source.ask(lambda world: world, usage=False)
        try:
            found = await self._search.ask(request["device"], asked, world)
        except Superseded:
            raise Refused(409, "stale", "Something newer was asked.") from None
        except BadPlace:
            raise Refused(400, "bad_request", "That is not a place in the list.") from None
        return _respond(request, _json_answer(found, ""))

    async def picture(self, request: web.Request) -> web.Response:
        """One picture, by its place in the conversation and never by a name."""
        return await _shown(self._pictures.get(*await self._place(request, "picture")))

    async def sent_file(self, request: web.Request) -> web.Response:
        """One file the bot sent, by its place like a picture. To keep and not to show."""
        data, kind = await _found(self._sent_files.get(*await self._place(request, "file")), "file")
        return web.Response(body=data, headers={"Content-Type": SENT_TYPES[kind], **SENT_HEADERS})

    async def page_ticket(self, request: web.Request) -> web.Response:
        """The address of a page a session made, good for one load. Here and not at
        that address is where somebody hears that there is no page any more."""
        await _sent_json(request, PAIR_BYTES)
        tid, event, at = await self._place(request, "page")
        ref = await self._source.run(self._source.events.page_made, tid, event, at)
        if ref is None:
            raise _nothing("page")
        found = await self._source.run(self._source.files.read, ref.ids[0])
        if found is None or found[1] != "page":
            raise Refused(404, "not_found", "The bot does not have this page any more.")
        # What loads the page is asked again there: this is only for the words.
        inside = pages.keeps_in(request.headers.get("User-Agent", ""))
        try:
            ticket = self._tickets.give(found[0], scripts=ref.scripts, device=request["device"], who=_who(request))
        except pages.TooManyOpen:
            raise Refused(429, "rate_limited", "Too many pages are being opened. Try again in a minute.", 60) from None
        return web.json_response(
            {"address": f"/page/{ticket}", "scripts": "session" if not ref.scripts else "on" if inside else "browser"},
            headers={"Cache-Control": "no-store"})

    async def made_page(self, request: web.Request) -> web.Response:
        """What a session made, in the app's frame and nowhere else."""
        # Before anything else, so that it is used up however this ends.
        ticket = self._tickets.take(request.match_info["ticket"], _who(request))
        if request.headers.get("Sec-Fetch-Dest") != "iframe":
            return web.Response(status=404, text="This page can only be opened in the app.",
                                headers={"Cache-Control": "no-store"})
        # One that is used or too old gets a page too, a fixed one, because the app can't see
        # what became of its frame.
        return pages.PageAnswer(
            ticket.html if ticket else pages.TOO_LATE, scripts=bool(ticket and ticket.scripts),
            inside=pages.keeps_in(request.headers.get("User-Agent", "")), status=200 if ticket else 404)

    async def _place(self, request: web.Request, what: str) -> tuple[str, int, int]:
        """The thread, the event and the place in it, of a thread the app knows."""
        tid, place = request.match_info["id"], request.match_info
        event = _whole(place, "event", low=1, high=2**63 - 1)
        at = _whole(place, "at", low=0, high=999)
        if not await self._source.ask(lambda world: world.has_thread(tid)):
            raise _nothing(what)
        return tid, event, at

    async def older(self, request: web.Request) -> web.Response:
        """A page of what was said before the log, from the bot's copy or from Discord."""
        tid = request.match_info["id"]
        before, after, around = (_whole(request.query, n, low=1, high=2**63 - 1) for n in ("before", "after", "around"))
        if sum(place is not None for place in (after, before, around)) > 1:
            raise Refused(400, "bad_request", "Ask for one of after, before and around.")
        if not await self._source.ask(lambda world: world.has_thread(tid)):
            raise Refused(404, "not_found", "The bot does not know this one.")
        try:
            if around is not None:
                page = await self._older.around(tid, around)
            elif after is not None:
                page = await self._older.after(tid, after)
            else:
                page = await self._older.page(tid, before)
        except NotThere:
            raise _no_place() from None
        except NotSent as exc:
            raise _no(exc) from None
        except Unreachable:
            raise Refused(503, "unavailable", "The bot can't read the older messages right now. Try again in a moment.") from None
        return _respond(request, await self._source.run(_json_answer, page, request.headers.get("If-None-Match", "")))

    async def older_picture(self, request: web.Request) -> web.Response:
        tid, place = request.match_info["id"], request.match_info
        message = _whole(place, "message", low=1, high=2**63 - 1)
        at = _whole(place, "at", low=0, high=999)
        if not await self._source.ask(lambda world: world.has_thread(tid)) or not await self._older.has(tid, message):
            raise _nothing("picture")
        return await _shown(self._pictures.older(tid, message, at))

    async def live_page(self, request: web.Request) -> web.Response:
        name = request.match_info["name"]

        def question(world: World) -> dict | None:
            path = world.repo_path(name)
            return path and self._source.live_pages.page(path, world.now)

        return await self._ask(request, question)

    async def live_row(self, request: web.Request) -> web.Response:
        name, card, row = (request.match_info[k] for k in ("name", "card", "row"))

        def question(world: World) -> dict | None:
            path = world.repo_path(name)
            return path and self._source.live_pages.row(path, card, row, world.now)

        return await self._ask(request, question)

    # --- What the owner sends ---

    async def say(self, request: web.Request) -> web.Response:
        asked, text = await _sent_text(request, remarks=True)
        tid = request.match_info["id"]
        how = _how(asked)
        if how.remarks and any(one.clip is not None for one in how.remarks.items):
            raise Refused(400, "bad_request", _NO_REMARK)

        async def send(client_id: str) -> dict:
            state = await self._inbox.earlier(tid, client_id) if how.remarks else None
            if state is None:
                state = await self._inbox.say(
                    tid, client_id, text, interrupt=how.interrupt, suggested=how.suggested,
                    remarks=await self._standing(tid, how.remarks, text))
            return self._sent(client_id, state)

        return await self._send(request, asked, send)

    async def say_with(self, request: web.Request) -> web.Response:
        """A message with more than words in it. Its id is in the address, so
        that everything that can be refused or answered without those is, before
        they are read."""
        _check_sender(request, "multipart/form-data", "Send a form.")
        tid = request.match_info["id"]

        async def send(client_id: str) -> dict:
            state = await self._inbox.earlier(tid, client_id)
            if state is None:
                sent = await self._upload(request, client_id)
                state = await self._inbox.say(tid, client_id, sent.text, sent.clips, sent.pictures,
                                              sent.files, interrupt=sent.how.interrupt,
                                              suggested=sent.how.suggested,
                                              remarks=await self._standing(tid, sent.how.remarks, sent.text))
            return self._sent(client_id, state)

        return await self._send(request, {"id": request.match_info["send"]}, send)

    async def _standing(self, tid: str, remarks: Remarks | None, text: str) -> Remarks | None:
        """The remarks, when each is on a piece that stands in the answer it names. A
        piece goes to the session as part of what that said itself, so it is never
        taken on the app's word."""
        if remarks is None:
            return None
        body = await self._source.run(self._source.events.answer, tid, remarks.answer)
        if body is None or not all(one.piece in body for one in remarks.items):
            raise NotSent("stale", _PIECE_GONE)
        items = tuple(replace(one, piece=f"{one.piece[:PIECE_CHARS].rstrip()} (it goes on)"
                              if len(one.piece) > PIECE_CHARS else one.piece) for one in remarks.items)
        if len(text) + sum(len(one.piece) + len(one.text) for one in items) > SAY_CHARS:
            raise Refused(413, "bad_request", _TOO_LONG)
        return Remarks(remarks.answer, items)

    async def change(self, request: web.Request) -> web.Response:
        """New words for a message that waits."""
        asked, text = await _sent_text(request)
        tid, message, revision = request.match_info["id"], request.match_info["message"], asked.get("revision")
        if type(revision) is not int:
            raise Refused(400, "bad_request", "Send which words this changes.")

        async def send(client_id: str) -> dict:
            return self._sent(client_id, await self._inbox.change(tid, client_id, message, revision, text))

        return await self._send(request, asked, send)

    async def _upload(self, request: web.Request, client_id: str, *, opens: bool = False) -> Form:
        """What is in the form, one message at a time for each device. When the
        same message comes again the phone has lost the first try, so that one
        makes way."""
        if (request.content_length or 0) > FORM_BYTES + SAY_BYTES:
            raise Refused(413, "bad_request", _TOO_MUCH)
        device = request["device"]
        going = self._uploads.get(device)
        if going is not None:
            if going[0] != client_id:
                raise Refused(429, "rate_limited", "Another message is still on its way.", 5)
            going[1].cancel()
        mine = (client_id, asyncio.create_task(
            _sent_form(request, opens=opens, hears=self._inbox.hears)))
        self._uploads[device] = mine
        try:
            done, _ = await asyncio.wait({mine[1]}, timeout=UPLOAD_SECS)
            if not done:
                raise Refused(400, "bad_request", _TOO_SLOW)
            if mine[1].cancelled():
                raise Refused(409, "stale", "This message was sent again.")
            return mine[1].result()
        finally:
            mine[1].cancel()
            if self._uploads.get(device) is mine:
                del self._uploads[device]

    async def pick(self, request: web.Request) -> web.Response:
        asked = await _sent_json(request, PAIR_BYTES)
        button = asked.get("button")
        if not isinstance(button, str):
            raise Refused(400, "bad_request", "Send a button.")
        tid = request.match_info["id"]

        async def send(client_id: str) -> dict:
            return self._sent(client_id, await self._inbox.pick(tid, client_id, button))

        return await self._send(request, asked, send)

    async def act(self, request: web.Request) -> web.Response:
        """What can be done to a session. The list is fixed: no other button of the
        bot can be pressed through this."""
        asked = await _sent_json(request, PAIR_BYTES)
        action, target, message_id = asked.get("action"), asked.get("target"), asked.get("message_id")
        # Only a new session starts from one certain answer.
        if (action not in ACTIONS or not isinstance(target, str)
                or not (message_id is None or action == "branch" and isinstance(message_id, str))):
            raise Refused(400, "bad_request", "Send an action.")
        tid = request.match_info["id"]

        async def send(client_id: str) -> dict:
            return self._started(client_id, await self._inbox.act(tid, client_id, action, target, message_id))

        return await self._send(request, asked, send)

    async def close(self, request: web.Request) -> web.Response:
        """Some sessions at once, or one. What of that stays open is in the answer."""
        asked = await _sent_json(request, MANY_BYTES)
        wanted = _to_close(asked.get("threads"))

        async def send(client_id: str) -> dict:
            done = await self._inbox.close(client_id, wanted)
            return {"closed": list(done.closed), "undo_until": done.undo_until, "stayed": _stayed(done.stayed)}

        return await self._send(request, asked, send)

    async def undo_close(self, request: web.Request) -> web.Response:
        asked = await _sent_json(request, PAIR_BYTES)

        async def send(client_id: str) -> dict:
            return {"back": list(await self._inbox.undo_close(client_id))}

        return await self._send(request, asked, send)

    async def item(self, request: web.Request) -> web.Response:
        """The same for what waits for the owner next to the sessions."""
        asked = await _sent_json(request, PAIR_BYTES)
        key, action, stamp = asked.get("key"), asked.get("action"), asked.get("stamp")
        if action not in ITEM_ACTIONS or not isinstance(key, str) or not isinstance(stamp, str | None):
            raise Refused(400, "bad_request", "Send an action.")

        async def send(client_id: str) -> dict:
            return self._sent(client_id, await self._inbox.item(
                client_id, key, action, stamp, self._access.id_of(request["device"])))

        return await self._send(request, asked, send)

    async def answer(self, request: web.Request) -> web.Response:
        """What the owner says about a message that may hold a secret."""
        asked = await _sent_json(request, PAIR_BYTES)
        hold, choice = asked.get("hold"), asked.get("choice")
        if choice not in HOLD_CHOICES or not isinstance(hold, str):
            raise Refused(400, "bad_request", "Send an answer.")
        sent = request.match_info["id"]

        async def send(answer_id: str) -> dict:
            return self._sent(sent, await self._inbox.answer(sent, answer_id, hold, choice))

        return await self._send(request, asked, send)

    async def snooze(self, request: web.Request) -> web.Response:
        asked = await _sent_json(request, PAIR_BYTES)
        until = _until(asked)
        tid = request.match_info["id"]

        async def send(client_id: str) -> dict:
            return self._sent(client_id, await self._inbox.snooze(tid, client_id, until))

        return await self._send(request, asked, send)

    async def put_off(self, request: web.Request) -> web.Response:
        """Some sessions at once, or one."""
        asked = await _sent_json(request, MANY_BYTES)
        until, threads, when_short = _until(asked), asked.get("threads"), asked.get("when_short", False)
        if not isinstance(threads, list) or not threads or not all(isinstance(t, str) for t in threads):
            raise Refused(400, "bad_request", "Send the sessions to put off.")
        if not isinstance(when_short, bool):
            raise Refused(400, "bad_request", "Send until when.")

        async def send(client_id: str) -> dict:
            done = await self._inbox.put_off(client_id, threads, until, when_short=when_short)
            return {"put": list(done.put), "until": done.until, "stayed": _stayed(done.stayed)}

        return await self._send(request, asked, send)

    async def change_settings(self, request: web.Request) -> web.Response:
        """The mode, effort and model a session goes on with, any of them."""
        asked = await _sent_json(request, PAIR_BYTES)
        if not (chosen := _settings(asked)):
            raise Refused(400, "bad_request", "Send a mode, an effort or a model.")
        tid = request.match_info["id"]

        async def send(client_id: str) -> dict:
            return self._sent(client_id, await self._inbox.change_settings(tid, client_id, chosen))

        return await self._send(request, asked, send)

    async def pin(self, request: web.Request) -> web.Response:
        asked = await _sent_json(request, PAIR_BYTES)
        if not isinstance(pinned := asked.get("pinned"), bool):
            raise Refused(400, "bad_request", "Send whether to pin it.")
        tid = request.match_info["id"]

        async def send(client_id: str) -> dict:
            return self._sent(client_id, await self._inbox.pin(tid, client_id, pinned))

        return await self._send(request, asked, send)

    async def rename(self, request: web.Request) -> web.Response:
        asked = await _sent_json(request, PAIR_BYTES)
        if not isinstance(name := asked.get("name"), str):
            raise Refused(400, "bad_request", "Send a name.")
        tid = request.match_info["id"]

        async def send(client_id: str) -> dict:
            return self._sent(client_id, await self._inbox.rename(tid, client_id, name))

        return await self._send(request, asked, send)

    async def start(self, request: web.Request) -> web.Response:
        """A new session in a project: about nothing yet, or about its Live page
        or one row on it."""
        asked, text = await _sent_text(request)
        repo = request.match_info["name"]
        find = self._finder(repo, _opening(asked), text)

        async def send(client_id: str) -> dict:
            return self._started(client_id, await self._inbox.start(repo, client_id, find))

        return await self._send(request, asked, send)

    async def start_with(self, request: web.Request) -> web.Response:
        """A new session that starts with voice or pictures, asked in the order of
        ``say_with``."""
        _check_sender(request, "multipart/form-data", "Send a form.")
        repo = request.match_info["name"]

        async def send(client_id: str) -> dict:
            known = await self._inbox.started(repo, client_id)
            if known is None:
                sent = await self._upload(request, client_id, opens=True)
                find = self._finder(repo, sent.opening, sent.text, sent.clips, sent.pictures, sent.files)
                known = await self._inbox.start(repo, client_id, find)
            return self._started(client_id, known)

        return await self._send(request, {"id": request.match_info["send"]}, send)

    def _finder(self, repo: str, opening: Opening, text: str,
                clips: Sequence[Clip] = (),
                pictures: Sequence[Picture] = (),
                files: Sequence[File] = ()) -> Callable[[], Awaitable[Start]]:
        """What the session gets to read. What a Live page says comes from its
        file, never from what the client says is in it."""

        def read(world: World) -> tuple[str, str]:
            path = world.repo_path(repo)
            if path is None:
                raise NotSent("not_found", "The bot does not know this project.")
            if opening.about == "page":
                return live_page.about_page(LIVE_PAGE_SCRIPT), "Live"
            found = self._source.live_pages.row(path, *opening.about, world.now)
            if found is None:
                raise NotSent("stale", "This result is no longer on the page, so nothing was sent.")
            return (live_page.about_row(LIVE_PAGE_SCRIPT, path, found),
                    ", ".join(("Live", found["card"]["title"], found["row"]["title"])))

        async def find() -> Start:
            note, about = ("", "") if opening.about == "new" else await self._source.ask(read)
            return Start(text, note, about, clips, pictures, files, opening.settings)

        return find

    def _started(self, client_id: str, got: tuple[State, str]) -> dict:
        """``StartResponse``."""
        return self._sent(client_id, got[0]) | {"thread_id": got[1]}

    def _sent(self, client_id: str, state: State) -> dict:
        """``SentResponse``."""
        open_one = self._inbox.question(client_id) if state == HELD else None
        return {"state": state, "at": self._inbox.sent_at(client_id),
                "question": open_one and {"hold": open_one.hold, "text": open_one.text,
                                          "choices": list(open_one.choices)}}

    async def send_state(self, request: web.Request) -> web.Response:
        """What became of something an app sent and lost track of. ``held`` for as
        long as it did not go to its session. The answer has none of its words."""
        client_id = request.match_info["id"]
        try:
            thread_id = self._inbox.thread_of(client_id)
        except NotSent as exc:
            raise _no(exc) from None
        if thread_id is None:
            raise Refused(404, "not_found", "The bot has nothing with this id.")
        at = self._inbox.sent_at(client_id)
        return web.json_response(
            self._sent(client_id, HELD if at is None else SENT) | {"thread_id": thread_id},
            headers={"Cache-Control": "no-store"})

    async def _send(self, request: web.Request, asked: dict,
                    send: Callable[[str], Awaitable[dict]]) -> web.Response:
        client_id = _client_id(asked)
        try:
            self._access.count_send(request["device"])
        except TooManyTries as exc:
            raise Refused(429, "rate_limited", "That is a lot of messages. Wait a moment.", exc.retry_after) from None
        try:
            answer = await send(client_id)
        except NotSent as exc:
            raise _no(exc) from None
        finally:
            # The page asks again right away and should see what this changed.
            self._source.drop()
        return web.json_response(answer, headers={"Cache-Control": "no-store"})

    async def file(self, request: web.Request) -> web.Response:
        answer = await self._source.run(self._files.get, request.match_info["file"])
        if answer is None:
            raise web.HTTPNotFound
        return _respond(request, answer)

    async def pair(self, request: web.Request) -> web.Response:
        asked = await _sent_json(request, PAIR_BYTES)
        code, name = asked.get("code"), asked.get("name") or ""
        if not (isinstance(code, str) and isinstance(name, str)):
            raise Refused(400, "bad_request", "Send a code.")
        try:
            got = await self._source.run(self._access.redeem, code, name, _who(request))
        except TooManyTries as exc:
            raise Refused(429, "rate_limited", "Too many tries. Wait a moment.", exc.retry_after) from None
        except DevicesFull:
            raise Refused(503, "unavailable", "There are too many devices already. Forget one first.") from None
        except (DevicesUnreadable, OSError):
            raise Refused(503, "unavailable", "The bot could not save this device.") from None
        if got is None:
            raise Refused(401, "unauthorized", "This code is wrong or no longer valid.")
        log.info("App: a device was paired")
        self._paired(got)
        return web.json_response({"token": got.token, "name": got.name}, headers={"Cache-Control": "no-store"})

    # --- Devices ---

    async def devices(self, request: web.Request) -> web.Response:
        def look() -> dict:
            known = self._access.devices()
            return {
                "devices": [{
                    "id": d.id, "name": d.name, "created_at": d.created_at, "last_seen_at": d.last_seen_at,
                    "this": d.hash == request["device"],
                    "added_by": d.added_by_name or None,
                    "added": [other.id for other in with_added(d, known)[1:]],
                    # Only whether. Where to is a secret.
                    "push": d.push is not None, "pings": d.pings,
                } for d in known],
                "android": self._files.android(),
            }

        try:
            found = await self._source.run(look)
        except DevicesUnreadable:
            raise Refused(503, "unavailable", _NO_LIST) from None
        return web.json_response(found, headers={"Cache-Control": "no-store"})

    async def add_device(self, request: web.Request) -> web.Response:
        """A code and its link, for the owner to use on another device."""
        await _sent_json(request, PAIR_BYTES)
        try:
            self._access.count_code(request["device"])
            offer = await self._offer(request["device"])
        except TooManyTries as exc:
            raise Refused(429, "rate_limited", "That is a lot of codes. Wait a moment.", exc.retry_after) from None
        except NotPaired:
            raise _not_paired() from None
        except AppProblem as exc:
            raise Refused(503, "unavailable", str(exc)) from None
        note = " ".join(filter(None, (offer.note, _BEING_BUILT if offer.outdated else "")))
        return web.json_response(
            {"code": offer.code, "link": offer.link, "until": offer.until, "note": note or None},
            headers={"Cache-Control": "no-store"})

    async def forget_device(self, request: web.Request) -> web.Response:
        """Locks a device out at once, and those it added when asked to. Never
        everybody: only Discord could let somebody in after that."""
        asked = await _sent_json(request, PAIR_BYTES)
        those_too = asked.get("with_added")
        if not isinstance(those_too, bool):
            raise Refused(400, "bad_request", "Say whether those it added go too.")
        try:
            gone = await self._source.run(
                lambda: self._access.forget_id(request.match_info["id"], with_those_it_added=those_too))
        except LastDevice:
            raise Refused(409, "stale", "Nobody could open the app after that. Connect another device "
                                        "first.") from None
        except DevicesUnreadable:
            raise Refused(503, "unavailable", _NO_LIST) from None
        except OSError:
            raise Refused(503, "unavailable", "The bot could not save this, so the device can still get in.") from None
        if gone is None:
            raise Refused(404, "not_found", "That device was forgotten already.")
        log.info("App: %d of the devices forgotten from the app", len(gone.gone))
        self._forgotten()
        # What it asked for goes on by itself, and nobody sees that on this page.
        return web.json_response({"gone": len(gone.gone), "schedules": self._inbox.schedules_of(gone.ids)},
                                 headers={"Cache-Control": "no-store"})

    # --- Claude accounts ---

    async def _accounts_now(self) -> web.Response:
        try:
            now = await self._inbox.accounts()
        except NotSent as exc:
            raise _no(exc) from None
        return web.json_response(asdict(now), headers={"Cache-Control": "no-store"})

    async def _about_accounts(self, request: web.Request, do: Callable[[str], Awaitable[None]]) -> web.Response:
        """Answers how it is after that, so the page needs no second question."""
        try:
            self._access.count_send(request["device"])
            await do(request.match_info["id"])
        except TooManyTries as exc:
            raise Refused(429, "rate_limited", "That is a lot at once. Wait a moment.", exc.retry_after) from None
        except NotSent as exc:
            raise _no(exc) from None
        finally:
            self._source.drop()
        return await self._accounts_now()

    async def accounts(self, _request: web.Request) -> web.Response:
        return await self._accounts_now()

    async def on_account(self, request: web.Request) -> web.Response:
        action = (await _sent_json(request, PAIR_BYTES)).get("action")
        if action not in get_args(AccountAction):
            raise Refused(400, "bad_request", "That is not something an account can do.")
        return await self._about_accounts(request, lambda id_: self._inbox.on_account(id_, action))

    async def sign_in_code(self, request: web.Request) -> web.Response:
        """The code is a secret: no answer and no log line has it."""
        code = (await _sent_json(request, PAIR_BYTES)).get("code")
        code = code.strip() if isinstance(code, str) else ""
        if not good_code(code):
            raise Refused(400, "bad_request", "That does not look like the code. Copy the whole of it.")
        return await self._about_accounts(request, lambda id_: self._inbox.sign_in_code(id_, code))

    async def stop_sign_in(self, request: web.Request) -> web.Response:
        await _sent_json(request, PAIR_BYTES)
        return await self._about_accounts(request, self._inbox.stop_sign_in)

    # --- Settings of the bot ---

    async def settings(self, _request: web.Request) -> web.Response:
        try:
            now = await self._inbox.bot_settings()
        except NotSent as exc:
            raise _no(exc) from None
        return web.json_response(asdict(now), headers={"Cache-Control": "no-store"})

    async def _tap(self, request: web.Request, do: Callable[[], Awaitable[T]]) -> T:
        try:
            self._access.count_send(request["device"])
            return await do()
        except TooManyTries as exc:
            raise Refused(429, "rate_limited", "That is a lot at once. Wait a moment.", exc.retry_after) from None
        except NotSent as exc:
            raise _no(exc) from None
        finally:
            self._source.drop()

    async def _set(self, request: web.Request, do: Callable[[], Awaitable[None]]) -> web.Response:
        """Answers how it all is after that, so the page needs no second question."""
        await self._tap(request, do)
        return await self.settings(request)

    async def restart(self, request: web.Request) -> web.Response:
        client_id = _client_id(await _sent_json(request, PAIR_BYTES))
        return await self._set(request, lambda: self._inbox.restart(client_id))

    async def set_quiet(self, request: web.Request) -> web.Response:
        match await _sent_json(request, PAIR_BYTES):
            case {"to": ("on" | "off" | "usual") as to, **rest} if not rest:
                pass
            case {"start": str(start), "end": str(end), **rest} if not rest and _CLOCK.fullmatch(start) and _CLOCK.fullmatch(end):
                if start == end:
                    raise Refused(400, "bad_request", "Pick two different times.")
                to = Times(start, end)
            case _:
                raise Refused(400, "bad_request", "Say what quiet hours have to be.")
        return await self._set(request, lambda: self._inbox.set_quiet(to))

    async def set_brake(self, request: web.Request) -> web.Response:
        match await _sent_json(request, PAIR_BYTES):
            case {"to": ("on" | "off") as to, **rest} if not rest:
                pass
            case {"kept": int(to), **rest} if not rest and not isinstance(to, bool) and 0 <= to <= MAX_RESERVE_PCT:
                pass
            case _:
                raise Refused(400, "bad_request", "Say how much of the week to keep.")
        return await self._set(request, lambda: self._inbox.set_brake(to))

    async def add_schedule(self, request: web.Request) -> web.Response:
        asked = await _sent_json(request, MANY_BYTES, too_long=_LONG_SCHEDULE)
        client_id, when = _client_id(asked), _when(asked.get("when"))
        match asked:
            case {"repo": str(repo), "text": str(text), "change_files": bool(change_files)} if text.strip():
                if len(text) > SCHEDULE_CHARS:
                    raise Refused(413, "bad_request", _LONG_SCHEDULE)
                wanted = NewSchedule(repo, text.strip(), when, change_files)
            case _:
                raise Refused(400, "bad_request", "Send a project, what has to happen, and when.")
        device = self._access.id_of(request["device"])
        return await self._set(request, lambda: self._inbox.add_schedule(client_id, wanted, device))

    async def on_schedule(self, request: web.Request) -> web.Response:
        asked, sid = await _sent_json(request, PAIR_BYTES), request.match_info["id"]
        client_id, action, once = _client_id(asked), asked.get("action"), asked.get("once")
        if action not in get_args(ScheduleAction):
            raise Refused(400, "bad_request", "That is not something a schedule can do.")
        if once is not None:
            once = _moment(once)
        return await self._set(request, lambda: self._inbox.on_schedule(client_id, sid, action, once))

    # --- Projects ---

    async def project_folders(self, _request: web.Request) -> web.Response:
        try:
            found = await self._inbox.project_folders()
        except NotSent as exc:
            raise _no(exc) from None
        return web.json_response(asdict(found), headers={"Cache-Control": "no-store"})

    async def add_project(self, request: web.Request) -> web.Response:
        """By the id of a folder that was shown. A path is never taken."""
        asked = await _sent_json(request, PAIR_BYTES)
        client_id, name = _client_id(asked), asked.get("name")
        folder, root = asked.get("folder"), asked.get("root")
        github, similar_ok = asked.get("github", False), asked.get("similar_ok", False)
        if not (isinstance(name, str) and name and isinstance(root if folder is None else folder, str)
                and (folder is None or root is None) and isinstance(github, bool) and isinstance(similar_ok, bool)):
            raise Refused(400, "bad_request", "Send a name, and the folder or the place for a new one.")
        if github and root is None:
            raise Refused(400, "bad_request", "Only a new project can be put on GitHub from here.")
        wanted = NewProject(name, folder, root, github, similar_ok)
        repo = await self._tap(request, lambda: self._inbox.add_project(client_id, wanted))
        return web.json_response({"repo": repo}, headers={"Cache-Control": "no-store"})

    async def set_project(self, request: web.Request) -> web.Response:
        """One thing at a time: whether it is hidden, or its description."""
        asked, name = await _sent_json(request, PAIR_BYTES), request.match_info["name"]
        match asked:
            case {"hidden": bool(hidden), **rest} if not rest:
                await self._tap(request, lambda: self._inbox.hide_project(name, hidden))
            case {"description": str(text), **rest} if not rest:
                await self._tap(request, lambda: self._inbox.describe_project(name, text))
            case _:
                raise Refused(400, "bad_request", "Say what to change about the project.")
        return web.json_response({"done": True}, headers={"Cache-Control": "no-store"})

    # --- Pings ---

    def _pusher(self) -> Pusher:
        if self._push is None:
            raise Refused(503, "unavailable", "This bot sends no notifications.")
        return self._push

    async def push_key(self, _request: web.Request) -> web.Response:
        """What the browser needs before it makes an address for this bot."""
        try:
            key = await self._pusher().public_key()
        except NoKey as exc:
            raise Refused(503, "unavailable", str(exc)) from None
        return web.json_response({"key": key}, headers={"Cache-Control": "no-store"})

    async def set_push(self, request: web.Request) -> web.Response:
        """Where the device that asks wants its pings. No request can say this
        for another device."""
        asked = await _sent_json(request, PAIR_BYTES)
        parts = [asked.get(name) for name in ("endpoint", "p256dh", "auth")]
        if not all(isinstance(part, str) for part in parts):
            raise Refused(400, "bad_request", "Send an address and its keys.")
        about = asked.get("pings")      # an older page does not say
        if about is not None and about not in PINGS:
            raise Refused(400, "bad_request", "That is not something to be told about.")
        push = Push(*parts)
        try:
            self._access.count_send(request["device"])
            self._pusher().check(push)
            await self._source.run(self._access.set_push, request["device"], push, about)
        except TooManyTries as exc:
            raise Refused(429, "rate_limited", "That is a lot at once. Wait a moment.", exc.retry_after) from None
        except BadAddress as exc:
            raise Refused(400, "bad_request", str(exc)) from None
        except NotPaired:
            raise _not_paired() from None
        except DevicesUnreadable:
            raise Refused(503, "unavailable", _NO_LIST) from None
        except OSError:
            raise Refused(503, "unavailable", "The bot could not save this, so notifications are not on.") from None
        return web.json_response({"push": True}, headers={"Cache-Control": "no-store"})

    async def end_push(self, request: web.Request) -> web.Response:
        """No more pings for the device that asks, and for no other one."""
        await _sent_json(request, PAIR_BYTES)
        device = request["device"]
        try:
            self._access.count_send(device)
            ids = [d.id for d in self._access.devices() if d.hash == device]
            await self._source.run(self._access.turn_off, device)
        except TooManyTries as exc:
            raise Refused(429, "rate_limited", "That is a lot at once. Wait a moment.", exc.retry_after) from None
        except NotPaired:
            raise _not_paired() from None
        except DevicesUnreadable:
            raise Refused(503, "unavailable", _NO_LIST) from None
        except OSError:
            raise Refused(503, "unavailable", "The bot could not save this, so notifications are still on.") from None
        if self._pings is not None:
            for id_ in ids:
                try:
                    await self._pings.off(id_)
                except OSError as exc:
                    # They are off. The next look takes this away as well.
                    log.warning("App: what a device was told could not be dropped (%s)", type(exc).__name__)
        return web.json_response({"push": False}, headers={"Cache-Control": "no-store"})

    async def _push_at(self, device: str, endpoint: str) -> Push:
        """Where this device has its pings now, as long as that is the address
        its page knows."""
        push = await self._source.run(self._access.push_of, device)
        if push is None or not hmac.compare_digest(
                push.endpoint.encode("utf-8", "surrogatepass"), endpoint.encode("utf-8", "surrogatepass")):
            raise Refused(409, "stale", "The bot has no notifications for this device any more. Turn them on again.")
        return push

    async def test_push(self, request: web.Request) -> web.Response:
        """A ping to the device that asks, and what its push service said."""
        endpoint = (await _sent_json(request, PAIR_BYTES)).get("endpoint")
        if not isinstance(endpoint, str):
            raise Refused(400, "bad_request", "Send the address of this device.")
        device, pusher = request["device"], self._pusher()
        try:
            push = await self._push_at(device, endpoint)
            self._access.count_test(device)
            if wait := self._access.settles_in(push):
                await asyncio.sleep(wait)
                # It can be forgotten by now, or have another address.
                push = await self._push_at(device, endpoint)
            id_ = secrets.token_urlsafe(12)
            # Only the worker of the app reads this, see app/public/worker.js.
            sent = await pusher.send(push, {
                "v": 1, "id": id_, "title": "Test", "body": "Notifications reach this device.", "to": "#/devices"})
            outcome = sent.outcome
            if outcome == "gone" and not await self._source.run(self._access.drop_push, device, push.endpoint):
                outcome = "refused"     # the address stays, so another try can work
        except TooManyTries as exc:
            raise Refused(429, "rate_limited", "That is a lot of tests. Wait a moment.", exc.retry_after) from None
        except (BadAddress, NoKey) as exc:
            raise Refused(503, "unavailable", str(exc)) from None
        except DevicesUnreadable:
            raise Refused(503, "unavailable", _NO_LIST) from None
        except OSError:
            raise Refused(503, "unavailable", "The bot could not read or save a file it needs for this.") from None
        return web.json_response(
            {"id": id_, "outcome": outcome, "status": sent.status}, headers={"Cache-Control": "no-store"})

    async def shared(self, _request: web.Request) -> web.Response:
        """Something shared from another app, when the worker that takes it on the
        phone is not there. This comes without a login, because that lives in the
        page, so what was shared is not even read here. The app says to do it
        once more."""
        return web.Response(status=303, headers={"Location": "./#/share/again", "Cache-Control": "no-store"})

    async def apk(self, _request: web.Request) -> web.StreamResponse:
        """The Android app, for a browser on the phone. It is sent from the disk
        in pieces, and as it is."""
        if not await self._source.run(self._files.apk.is_file):
            raise web.HTTPNotFound
        return web.FileResponse(self._files.apk, headers={
            "Content-Type": APK_TYPE, "Cache-Control": "no-cache",
            "Content-Disposition": 'attachment; filename="own-app.apk"'})
