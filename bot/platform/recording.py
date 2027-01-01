"""The messenger wrapper that feeds the event log, and helpers for hook points.

``RecordingMessenger`` sits around the platform messenger, so every engine send
is logged the way the engine passed it: whole, before the platform cuts it to
size or hides a guest's buttons. It hands arguments, return values, exceptions
and missing attributes straight through, and does nothing until the log is
started. See docs/design/event-log.md.
"""

from __future__ import annotations

import asyncio
import contextlib
import inspect
import logging
import re
from collections.abc import Awaitable, Callable, Iterable, Iterator
from contextvars import ContextVar
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any

from bot.platform.base import HUMAN_SOURCES, MessageHandle, Messenger
from bot.store import event_log, file_store, picture_store

if TYPE_CHECKING:
    from bot.platform.base import RequestContext

log = logging.getLogger(__name__)


# --- Helpers for code that records its own event -----------------------------


def buttons_data(buttons: Any) -> list[list[dict]]:
    """Button rows as plain data. Never raises: a bad button is no reason to
    lose the message it belongs to."""
    try:
        return [[{"label": b.label, "data": b.callback_data} for b in row]
                for row in buttons or []]
    except Exception:
        log.debug("Event log: unreadable buttons", exc_info=True)
        return []


def send_data(buttons: Any = None, silent: Any = False, mention: Any = None) -> dict:
    """How a message went out, as event data. Only what applies is there."""
    data: dict = {}
    if buttons:
        data["buttons"] = buttons_data(buttons)
    if silent:
        data["silent"] = True
    if mention:
        data["mention"] = True
    return data


def public_meta(metadata: Any) -> dict:
    """Result metadata without the ``_`` keys, which steer rendering."""
    return {k: v for k, v in (metadata or {}).items() if not str(k).startswith("_")}


def record_sent(
    kind: str, thread_id: str | None, body: str, message_ids: Iterable[str | None], *,
    data: dict | None = None, **fields: Any,
) -> None:
    """One event for a text that went out as one or more messages.

    A messenger that could not post returns an empty id, so a missing one (or
    none at all) means not everything arrived: ``delivered`` is false. Of one that
    Discord gets later (``Owed``) the event also keeps what has to go out, which
    makes the log the list of what Discord still gets.
    """
    given = list(message_ids)
    if any(isinstance(i, Owed) and not i.piece for i in given):
        return      # ``only_now``
    ids = [str(i) for i in given if i]
    data = dict(data or {})
    if owed := [i.piece for i in given if isinstance(i, Owed)]:
        data |= {"late": True, "owed": owed}
    if len(ids) > 1:
        data["message_ids"] = ids
    if not ids or len(ids) < len(given):
        data["delivered"] = False
    event_log.record(kind, thread_id, body, message_id=ids[0] if ids else None,
                     data=data, **fields)
    if owed:
        note_owed(thread_id)


# --- What Discord gets later ---------------------------------------------------
#
# See docs/design/discord-away.md. The copies are made by bot/discord/late_copies.py.


class Owed(str):
    """The id of a message that could not go out because Discord is away.

    Empty, so whoever wants to do something with the message sees that there is
    none. ``piece`` is what has to go out later, as plain data: nothing for what
    was sent ``only_now``.
    """
    piece: dict

    def __new__(cls, piece: dict) -> Owed:
        owed = super().__new__(cls, "")
        owed.piece = piece
        return owed


_A_PING = re.compile(r"\A<@!?\d+>(?:\n|\Z)|\n<@!?\d+>\Z")


def owed_text(content: str | None, not_here: Iterable[str] = ()) -> Owed:
    """*content* for later, without the line that would ping somebody, and the names
    of what goes along only when Discord is there."""
    if _now.get():
        return Owed({})
    piece: dict = {"content": without_ping(content or "")}
    if names := list(not_here):
        piece["not_here"] = names
    return Owed(piece)


def without_ping(content: str) -> str:
    return _A_PING.sub("", content)


_now: ContextVar[bool] = ContextVar("only_now", default=False)


@contextlib.contextmanager
def only_now() -> Iterator[None]:
    """What is sent in here means something at this moment and never later: a state
    that is edited as it goes, or a line that deletes itself. While Discord is away
    it is not sent, not written down and not made up, and the app shows such a state
    by itself."""
    token = _now.set(True)
    try:
        yield
    finally:
        _now.reset(token)


def went_out(message_id: Any) -> bool:
    """Whether a send did its work: the message is there, or Discord gets it later."""
    return bool(message_id) or (isinstance(message_id, Owed) and bool(message_id.piece))


def is_away(exc: BaseException) -> bool:
    """Whether this says that Discord can't be reached (``reach.DiscordAway``)."""
    return getattr(exc, "away", False) is True


@dataclass
class LateCopies:
    """What the one who makes the copies wants to hear and decides."""
    owed: Callable[[str], None]
    my_turn: Callable[[str], Awaitable[bool]]
    behind: Callable[[str], bool]


_late: LateCopies | None = None


def set_late_copies(late: LateCopies | None) -> None:
    global _late
    _late = late


def note_owed(thread_id: str | None) -> None:
    if _late is not None and thread_id:
        _late.owed(str(thread_id))


async def may_send(thread_id: str | None) -> bool:
    """Whether a message may go out now. Not when an earlier piece of the same event
    or an earlier message in the thread still has to: then it goes behind that."""
    if _now.get():
        return True
    block = _block.get()
    if block is not None and block.open and any(isinstance(i, Owed) for i in block.ids):
        return False
    return _late is None or not thread_id or await _late.my_turn(str(thread_id))


def goes_later(thread_id: str) -> bool:
    """The same without waiting for it: whether something in the thread still has to
    go out first."""
    return _late is not None and _late.behind(thread_id)


@dataclass
class Pieces:
    """What ``one_event`` will log. Filled in while the block runs."""
    body: str = ""
    data: dict = field(default_factory=dict)
    ids: list[str | None] = field(default_factory=list)
    open: bool = True

    def edited(self, result: Any) -> None:
        """Note what an edit in the block returned: False is one that failed.

        ``unchanged`` says it was the edit. ``delivered`` alone can also mean
        that another message in the block did not arrive.
        """
        if result is False:
            self.data |= {"delivered": False, "unchanged": True}


_block: ContextVar[Pieces | None] = ContextVar("one_event", default=None)


@contextlib.contextmanager
def one_event(
    kind: str, thread_id: str | None, body: str = "", *,
    data: dict | None = None, **fields: Any,
) -> Iterator[Pieces]:
    """Log everything sent in the block as one event when it ends.

    For code that cuts or reshapes a text itself: ``body`` is the whole text,
    and the block adds the id of each message that carried a piece. The event is
    written even when a send raises, marked as not delivered.
    """
    pieces = Pieces(body, dict(data or {}))
    token = _block.set(pieces)
    try:
        with event_log.covered():
            yield pieces
    except BaseException as exc:
        pieces.data |= {"delivered": False, "error": type(exc).__name__}
        raise
    finally:
        pieces.open = False
        _block.reset(token)
        record_sent(kind, thread_id, pieces.body, pieces.ids, data=pieces.data, **fields)


async def send_line(channel: Any, text: str, *, repeats: str | None = None, **kwargs: Any) -> Any:
    """``channel.send`` for a line that skips the messenger, logged as one event.

    Raises what the send raises, so callers keep their own ``try``. A channel
    that returns no message is logged as not delivered and breaks nothing.
    ``repeats`` is the kind of event this line only says again for Discord, so
    a reader that shows that event can leave the line out. While Discord is away
    the line goes out later, and this returns None.
    """
    data = send_data(silent=kwargs.get("silent"))
    if repeats:
        data["repeats"] = repeats
    with one_event("message", str(getattr(channel, "id", "")) or None, text, data=data) as sent:
        try:
            if not await may_send(str(getattr(channel, "id", "")) or None):
                sent.ids.append(owed_text(text))
                return None
            message = await channel.send(text, **kwargs)
        except Exception as exc:
            if not is_away(exc) or not event_log.active():
                raise
            sent.ids.append(owed_text(text))
            return None
        if (message_id := getattr(message, "id", None)) is not None:
            sent.ids.append(str(message_id))
    return message


def person(is_owner: bool) -> str:
    return "owner" if is_owner else "guest"


def record_inbound(
    ctx: RequestContext, body: str, *, actor: str,
    source: str | None = None, message_id: str | None = None,
    data: dict | None = None,
) -> None:
    """Log what started a turn, once. Later hooks on ``ctx`` then stay quiet.

    ``actor`` is a person only when ``body`` is exactly what they typed or
    said. The table cannot be corrected afterwards.
    """
    ctx.inbound_logged = True
    event_log.record("inbound", ctx.channel_id, body, actor=actor,
                     source=ctx.source if source is None else source,
                     message_id=message_id, data=data)


def record_prompt(ctx: RequestContext, prompt: str) -> None:
    """Log a prompt nobody recorded on the way in: a wake, a replay, a spawn.

    By now the text may hold injected context and file contents, so it is never
    logged as a person's words. A human source showing up here means a caller
    forgot ``record_inbound``, and ``unattributed`` marks it.
    """
    if ctx.inbound_logged:
        return
    peer = ctx.source == "peer"
    data: dict = {"prompt": True}
    if peer:
        data["untrusted"] = True
    if ctx.source in HUMAN_SOURCES:
        data["unattributed"] = True
    record_inbound(ctx, prompt, actor="peer" if peer else "system", data=data)


# --- Describing a call -------------------------------------------------------


@dataclass
class _Event:
    kind: str
    thread_id: str | None
    body: str = ""
    data: dict = field(default_factory=dict)
    message_id: str | None = None
    # What there may be a copy of: its place in the event, and where it is right now.
    # The path goes no further than the copy, and never into the log.
    pictures: list[tuple[int, Path]] = field(default_factory=list)
    # A send returns the id of what it posted. Everything else acts on a
    # message that exists and returns whether that worked.
    sends: bool = False


def _send_data(a: dict) -> dict:
    return send_data(a.get("buttons"), a.get("silent"), a.get("mention_user_id"))


def _file_data(path: str, name: str | None = None) -> dict:
    out: dict = {"name": Path(name or path).name}
    try:
        out["size"] = Path(path).stat().st_size
    except OSError:
        pass
    return out


def _send_text(a: dict) -> _Event:
    return _Event("message", a["channel_id"], a["text"], _send_data(a), sends=True)


def _send_result(a: dict) -> _Event:
    data = _send_data(a)
    if meta := public_meta(a["metadata"]):
        data["meta"] = meta
    return _Event("result", a["channel_id"], a["text"], data, sends=True)


def _send_card(a: dict) -> _Event:
    card = a["card"]
    data = _send_data(a) | {
        "title": card.title, "fields": [list(f) for f in card.fields],
        "color": card.color, "footer": card.footer,
    }
    shown = []
    if card.image_path:
        data["image"] = Path(card.image_path).name
        shown = [(0, Path(card.image_path))]
    return _Event("card", a["channel_id"], card.description, data, pictures=shown, sends=True)


def _send_thinking(a: dict) -> _Event:
    return _Event("progress", a["channel_id"], a["text"],
                  {"state": "started"} | _send_data(a), sends=True)


def _edit_thinking(a: dict) -> _Event:
    # Heartbeats and state changes are covered (lifecycle.edit_progress and
    # make_progress_callbacks), so this is code that edits a card on its own.
    handle = a["handle"]
    return _Event("progress", handle.get("channel_id"), a["text"],
                  {"state": "updated", "buttons": buttons_data(a["buttons"])},
                  message_id=handle.get("message_id"))


def _edit_text(a: dict) -> _Event:
    # An edit replaces the buttons too, so an empty list is news.
    data: dict = {"buttons": buttons_data(a["buttons"])}
    if a["text"] is None:
        data["text_unchanged"] = True
    return _Event("edit", a["channel_id"], a["text"] or "", data, message_id=a["msg_id"])


def _strip_button_rows(a: dict) -> _Event:
    return _Event("buttons_removed", a["channel_id"], "", {"prefix": a["prefix"]},
                  message_id=a["msg_id"])


def _delete_message(a: dict) -> _Event:
    return _Event("delete", a["channel_id"], message_id=a["msg_id"])


def _send_file(a: dict) -> _Event:
    return _Event("file", a["channel_id"], a["caption"] or "",
                  {"files": [_file_data(a["file_path"], a["filename"])]},
                  pictures=[(0, Path(a["file_path"]))], sends=True)


def _send_files(a: dict) -> _Event:
    return _Event("file", a["channel_id"], a["caption"] or "",
                  {"files": [_file_data(p) for p in a["file_paths"]]},
                  pictures=[(at, Path(p)) for at, p in enumerate(a["file_paths"])], sends=True)


def _send_page(a: dict) -> _Event:
    page = a["page"]
    shown = [Path(page.picture_path)] if page.picture_path else []
    entry = {"name": page.name, "size": page.size, "title": page.title}
    if page.scripts:
        entry["scripts"] = True
    return _Event("file", a["channel_id"], "", {
        "files": [*(_file_data(str(p)) for p in shown), entry],
        "copies": [page.copy.data(len(shown))],
    }, pictures=list(enumerate(shown)), sends=True)


def _close_conversation(a: dict) -> _Event:
    return _Event("closed", a["channel_id"])


_DESCRIBE: dict[str, Callable[[dict], _Event]] = {
    "send_text": _send_text,
    "send_result": _send_result,
    "send_card": _send_card,
    "send_thinking": _send_thinking,
    "edit_thinking": _edit_thinking,
    "edit_text": _edit_text,
    "strip_button_rows": _strip_button_rows,
    "delete_message": _delete_message,
    "send_file": _send_file,
    "send_files": _send_files,
    "send_page": _send_page,
    "close_conversation": _close_conversation,
}
_SIGNATURES = {name: inspect.signature(getattr(Messenger, name)) for name in _DESCRIBE}


def _describe(name: str, args: tuple, kwargs: dict) -> _Event | None:
    """The call as an event, or None when it cannot be read (logged, not raised).

    Done before the call: buttons and metadata belong to the caller, who may
    change them while the send is in flight.
    """
    try:
        bound = _SIGNATURES[name].bind(None, *args, **kwargs)
        bound.apply_defaults()
        return _DESCRIBE[name](bound.arguments)
    except Exception:
        event_log.warn(f"describe {name}", "could not describe a %s call", name, exc_info=True)
        return None


def _sent_ids(result: Any) -> list[str]:
    if isinstance(result, Owed):
        return [result]
    if isinstance(result, MessageHandle):
        result = result.get("message_id")
    if isinstance(result, (list, tuple)):
        return [r if isinstance(r, Owed) else str(r) for r in result if r or isinstance(r, Owed)]
    return [str(result)] if result else []


def _finish(event: _Event | None, result: Any = None, error: BaseException | None = None) -> None:
    if event is None:
        return
    try:
        if error is not None:
            event.data |= {"delivered": False, "error": type(error).__name__}
        if event.sends:
            record_sent(event.kind, event.thread_id, event.body, _sent_ids(result),
                        data=event.data)
        else:
            # Only a plain False: a messenger that reports nothing back (None)
            # has not said that it failed.
            if result is False:
                event.data["delivered"] = False
            event_log.record(event.kind, event.thread_id, event.body,
                             message_id=event.message_id, data=event.data)
    except Exception:
        event_log.warn("finish", "could not record a %s event", event.kind, exc_info=True)


# --- The wrapper -------------------------------------------------------------


class RecordingMessenger:
    """A Messenger that logs what goes through it and changes nothing.

    Everything is looked up on the inner messenger, so a capability it lacks is
    lacking here too (callers probe with ``hasattr`` and ``getattr``).
    """

    def __init__(self, inner: Messenger) -> None:
        self._inner = inner

    def __getattr__(self, name: str) -> Any:
        if name == "_inner":  # not set yet: never look it up on itself
            raise AttributeError(name)
        attr = getattr(self._inner, name)
        return _recorded(name, attr) if name in _DESCRIBE else attr


async def _keep_copies(event: _Event) -> None:
    """The bot's own copy of what goes along, made before the event is written."""
    if event.kind != "file":
        if kept := await picture_store.copies(event.pictures):
            event.data["pictures"] = kept
        return
    # Each takes what the other leaves, so they can look at the same time.
    pictures, files = await asyncio.gather(
        picture_store.copies(event.pictures), file_store.copies(event.pictures))
    # A page brought its own copy along.
    files += event.data.get("copies", [])
    event.data |= {k: v for k, v in (("pictures", pictures), ("copies", files)) if v}


def _recorded(name: str, send: Callable[..., Awaitable]) -> Callable[..., Awaitable]:
    async def call(*args: Any, **kwargs: Any) -> Any:
        if not event_log.active() or event_log.is_covered():
            return await send(*args, **kwargs)
        event = _describe(name, args, kwargs)
        # Before the send, because a session may clean up its file right after it,
        # and an event cannot be added to once it is written.
        if event is not None and event.pictures:
            await _keep_copies(event)
        try:
            result = await send(*args, **kwargs)
        except BaseException as exc:
            _finish(event, error=exc)
            raise
        _finish(event, result)
        return result

    return call
