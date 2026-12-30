"""What a reboot left waiting, kept in the usage queue's file.

A message or button press that arrives while the bot drains for a reboot is
written to ``config.USAGE_QUEUE_FILE`` with ``lane: "drain"``. The usage queue's
releaser (``bot/discord/usage_gate.py``) starts it once the bot is back, one at a
time, and an entry leaves the file only at that moment. There is one file and one
releaser on purpose: see ``docs/design/drain-queue.md``.

Every function here is synchronous with no await, so each one is atomic on the
event loop. That is what lets the runner append without ``_usage_queue_lock``:
code that holds the lock never awaits between its read and its write.

``lane: "brake"`` is the third lane: a start the weekly usage brake holds
(``docs/design/weekly-brake.md``). Same file, same releaser, and it goes only
while the brake is open.
"""

from __future__ import annotations

import hashlib
import json
import logging
import uuid
from dataclasses import asdict
from datetime import datetime, timezone
from pathlib import Path
from typing import TYPE_CHECKING, NamedTuple

from bot import config
from bot.engine.turn_lock import HELD
from bot.fsutil import atomic_write_json, set_aside_corrupt
from bot.platform.base import HUMAN_SOURCES, UNATTENDED_SOURCES

if TYPE_CHECKING:
    from bot.engine.pending import PendingPrompt

log = logging.getLogger(__name__)

DRAIN_LANE = "drain"
BRAKE_LANE = "brake"


class RestartImport(NamedTuple):
    """The waiting prompts the previous process left, by what became of them."""

    imported: list[PendingPrompt]   # in the queue now, will run
    leftovers: list[PendingPrompt]  # not kept, their cards say so


def _read_entries(path: Path) -> list[dict]:
    """The entries in one queue file. ``[]`` when there is none.

    A file that is not a JSON list is moved aside, never overwritten. Raises
    ``OSError`` when the file is there but cannot be read or moved, so a caller
    about to write does not replace entries it never saw.
    """
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return []
    except ValueError:  # bad JSON or bad UTF-8
        data = None
    if not isinstance(data, list):
        log.error("%s is not a readable queue, moved to %s", path.name, set_aside_corrupt(path))
        return []
    entries = [e for e in data if isinstance(e, dict)]
    if len(entries) < len(data):
        log.error("%s: ignoring %d entries that are not objects", path.name, len(data) - len(entries))
    return entries


def read_queue() -> list[dict]:
    """Every entry in the queue file, all lanes. See ``_read_entries``."""
    return _read_entries(config.USAGE_QUEUE_FILE)


def write_queue(entries: list[dict]) -> None:
    atomic_write_json(config.USAGE_QUEUE_FILE, entries, ensure_ascii=False)


def take(qid: str) -> dict | None:
    """Take one entry out of the file. None when it already left.

    Read and written with no await in between, like every other change to the file,
    so of two taps, or a tap and a release, one gets the entry.
    """
    entries = read_queue()
    for i, entry in enumerate(entries):
        if entry.get("qid") == qid:
            write_queue(entries[:i] + entries[i + 1:])
            return entry
    return None


def mark(qid: str, **fields) -> dict | None:
    """Change one entry in place. None when it already left."""
    entries = read_queue()
    for entry in entries:
        if entry.get("qid") == qid:
            entry.update(fields)
            write_queue(entries)
            return entry
    return None


def _as_drain_entry(entry: dict, now_iso: str) -> dict:
    out = {**entry, "lane": DRAIN_LANE, "status": "queued", "run_at": now_iso, "created_at": now_iso}
    out.setdefault("qid", uuid.uuid4().hex[:8])
    out.setdefault("type", "text")
    return out


def append_drain_entry(entry: dict) -> None:
    """Add one entry to the drain lane. Raises when it could not be saved."""
    entries = read_queue()
    entries.append(_as_drain_entry(entry, datetime.now(timezone.utc).isoformat()))
    write_queue(entries)


def is_drain(entry: dict) -> bool:
    return entry.get("lane") == DRAIN_LANE


def is_brake(entry: dict) -> bool:
    return entry.get("lane") == BRAKE_LANE


def waits_for_brake(entry: dict) -> bool:
    """Does the weekly brake decide when this entry goes?

    Everything in its own lane, and an unattended turn a reboot left waiting: a
    restart is no way past the brake.
    """
    return is_brake(entry) or (
        is_drain(entry) and (
            entry.get("source") in UNATTENDED_SOURCES
            if entry.get("type", "text") == "text" else
            entry.get("type") == "step" and bool(entry.get("unattended"))
        )
    )


def append_brake_entry(entry: dict) -> dict:
    """Hold one start in the brake lane and return it as saved.

    Raises when it could not be saved, and the caller then starts the work
    instead of losing it.
    """
    now_iso = datetime.now(timezone.utc).isoformat()
    saved = {
        "qid": uuid.uuid4().hex[:8], "type": "text", **entry,
        "lane": BRAKE_LANE, "status": "queued", "run_at": now_iso, "created_at": now_iso,
    }
    entries = read_queue()
    entries.append(saved)
    write_queue(entries)
    return saved


def set_message_id(qid: str, message_id: str) -> None:
    """Remember which card belongs to an entry. Nothing when it already left."""
    mark(qid, message_id=message_id)


def _is_held_chain(entry: dict) -> bool:
    return is_brake(entry) and entry.get("type") == "chain"


def drop_held_chains(session_id: str) -> list[dict]:
    """Take a session's held chain out, because a newer request replaces it.

    The rule ``_pending_chains`` has. Never raises: the newer chain goes on, and
    the release of the old one sees that it came later.
    """
    try:
        entries = read_queue()
        dropped = [e for e in entries if _is_held_chain(e) and e.get("session_id") == session_id]
        if dropped:
            write_queue([e for e in entries if e not in dropped])
        return dropped
    except OSError:
        log.exception("Usage queue: could not drop the held chain of %s", session_id)
        return []


def held_channels() -> set[str]:
    """Threads with a start the brake decides on. Empty when it cannot be read."""
    try:
        return {str(e.get("channel_id")) for e in read_queue() if waits_for_brake(e)}
    except OSError:
        log.exception("Usage queue: could not read what the weekly brake holds")
        return set()


def held_chain_sources() -> set[str]:
    """Instances a held chain still needs, so pruning leaves them alone."""
    try:
        return {str(e.get("source_id")) for e in read_queue() if _is_held_chain(e)}
    except OSError:
        log.exception("Usage queue: could not read the held chains")
        return set()


def drain_callback_channels(entries: list[dict]) -> set[str]:
    """Threads with a button press waiting.

    That press replays the thread's step, so boot recovery must not also resume
    its chain. A waiting text message does not count: it answers the person and
    leaves the chain where it was.
    """
    return {
        str(e["channel_id"]) for e in entries
        if is_drain(e) and e.get("type") == "callback" and e.get("channel_id")
    }


def replay_source(entry: dict) -> str:
    """The ``ctx.source`` a text entry runs with.

    A wake stays a wake, so it keeps its unattended treatment. What a person
    typed or tapped becomes "replay": its text is the composed prompt by now, and
    counting it as new words from the owner would log it as theirs and reset the
    spawn-wave cap a second time.
    """
    source = entry.get("source") if is_drain(entry) or is_brake(entry) else None
    return "replay" if not source or source in HUMAN_SOURCES else source


# --- Boot -------------------------------------------------------------------


def _read_old_file() -> list[dict]:
    """``data/drain_queue.json``, written by versions before the shared file."""
    out = []
    for i, entry in enumerate(_read_entries(config.DRAIN_QUEUE_FILE)):
        # The same id on every read, so a file imported twice adds nothing.
        content = json.dumps([i, entry], sort_keys=True)
        out.append({**entry, "qid": "d-" + hashlib.sha256(content.encode()).hexdigest()[:12]})
    return out


def pending_qid(prompt: PendingPrompt) -> str:
    return f"p-{prompt.id}"


def _from_pending(p: PendingPrompt) -> dict:
    return {
        "qid": pending_qid(p),
        "type": "text",
        "channel_id": p.channel_id,
        "platform": p.platform,
        "prompt": p.prompt_text,
        "repo_name": p.repo_name,
        "user_id": p.user_id,
        "user_name": p.user_name,
        "is_owner": p.is_owner,
        "source": p.source,
        # Its "Queued" card, which the release edits.
        "message_id": p.message_id,
        "continues": p.continues,
        # Keeps the uploads from the reaper until the message runs.
        "image_paths": list(p.image_paths),
        **({"own": asdict(p.own)} if p.own else {}),
    }


def import_restart_entries() -> RestartImport:
    """Bring what the previous process left waiting into the queue. Boot only.

    Runs before Discord starts: the releaser may take an entry as soon as Discord
    is ready, and the first message to wait behind a busy thread overwrites the
    pending-prompts file.

    Order matters twice. Waiting prompts go after the old file's entries, because
    a thread's lock is first come first served and what still waited is newer than
    what that thread had already queued. The queue is written before the sources
    are removed, so a crash in between leaves duplicates (dropped by id on the
    next boot) and never a loss.

    Never raises: a broken queue must not keep the bot down.
    """
    from bot.engine import pending as pending_mod

    waiting: list[PendingPrompt] = []
    try:
        waiting = pending_mod.load_from_disk()
        # A button press waiting behind a busy thread is not imported: one replayed
        # step would make boot recovery skip that thread's whole chain.
        # Nor one that was being changed: neither its old words nor its new ones
        # are what the owner wants to be sent.
        texts = [p for p in waiting
                 if not p.callback_action and p.prompt_text and p.state != HELD]
        # What was sent now goes first, as it would have.
        texts.sort(key=lambda p: -p.first)
        old = _read_old_file()

        entries = read_queue()
        known = {e.get("qid") for e in entries}
        now_iso = datetime.now(timezone.utc).isoformat()
        fresh = [
            _as_drain_entry(e, now_iso)
            for e in old + [_from_pending(p) for p in texts] if e["qid"] not in known
        ]
        if fresh:
            entries.extend(fresh)
            write_queue(entries)
    except Exception:
        # The old file stays for the next boot. The waiting prompts cannot: the
        # first new one overwrites their file, so their cards say they are lost.
        log.exception("Restart queue: could not import what was waiting")
        pending_mod.clear_persisted_file()
        return RestartImport([], waiting)

    try:
        config.DRAIN_QUEUE_FILE.unlink(missing_ok=True)
    except OSError:
        log.exception("Could not remove %s, its messages may run again after the next restart",
                      config.DRAIN_QUEUE_FILE.name)
    if waiting:
        pending_mod.clear_persisted_file()

    drain = [e for e in entries if is_drain(e)]
    if drain:
        log.info(
            "Restart queue: %d waiting (%d buttons), imported %d from the old file "
            "and %d waiting prompts",
            len(drain), sum(e.get("type") == "callback" for e in drain), len(old), len(texts),
        )
    return RestartImport(texts, [p for p in waiting if p not in texts])


def waiting_button_channels() -> set[str]:
    """``drain_callback_channels`` of the file, for boot: a failed read is logged."""
    try:
        return drain_callback_channels(read_queue())
    except OSError:
        log.exception("Restart queue: could not read the waiting button presses")
        return set()
