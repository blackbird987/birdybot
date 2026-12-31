"""The /suggest directive: a reply the owner can send as it is or change first.

An answer whose next message is easy to guess can carry that message::

    [BOT_CMD: /suggest]
    ~~~suggest
    Go, and leave the old button in
    ~~~

It shows in one place only: grey, in the empty message field of the own app. A tap
puts it in the field, and sending stays a second step. Discord, a ping, a summary and
the end card know nothing of it.

Only this directive offers one: nothing is ever read from an answer's prose
(``study/findings``, "scanning reply prose to arm a wake misfired"). It belongs to the
answer it came with, so it is gone when any later turn in the thread starts.

Sandboxed and guest sessions may offer one, for the reason they may offer choices: it
does nothing but stand in a field, and what the owner sends is their own message.

Design note: ``docs/design/suggested-reply.md``. Harness: ``scripts/test_suggest.py``.
"""

from __future__ import annotations

import logging
import re
import secrets
import time
from collections.abc import Mapping
from dataclasses import dataclass

from bot.claude.types import NOT_A_TURN
from bot.engine.directives import choices
from bot.engine.repo_cmds import reads_like_repo_command
from bot.platform.redact import redact_secrets
from bot.store import event_log
from bot.textutil import find_tilde_block, mask_tilde_bodies

log = logging.getLogger(__name__)

SOURCE = "suggested_reply"   # the ``ctx.source`` of one that was sent as it stood
MAX_CHARS = 90
# One nobody used for a week is about something else by now.
TTL_SECONDS = choices.OFFER_TTL_SECONDS

_SUGGEST_RE = re.compile(r"\[BOT_CMD:\s*/suggest\b([^\]]*)\]")


@dataclass(frozen=True)
class Parsed:
    text: str | None = None
    refused: str | None = None   # why a directive that was there offers nothing


def _problem(text: str) -> str | None:
    if len(text) > MAX_CHARS:
        return f"longer than {MAX_CHARS} characters"
    if text[0] in "/!":
        return "starts like a command"
    if "[BOT_CMD" in text or "~~~" in text:
        return "contains directive syntax"
    if reads_like_repo_command(text):
        return "reads like a repo command"
    if redact_secrets(text) != text:
        return "has something secret in it"
    return None


def parse(result_text: str, *, chain_active: bool = False) -> Parsed:
    """Read the answer's /suggest directive, if any. Pure: no store, no I/O."""
    if not result_text or "/suggest" not in result_text:
        return Parsed()
    scan = mask_tilde_bodies(result_text)
    matches = choices._live_matches(scan, _SUGGEST_RE)
    if not matches:
        return Parsed()
    if chain_active:
        return Parsed(refused="chain running")
    if choices._live_matches(scan, choices._HANDOFF_RE):
        return Parsed(refused="reply hands off to /chain or /spawn")
    if choices.has_choices_directive(result_text):
        return Parsed(refused="the reply offers choices")
    if len(matches) > 1:
        return Parsed(refused="more than one")
    if matches[0].group(1).strip():
        return Parsed(refused="arguments")
    span = find_tilde_block(result_text, "suggest", matches[0].end(), len(result_text))
    lines = [line.strip() for line in result_text[span[0]:span[1]].splitlines()] if span else []
    lines = [line for line in lines if line]
    if len(lines) != 1:
        return Parsed(refused="more than one line" if lines else "no body")
    problem = _problem(lines[0])
    return Parsed(refused=problem) if problem else Parsed(lines[0])


def prepare(ctx, inst, raw_text: str | None) -> str | None:
    """The reply this answer suggests, or None. Fails open to None. What was left out
    is in the log and not in the thread: the owner misses nothing they were told of."""
    try:
        parsed = parse(raw_text or "", chain_active=choices.chain_active(ctx.store, inst.session_id))
    except Exception:
        log.exception("Could not parse /suggest for %s", inst.id)
        return None
    if parsed.refused:
        log.info("Suggested reply of %s left out: %s", inst.id, parsed.refused)
    return parsed.text


def offer(ctx, inst, text: str) -> None:
    """Keep the reply for the app. Call it once the answer is in the thread."""
    put = getattr(ctx.store, "put_suggestion", None)
    if put is None:
        return
    entry = {"id": secrets.token_urlsafe(12), "text": text, "run": inst.id, "at": time.time()}
    try:
        for tid, old in ctx.store.list_suggestions().items():
            if not _whole(old) or entry["at"] - old["at"] > TTL_SECONDS:
                ctx.store.pop_suggestion(tid)
        put(ctx.channel_id, entry)
    except Exception:
        log.warning("Could not store the suggested reply for %s", ctx.channel_id, exc_info=True)
        return
    event_log.record("suggested", ctx.channel_id, text, instance_id=inst.id, data={"id": entry["id"]})


def retire(store, thread_id: str | None) -> None:
    """A later turn starts, or a message is on its way to one. No await."""
    pop = getattr(store, "pop_suggestion", None)
    if pop is None or not thread_id:
        return
    try:
        pop(thread_id)
    except Exception:
        log.debug("Could not drop the suggested reply for %s", thread_id, exc_info=True)


def offered(store, *, now: float | None = None) -> dict[str, dict]:
    """The replies that stand, by thread.

    ``retire`` drops them in time. This asks once more whether the run is still the
    thread's last turn, because a state file can be older than what happened: a crash
    loses up to a minute of it, and an older version of the bot never retires one.
    """
    kept = store.list_suggestions() if hasattr(store, "list_suggestions") else {}
    now = time.time() if now is None else now
    kept = {tid: entry for tid, entry in kept.items() if _whole(entry) and 0 <= now - entry["at"] <= TTL_SECONDS}
    if not kept:
        return {}
    newest: dict[str, str] = {}
    for run in store.list_instances(all_=True):   # newest first
        if run.channel_id in kept and run.origin not in NOT_A_TURN and not run.nothing_new:
            newest.setdefault(run.channel_id, run.id)
    return {tid: dict(entry) for tid, entry in kept.items() if newest.get(tid) == entry["run"]}


def _whole(entry: object) -> bool:
    return (isinstance(entry, Mapping) and all(isinstance(entry.get(k), str) for k in ("id", "text", "run"))
            and isinstance(entry.get("at"), (int, float)))


def current(store, thread_id: str) -> dict | None:
    return offered(store).get(str(thread_id))


def answered(entry: Mapping | None, typed: str, *, began: str | None) -> str | None:
    """How a message from the app answers what stood in the field: ``as_it_was``,
    ``changed`` or ``not``, None when there was nothing. ``typed`` is all there is in the
    message, or empty when it has more than words. ``began``: the id of the suggestion the app says it was
    made from, and only that one counts as changed."""
    if entry is None:
        return None
    if typed and typed.split() == entry["text"].split():
        return "as_it_was"
    return "changed" if began == entry["id"] else "not"
