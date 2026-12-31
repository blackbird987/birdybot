"""What the bot knows about where a session stands, for its own "Where are we?".

The session remembers what was said, and the bot knows what is true now: a chain
that paused, a timer, a branch nobody merged, a helper still at work. These facts
are read at the moment of the tap, from where each of them lives, and go into the
prompt as data. See docs/design/tldr.md.
"""

from __future__ import annotations

import asyncio
import json
import logging
import time
from collections.abc import Iterable
from typing import Any

from bot import config
from bot.engine import fresh_start, still_to_come, waiting
from bot.engine.branch_actions import branches_in_flight
from bot.engine.chain_git import unmerged_branch

log = logging.getLogger(__name__)

TEXT_CHARS = 200
OF_EACH = 8

Fact = dict[str, Any]


async def prompt(store, runner, thread_id: str, session_id: str | None) -> str:  # noqa: ANN001
    """The prompt with the facts of this moment in it."""
    now = await facts(store, runner, thread_id, session_id)
    return config.WHERE_PROMPT.replace(config.WHERE_SLOT, "\n".join(as_lines(now)))


async def facts(store, runner, thread_id: str, session_id: str | None) -> list[Fact]:  # noqa: ANN001
    """Named facts, never sentences that could be taken for an order. One that
    could not be read is said to be unknown, or its absence would read as "nothing"."""
    thread_id = str(thread_id)
    idx = waiting.index_from_store(store)
    git = waiting.GitReader()

    def coming() -> list[Fact]:
        return [{"what": c.words, "waits_for_the_owner": c.owner}
                for c in still_to_come.of_session(store, runner, thread_id, session_id)]

    def children() -> list[Fact]:
        return [{"title": ref.topic} for ref in idx.threads.values()
                if ref.parent_thread_id == thread_id and goes_on(store, runner, ref)]

    def asks() -> list[Fact]:
        found: list[waiting.WaitingItem] = []
        put_off: list[waiting.WaitingItem] = []
        waiting.collect(store, idx, git=git, every=found, snoozed=put_off, inbox_for=2 * waiting.DAY)
        return [
            {"what": waiting.KIND_BY_NAME[it.kind].header, "about": it.detail, **({"put_off": True} if off else {})}
            for off, items in ((False, found), (True, put_off)) for it in items
            # That the last word was the session's own is no news to it.
            if it.thread_id == thread_id and it.kind in waiting.KIND_BY_NAME and it.kind != "your_turn"
        ]

    runs, merging = fresh_start.runs(store), branches_in_flight()

    def branch() -> list[Fact]:
        run = unmerged_branch(session_id, runs, git.ahead)
        return [{"branch": run.branch, "into": run.original_branch,
                 "being_merged_now": (run.repo_name or "", run.branch) in merging}] if run else []

    # The first two read what the loop changes, the others may ask git.
    read = {
        "still_to_come": _told("still_to_come", coming),
        "helper_still_at_work": _told("helper_still_at_work", children),
        "waits_for_the_owner": await asyncio.to_thread(_told, "waits_for_the_owner", asks),
        "not_merged_yet": await asyncio.to_thread(_told, "not_merged_yet", branch),
    }
    return [{"fact": "time_now", "utc": time.strftime("%Y-%m-%d %H:%M", time.gmtime())},
            *(fact for some in read.values() for fact in some)]


def goes_on(store, runner, ref: waiting.ThreadRef) -> bool:  # noqa: ANN001
    return (still_to_come.at_work(ref.thread_id, ref.session_id)
            or bool(still_to_come.of_session(store, runner, ref.thread_id, ref.session_id)))


def _told(name: str, read) -> list[Fact]:  # noqa: ANN001
    try:
        found = read()
    except Exception:
        log.warning("Where are we: %s could not be read", name, exc_info=True)
        return [{"fact": name, "unknown": "the bot could not read this just now"}]
    if not found:
        return [{"fact": name, "none": True}]
    left = len(found) - OF_EACH
    return [{"fact": name, **one} for one in found[:OF_EACH]] + ([{"fact": name, "and_more": left}] if left > 0 else [])


def as_lines(found: Iterable[Fact]) -> list[str]:
    """One line of JSON each. Titles and reasons are other people's words, so they
    are redacted, then cut, and can't end their line."""
    return [json.dumps({k: waiting.one_line(v, TEXT_CHARS) if isinstance(v, str) else v for k, v in one.items()},
                       ensure_ascii=False) for one in found]
