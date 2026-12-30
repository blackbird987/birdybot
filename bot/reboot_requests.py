"""Restart requests of sessions, and the thread each one belongs to.

A session that wants the bot restarted writes a small JSON file with a reason and
a prompt for afterwards. Every run has a path of its own in its environment, so
the file says who wrote it whichever session ends first. The one fixed file from
before that (``config.REBOOT_REQUEST_FILE``) still works.

A request that waits, a queued one and the note for the next process can each
carry several of these *asks*, one per thread, under ``requests``. The fields
next to it describe the last one, for a version that knows only those.

docs/design/drain-queue.md
"""

from __future__ import annotations

import json
import logging
from datetime import datetime, timedelta, timezone
from pathlib import Path

from bot import config, fsutil
from bot.textutil import parse_iso_utc

log = logging.getLogger(__name__)

# In a session's environment. vault.py reserves it.
REQUEST_VAR = "BOT_REBOOT_REQUEST"

_FIELDS = ("channel_id", "platform", "message", "resume_prompt")
_BETWEEN_PROMPTS = "\n---\n"


def path_for(instance_id: str) -> Path:
    return config.REBOOT_REQUESTS_DIR / f"{instance_id}.json"


def apply_env(env: dict[str, str], instance_id: str | None) -> None:
    """Give a run its own request file, or none: the bot's own environment can
    hold the variable when a session started this process."""
    env.pop(REQUEST_VAR, None)
    if instance_id is None:
        return
    try:
        config.REBOOT_REQUESTS_DIR.mkdir(parents=True, exist_ok=True)
    except OSError:
        log.warning("No folder for restart requests", exc_info=True)
        return
    env[REQUEST_VAR] = str(path_for(instance_id))


def put_off() -> dict:
    """The request that waits until the others are done. Empty for none, and for
    one past ``REBOOT_DEFERRED_TTL_SECS``, which is dropped at the next look."""
    try:
        waiting = json.loads(config.REBOOT_REQUEST_DEFERRED_FILE.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    since = parse_iso_utc(waiting.get("blocked_at")) if isinstance(waiting, dict) else None
    limit = timedelta(seconds=config.REBOOT_DEFERRED_TTL_SECS)
    return waiting if since and datetime.now(timezone.utc) - since <= limit else {}


def longest_wait_min() -> int:
    """Minutes until a deferred reboot goes ahead whatever still runs, for the
    texts that tell somebody. A run that would lose its work gets longer."""
    return max(1, round(
        (config.REBOOT_DEFER_GRACE_SECS + config.REBOOT_HOLD_MAX_SECS) / 60))


def _add(known: str, more: str, between: str) -> str:
    parts = known.split(between) if known else []
    return between.join([*parts, *(p for p in more.split(between) if p and p not in parts)])


def asks(*requests: dict) -> list[dict]:
    """Who asked, in order, one per thread. Prompts of one thread are joined."""
    by_thread: dict[tuple[str, str], dict] = {}
    for request in requests:
        listed = request.get("requests")
        for one in listed if isinstance(listed, list) else [request]:
            if not isinstance(one, dict) or not any(one.get(f) for f in _FIELDS):
                continue
            ask = {f: str(one.get(f) or "") for f in _FIELDS}
            key = (ask["platform"], ask["channel_id"])
            known = by_thread.get(key)
            if known is None:
                by_thread[key] = ask
                continue
            known["message"] = _add(known["message"], ask["message"], "; ")
            known["resume_prompt"] = _add(
                known["resume_prompt"], ask["resume_prompt"], _BETWEEN_PROMPTS)
    return list(by_thread.values())


def resumes(request: dict) -> list[dict]:
    """The asks that name a thread the next process can go back to."""
    return [a for a in asks(request) if a["channel_id"] and a["platform"] == "discord"]


def wants_work_after(request: dict, channel_id: str) -> bool:
    return any(a["resume_prompt"] and a["channel_id"] == channel_id for a in asks(request))


def note_of(requests: list[dict]) -> dict:
    """What the next process reads. The fields at the top are what it was before
    every thread had its own, for an older version that is started on it."""
    who = asks(*requests)
    note = {"channel_id": "", "platform": "", "message": "", "requests": who}
    if not who:
        return note
    message = prompt = ""
    for ask in who:
        message = _add(message, ask["message"], "; ")
        prompt = _add(prompt, ask["resume_prompt"], _BETWEEN_PROMPTS)
    last = who[-1]
    note.update(channel_id=last["channel_id"], platform=last["platform"], message=message)
    if prompt:
        note["resume_prompt"] = prompt
    return note


def undelivered() -> list[dict]:
    """Resumes of the last restart that this process has not sent yet."""
    try:
        note = json.loads(config.REBOOT_MSG_FILE.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    return resumes(note) if isinstance(note, dict) else []


def drop_from_note(channel_id: str, prompt: str) -> None:
    """One resume is about to be sent. The note goes with the last of them.

    Not found: it went out before, or the note is one somebody else wrote.
    """
    try:
        note = json.loads(config.REBOOT_MSG_FILE.read_text(encoding="utf-8"))
        before = asks(note)
        left = [a for a in before if (a["channel_id"], a["resume_prompt"]) != (channel_id, prompt)]
        if len(left) == len(before):
            log.info("The reboot note on disk does not hold this resume, left as it is")
        elif resumes({"requests": left}):
            fsutil.atomic_write_json(config.REBOOT_MSG_FILE, note_of(left))
        else:
            config.REBOOT_MSG_FILE.unlink()
    except FileNotFoundError:
        pass
    except Exception:
        log.warning("Could not update the reboot note", exc_info=True)
