"""The messages that wait behind a turn, one entry each.

A message sent while the session is at work waits its turn on the thread's lock.
Its entry here is what the owner sees and can still do something about: the card
in Discord with Steer and Cancel, the waiting card in the own app. What happens to
an entry is in ``bot/engine/steering.py``; this module holds them and keeps them
on disk.

They are written to ``data/pending_prompts.json`` so they survive a restart: the
next boot moves the messages into the restart queue, where they run on their own,
and tells the thread what does not (``bot/replay_queue.py``,
``docs/design/drain-queue.md``). An older version of the bot reads the same file,
so a new field is an extra key and the first keys stay what they were.
"""
from __future__ import annotations

import json as _json
import logging
import secrets
import time
from dataclasses import asdict, dataclass, field, fields
from typing import Any

from bot import config
from bot.engine.turn_lock import CANCELLED, HELD, WAITING
from bot.fsutil import atomic_write_json, set_aside_corrupt

log = logging.getLogger(__name__)

# Steering header: prepended to the user's new prompt when Steer fires.
# Claude sees this; --resume supplies prior context, this disambiguates intent.
STEER_HEADER = (
    "(User interrupted the previous request with a new instruction — "
    "prioritize this over any in-progress work.)"
)


@dataclass
class Own:
    """What a person said, apart from what the bot put around it for the session.

    ``before + words + after`` is the prompt, unless ``fixed``. A change replaces
    the words and leaves the rest as it was.
    """
    words: str
    # The words as the prompt has them, when that is not the same: what was spoken
    # is marked there.
    marked: str = ""
    before: str = ""   # tweets, a reference, the note on a merge that failed
    # The part of ``before`` that comes from links in the words, so it goes with them.
    tweets: str = ""
    after: str = ""    # what an upload became, the note of the door
    # Name, size and kind of what came with it, never a path.
    attachments: list[dict] = field(default_factory=list)
    client_id: str | None = None                       # the app's own id for it
    # Where it stands in the thread: one or more copies by the bot when it came
    # from the app, the person's own message otherwise.
    post_ids: list[str] = field(default_factory=list)
    posted_by_bot: bool = False
    # The bot's own lines in that copy, about files that are not in it.
    not_here: list[str] = field(default_factory=list)
    # The words cannot be taken out of the prompt, so they are for showing only.
    fixed: bool = False

    @property
    def prompt(self) -> str:
        return self.before + (self.marked or self.words) + self.after

    @classmethod
    def from_json(cls, data: object) -> Own | None:
        if not isinstance(data, dict) or not isinstance(data.get("words"), str):
            return None
        known = {f.name for f in fields(cls)}
        return cls(**{k: v for k, v in data.items() if k in known})


@dataclass
class PendingPrompt:
    """One waiting message, or one waiting button press.

    A button press (``callback_action`` is set) has no prompt: it carries what
    the button was given, and is pressed again when its turn comes.
    """
    id: str
    channel_id: str
    session_id: str | None
    prompt_text: str          # the whole prompt, as the session gets it
    message_id: str           # the "Queued" card, "" while there is none
    # What ran when it was queued. Only written down for an older version: what
    # runs now is asked at the moment of a tap (``steering.runs_in``).
    active_instance_id: str | None
    created_at: float
    # waiting, held (being changed), started or cancelled. Changed with no await,
    # so exactly one of a start, a cancel and a change wins.
    state: str = WAITING
    # Not 0: sent now. The highest goes first (``TurnLock``).
    first: int = 0
    # It took the place of what ran, and the session is told so.
    steered: bool = False
    # Goes up with every change, so a tap on older words is recognised.
    revision: int = 0
    own: Own | None = None
    image_paths: list[str] = field(default_factory=list)
    platform: str = "discord"
    repo_name: str | None = None
    user_id: str | None = None
    user_name: str | None = None
    is_owner: bool = True
    callback_action: str | None = None
    callback_instance_id: str | None = None
    callback_source_msg_id: str | None = None
    # The request's ctx.source ("user_message", "choice_tap", ...). None (older
    # entries) runs as "system".
    source: str | None = None
    # The cut-off run this message carries on, so that a second restart while it
    # waits does not write a second entry for it (bot/engine/cut_off.py).
    continues: str | None = None

    @property
    def cancelled(self) -> bool:
        return self.state == CANCELLED

    def to_json(self) -> dict:
        data = asdict(self)
        if self.state == HELD and self.own is not None:
            # An older version knows no held message and would send the old words.
            data["prompt_text"] = ""
        return data

    @classmethod
    def from_json(cls, data: dict) -> PendingPrompt:
        known = {f.name for f in fields(cls)} - {"own"}
        given = {k: v for k, v in data.items() if k in known}
        # Without these three it is not an entry.
        given.update({k: data[k] for k in ("id", "channel_id", "message_id")})
        return cls(**{"session_id": None, "prompt_text": "", "active_instance_id": None,
                      "created_at": time.time(), **given},
                   own=Own.from_json(data.get("own")))


# --- In-memory registry ---

_by_id: dict[str, PendingPrompt] = {}
_by_channel: dict[str, list[str]] = {}  # channel_id -> [pending_id, ...]
# How the last ones ended, for a tap that comes just too late.
_ended: dict[str, str] = {}
_ENDED_KEPT = 100


def _gen_id() -> str:
    return secrets.token_hex(4)


def register(
    channel_id: str,
    session_id: str | None,
    prompt_text: str,
    message_id: str = "",
    active_instance_id: str | None = None,
    *,
    pending_id: str | None = None,
    **details: Any,
) -> PendingPrompt:
    """Add a waiting message and write it down. ``details`` are more fields of
    ``PendingPrompt``."""
    entry = PendingPrompt(
        id=pending_id or _gen_id(),
        channel_id=channel_id,
        session_id=session_id,
        prompt_text=prompt_text,
        message_id=message_id,
        active_instance_id=active_instance_id,
        created_at=time.time(),
        **details,
    )
    _by_id[entry.id] = entry
    _by_channel.setdefault(channel_id, []).append(entry.id)
    _persist()
    return entry


def get(pending_id: str) -> PendingPrompt | None:
    return _by_id.get(pending_id)


def clear(pending_id: str) -> None:
    p = _by_id.pop(pending_id, None)
    if not p:
        return
    _ended[pending_id] = p.state
    while len(_ended) > _ENDED_KEPT:
        _ended.pop(next(iter(_ended)))
    ids = _by_channel.get(p.channel_id)
    if ids:
        try:
            ids.remove(pending_id)
        except ValueError:
            pass
        if not ids:
            _by_channel.pop(p.channel_id, None)
    _persist()


def how_it_ended(pending_id: str) -> str | None:
    """"started" or "cancelled", for one that waited until a while ago."""
    return _ended.get(pending_id)


def of_channel(channel_id: str) -> list[PendingPrompt]:
    """What waits in this thread, oldest first."""
    return [_by_id[i] for i in _by_channel.get(channel_id, ())]


def everything() -> list[PendingPrompt]:
    return list(_by_id.values())


def changed() -> None:
    """An entry was changed in place: write it down."""
    _persist()


def channel_has_pending(channel_id: str) -> bool:
    """True if anything waits in the channel, so it must not go to sleep. A message
    that is being changed does not count: that can take for ever."""
    return any(e.state != HELD for e in of_channel(channel_id))


# --- Persistence ---

def _persist() -> None:
    try:
        data = [p.to_json() for p in _by_id.values()]
        # Atomic: a crash mid-write used to leave invalid JSON, and
        # load_from_disk drops the whole file then, losing every queued prompt.
        atomic_write_json(config.PENDING_PROMPTS_FILE, data)
    except Exception:
        log.exception("Failed to persist pending prompts")


def load_from_disk() -> list[PendingPrompt]:
    """Read persisted entries.  Does NOT populate the registry: the caller
    decides what becomes of each one.  A file that is not a JSON list is moved aside,
    because the next prompt to wait would overwrite it.
    """
    try:
        raw = config.PENDING_PROMPTS_FILE.read_text(encoding="utf-8")
    except FileNotFoundError:
        return []
    except Exception:
        log.exception("Failed to read pending prompts file")
        return []
    try:
        data = _json.loads(raw)
    except _json.JSONDecodeError:
        data = None
    if not isinstance(data, list):
        try:
            log.error("pending_prompts.json is not a JSON list, moved to %s",
                      set_aside_corrupt(config.PENDING_PROMPTS_FILE))
        except OSError:
            log.exception("pending_prompts.json is not a JSON list and could not be moved aside")
        return []
    out: list[PendingPrompt] = []
    for item in data:
        try:
            out.append(PendingPrompt.from_json(item))
        except Exception:
            log.warning("Skipping malformed pending entry: %r", item)
    return out


def clear_persisted_file() -> None:
    """Delete the on-disk file, once its entries are in the restart queue."""
    try:
        config.PENDING_PROMPTS_FILE.unlink(missing_ok=True)
    except OSError:
        log.exception("Could not remove %s, its messages may run again after the next restart",
                      config.PENDING_PROMPTS_FILE.name)
