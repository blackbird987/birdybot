"""What each running session is doing at this moment, for the coming app.

In memory only: nothing here is written to a file, to state.json or to the
event log. A restart starts empty, which is right, because no run survives one.

Which sessions run is the runner's knowledge, not this module's. An entry is
added when a run starts and removed when it ends, and ``begin`` and
``snapshot`` drop whatever the runner no longer tracks. That covers the ends
that skip the run's own ``finally``: a force-cleared task, a kill that had to
give up waiting. The runner also tracks ids that never get an entry (a chain
between two steps, a scheduled run outside a thread). They are not made up
here: the server joins those from the store.

Rules:

- Nothing raises into a run. A failure is logged by its type alone, because the
  message of an exception can quote the text it failed on.
- Text is redacted first and cut to length after. The other way round, a key
  that sits across the cut would lose the part the filter recognises.
- Text the filter fails on is not kept, and neither is the line it would have
  replaced.

Design note: ``docs/design/event-log.md``, "Live state". Harness:
``scripts/test_live_state.py``.
"""

from __future__ import annotations

import functools
import logging
import re
import time
from collections.abc import Callable
from dataclasses import dataclass, replace
from typing import TYPE_CHECKING, Any

from bot import config
from bot.claude.types import InstanceOrigin
from bot.engine.waiting import one_line

if TYPE_CHECKING:
    from bot.claude.types import Instance

log = logging.getLogger(__name__)

HEADLINE_CHARS = 100
ACTIVITY_CHARS = 160

# Runs whose prompt is somebody's own request. Every other prompt is written by
# the bot, and its first line says nothing about the work.
_OWN_WORDS = frozenset({InstanceOrigin.DIRECT, InstanceOrigin.BG, InstanceOrigin.RETRY})
_STEP_LABELS = {
    InstanceOrigin.PLAN: "Writing a plan",
    InstanceOrigin.REVIEW_PLAN: "Reviewing the plan",
    InstanceOrigin.APPLY_REVISIONS: "Revising the plan",
    InstanceOrigin.PLAN_CHECK: "Checking the plan",
    InstanceOrigin.PLAN_CHECK_APPLY: "Revising the plan",
    InstanceOrigin.BUILD: "Building",
    InstanceOrigin.BUILD_AND_SHIP: "Building",
    InstanceOrigin.REVIEW_CODE: "Reviewing the code",
    InstanceOrigin.SENSOR_FIX: "Fixing failed checks",
    InstanceOrigin.VERIFY: "Testing the change",
    InstanceOrigin.VERIFY_RELEASE: "Checking the release notes",
    InstanceOrigin.COMMIT: "Committing",
    InstanceOrigin.DONE: "Finishing up",
    InstanceOrigin.RELEASE: "Preparing a release",
    InstanceOrigin.RESOLVE_MERGE: "Resolving a merge conflict",
    InstanceOrigin.TLDR: "Writing a short summary",
    InstanceOrigin.WHERE: "Looking up where it stands",
    InstanceOrigin.FRESH_SUMMARY: "Writing a summary to start fresh with",
    InstanceOrigin.RECAP: "Writing the end card",
    InstanceOrigin.JUDGE: "Judging finished work",
    InstanceOrigin.STEPBACK: "Looking at recent work",
    InstanceOrigin.PROMPT_REVIEW: "Reviewing the bot's prompts",
    InstanceOrigin.PEER_ANSWER: "Answering the other machine",
    InstanceOrigin.PEER_DELIVERY: "Passing on an answer",
}
# The end of the quoted history config.prime_preamble puts in front of a
# prompt. Quoted text cannot hold a fence, so the first match is the real one.
_PRIMED_END = re.compile(r"PRIOR-[0-9a-f]{16}>>>\s*\n---\n")


@dataclass(slots=True)
class LiveEntry:
    """One running session, shaped for ``LiveSession`` in app/contract/api.ts."""
    instance_id: str
    thread_id: str
    repo: str
    headline: str               # what it works on
    activity: str               # what it does right now
    started_at: float           # epoch seconds
    context_pct: int | None     # of the context window, 0-100
    stalled: bool


_entries: dict[str, LiveEntry] = {}


def _never_raises(default: Callable[[], Any]) -> Callable:
    def wrap(fn: Callable) -> Callable:
        @functools.wraps(fn)
        def safe(*args: Any, **kwargs: Any) -> Any:
            try:
                return fn(*args, **kwargs)
            except Exception as exc:
                log.warning("Live state: %s failed (%s)", fn.__name__, type(exc).__name__)
                return default()
        return safe
    return wrap


def _safe_text(text: str, limit: int) -> str:
    """One clean line, or nothing when the filter fails."""
    try:
        return one_line(text, limit)
    except Exception as exc:
        log.warning("Live state: text not kept (%s)", type(exc).__name__)
        return ""


def _headline(inst: Instance) -> str:
    origin = inst.origin or InstanceOrigin.DIRECT
    if origin not in _OWN_WORDS:
        return _STEP_LABELS.get(origin) or origin.value.replace("_", " ").capitalize()
    prompt = inst.prompt or ""
    if prompt.startswith(config.PRIME_PREAMBLE_MARKER):
        end = _PRIMED_END.search(prompt)
        prompt = prompt[end.end():] if end else ""
    return _safe_text(prompt, HEADLINE_CHARS)


def _tracked(runner: Any) -> frozenset[str] | None:
    """The ids the runner tracks, or None when it cannot say."""
    try:
        ids = runner.tracked_ids
    except Exception:
        return None
    return ids if isinstance(ids, frozenset) else None


def _sweep(tracked: frozenset[str]) -> None:
    for instance_id in [i for i in _entries if i not in tracked]:
        del _entries[instance_id]


@_never_raises(lambda: None)
def begin(runner: Any, inst: Instance, thread_id: str | None) -> None:
    """A run started. Call it right after ``runner.begin_task``."""
    tracked = _tracked(runner)
    if tracked is not None:
        _sweep(tracked)
    _entries[inst.id] = LiveEntry(
        instance_id=inst.id, thread_id=str(thread_id or ""), repo=inst.repo_name or "",
        headline=_headline(inst), activity="", started_at=time.time(),
        context_pct=None, stalled=False,
    )


@_never_raises(lambda: None)
def progress(instance_id: str, message: str, context_pct: int | None = None) -> None:
    """The run did something. An empty ``message`` only refreshes the context.

    Never adds an entry: an update that arrives after the end is dropped.
    """
    entry = _entries.get(instance_id)
    if entry is None:
        return
    entry.stalled = False
    if context_pct is not None:
        entry.context_pct = context_pct
    if message:
        entry.activity = _safe_text(message, ACTIVITY_CHARS)


@_never_raises(lambda: None)
def stalled(instance_id: str) -> None:
    """The run has been quiet for a while. The next ``progress`` clears it."""
    entry = _entries.get(instance_id)
    if entry is not None:
        entry.stalled = True


@_never_raises(lambda: None)
def end(instance_id: str) -> None:
    """The run is over, however it ended."""
    _entries.pop(instance_id, None)


@_never_raises(list)
def snapshot(runner: Any) -> list[LiveEntry]:
    """Copies of the entries for what runs now, oldest first. Empty when the
    runner cannot say what runs."""
    tracked = _tracked(runner)
    if tracked is None:
        return []
    _sweep(tracked)
    return [replace(e) for e in _entries.values()]
