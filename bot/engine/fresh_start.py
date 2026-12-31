"""Going on in a new session with a summary of the old one.

A conversation that is nearly full is summarized by the CLI itself, when that
suits the CLI. This is the owner's own way: the old session writes what a new one
needs, and the next message starts that new one.

The only reader and writer of one key of ``platform_state["discord"]``:

    fresh_starts  {thread_id: {"record": {"old", "at", "summary"},
                               "earlier": [session ids], "run": instance id}}

``record`` is there from the summary until a run has a session of its own. The
thread keeps its old session until then, so dropping the record is the way back.
``earlier`` are the sessions the thread had before, because its runs, its chain
and its branch carry those ids. ``run`` is the run that took over last.

A key of its own next to ``forum_projects`` for the reason ``owner_marks`` is
one: an earlier version of the bot keeps it and does nothing with it.
See docs/design/context-overflow.md, "Starting fresh".
"""

from __future__ import annotations

import asyncio
import logging
import secrets
from collections.abc import Callable
from dataclasses import dataclass, replace

from bot import config, secret_detect, vault
from bot.claude.models import NEARLY_FULL, context_fullness
from bot.textutil import without_directives

log = logging.getLogger(__name__)

PLATFORM = "discord"
KEY = "fresh_starts"

SUMMARY_CHARS = 24_000
EARLIER_KEPT = 10

NOT_MERGED = "Its work is not merged yet. Merge or discard it first."


@dataclass(frozen=True, slots=True)
class Record:
    old: str          # the session that wrote it
    at: str           # when the run that wrote it was made, as Instance.created_at
    summary: str


# --- The record -----------------------------------------------------------------


def _raw(store) -> dict:  # noqa: ANN001
    read = getattr(store, "get_platform_state", None)  # a reader of copies has no store
    state = read(PLATFORM) if read else None
    raw = state.get(KEY) if isinstance(state, dict) else None
    return raw if isinstance(raw, dict) else {}


def _entry(store, thread_id: str | None) -> dict:  # noqa: ANN001
    entry = _raw(store).get(str(thread_id)) if thread_id else None
    return entry if isinstance(entry, dict) else {}


def _write(store, thread_id: str, entry: dict, *, persist: bool) -> None:  # noqa: ANN001
    state = store.get_platform_state(PLATFORM)
    entries = dict(_raw(store))
    if entry:
        entries[str(thread_id)] = entry
    else:
        entries.pop(str(thread_id), None)
    state[KEY] = entries
    store.set_platform_state(PLATFORM, state, persist=persist)


def _record(entry: dict) -> Record | None:
    raw = entry.get("record")
    if not isinstance(raw, dict):
        return None
    values = [raw.get(k) for k in ("old", "at", "summary")]
    return Record(*values) if all(isinstance(v, str) and v for v in values) else None


def waiting(store, thread_id: str | None, session_id: str | None, *, besides: str = "") -> Record | None:  # noqa: ANN001
    """The summary the next message of this thread starts a new session with.

    It counts only while nothing happened in the old session after it: it would
    leave out what did. A run that was to start the new session and died before
    it had one is not such a turn, and ``besides`` is the run that asks.
    """
    record = _record(_entry(store, thread_id))
    if record is None or not session_id or record.old != session_id:
        return None
    for run in store.work_runs(str(thread_id), session_id).turns:
        if run.id == besides or (run.fresh_from == record.old and not run.session_id):
            continue
        if (run.created_at or "") > record.at:
            return None
    return record


def drop(store, thread_id: str, *, persist: bool = True) -> bool:  # noqa: ANN001
    """The way back: the next message goes to the old session. False when there
    was nothing to drop."""
    entry = dict(_entry(store, thread_id))
    if entry.pop("record", None) is None:
        return False
    _write(store, thread_id, entry, persist=persist)
    return True


def forget(store, thread_id: str, *, persist: bool = False) -> None:  # noqa: ANN001
    """The thread is gone, or was reset. Whoever did that saves it."""
    if _entry(store, thread_id):
        _write(store, thread_id, {}, persist=persist)


def take_over(store, thread_id: str, inst, new: str | None, current: str | None, *, persist: bool = True) -> bool:  # noqa: ANN001
    """Whether ``new``, the session ``inst`` is in, takes the place of ``current``
    on the thread. Then this is written down here, and the caller sets it there.

    Only for a run that was started to do so, and only in the place of the session
    it was to replace. The same run may do it again: it goes on in another session
    when its first one can't be used.
    """
    if not new or new == current or not inst.fresh_from:
        return False
    entry = _entry(store, thread_id)
    first = inst.fresh_from == current and waiting(store, thread_id, current, besides=inst.id) is not None
    if not (first or (entry.get("run") == inst.id and current)):
        return False
    earlier = [e for e in entry.get("earlier") or [] if isinstance(e, str) and e not in (current, new)]
    _write(store, thread_id, {"earlier": [*earlier, current][-EARLIER_KEPT:], "run": inst.id}, persist=persist)
    log.info("Thread %s goes on in session %s, started fresh by %s", thread_id, new[:12], inst.id)
    return True


# --- One thread, several sessions -------------------------------------------------


def later_ids(store) -> dict[str, str]:  # noqa: ANN001
    """The session a thread is in now, by each one it was in before.

    What finds a thread's work by session has to ask this, or the build of before
    the fresh start is nobody's any more.
    """
    entries = {tid: e["earlier"] for tid, e in list(_raw(store).items())
               if isinstance(e, dict) and isinstance(e.get("earlier"), list)}
    if not entries:
        return {}
    projects = (store.get_platform_state(PLATFORM) or {}).get("forum_projects")
    found: dict[str, str] = {}
    for project in list((projects if isinstance(projects, dict) else {}).values()):
        threads = project.get("threads") if isinstance(project, dict) else None
        for tid in entries.keys() & (threads or {}).keys():
            info = threads[tid]
            now = info.get("session_id") if isinstance(info, dict) else None
            if now:
                found |= {e: now for e in entries[tid] if isinstance(e, str) and e != now}
    return found


def current(store) -> Callable[[str | None], str | None]:  # noqa: ANN001
    """Any session id as the one its thread is in now."""
    later = later_ids(store)
    return lambda session_id: later.get(session_id, session_id) if session_id else session_id


def runs(store) -> list:  # noqa: ANN001
    """Every run, newest first, each under the session its thread is in now. One
    that differs is a copy: to read, never to change."""
    every = store.list_instances(all_=True)
    later = later_ids(store)
    if not later:
        return every

    def placed(run):  # noqa: ANN001, ANN202
        # A run has its session at its end. One that started fresh is on its thread before.
        said = run.session_id or (run.live_session_id if run.fresh_from else None)
        now = later.get(said, said) if said else said
        return run if now == run.session_id else replace(run, session_id=now)

    return [placed(run) for run in every]


# --- When, and when not -----------------------------------------------------------


def nearly_full(store) -> set[str]:  # noqa: ANN001
    """The sessions whose newest run that says how much is in the conversation puts
    it close to where the CLI summarizes it by itself. By the session a run was in:
    what a new one inherits of the old is not in its conversation."""
    newest: dict = {}
    for run in store.list_instances(all_=True):
        if run.session_id and run.context_tokens:
            newest.setdefault(run.session_id, run)
    return {sid for sid, run in newest.items() if NEARLY_FULL <= context_fullness(
        run.context_tokens, run.context_model or run.model, run.repo_path)}


def why_not_now(store, runner, thread_id: str, session_id: str | None, threads=None) -> str | None:  # noqa: ANN001
    """Why this session can't be left behind now, in one sentence, from what the
    bot has in memory. None when nothing there speaks against it. ``threads`` is the
    ``ThreadIndex``, for whoever asks about many."""
    from bot.engine import still_to_come, where
    from bot.engine import waiting as needs_you
    from bot.engine.directives import choices
    if not session_id:
        return "This session has no conversation yet."
    coming = still_to_come.of_session(store, runner, thread_id, session_id)
    if coming:
        return f"Something is still coming here: {coming[0].words}."
    if str(thread_id) in choices.open_offers(store):
        return "A question with buttons is still open here. Answer it first."
    for ref in (threads or needs_you.index_from_store(store)).threads.values():
        if ref.parent_thread_id == str(thread_id) and where.goes_on(store, runner, ref):
            return "A session it started is still at work and reports back here."
    return None


async def why_not(store, runner, thread_id: str, session_id: str | None) -> str | None:  # noqa: ANN001
    """All of it, with what only git can say."""
    from bot.engine.chain_git import unmerged_branch
    from bot.engine.waiting import GitReader
    reason = why_not_now(store, runner, thread_id, session_id)
    if reason:
        return reason
    try:
        branch = await asyncio.to_thread(unmerged_branch, session_id, runs(store), GitReader().ahead)
    except Exception:
        log.warning("Start fresh in %s: git could not be read", thread_id, exc_info=True)
        return "The bot could not see whether all work here is merged."
    return NOT_MERGED if branch else None


async def settle(ctx, inst, result) -> str:  # noqa: ANN001
    """After the summary: the next message starts the new session, if nothing came
    up meanwhile. Returns the line that goes under the summary."""
    summary = (result.result_text or "").strip()
    if result.is_error or result.needs_input or not summary:
        return "Nothing changed: there is no summary to start with."
    if current(ctx.store)(inst.session_id) != inst.session_id:
        return "Nothing changed: this thread went on in a newer conversation already."
    reason = await why_not(ctx.store, ctx.runner, ctx.channel_id, inst.session_id)
    if reason:
        return f"Nothing changed, this conversation goes on. {reason}"
    entry = dict(_entry(ctx.store, ctx.channel_id))
    entry["record"] = {"old": inst.session_id, "at": inst.created_at, "summary": _clean(summary)[:SUMMARY_CHARS]}
    _write(ctx.store, ctx.channel_id, entry, persist=True)
    return "The next message here starts a new conversation, with this summary as its background."


# --- What the new session gets ------------------------------------------------------


def _clean(text: str) -> str:
    return secret_detect.scrub(vault.strip_literals(without_directives(text)))


def prompt_with(record: Record, prompt: str) -> str:
    """The message with the summary in front of it, fenced and framed as every
    other briefing (config.prime_preamble)."""
    nonce = secrets.token_hex(8)
    said = _clean(record.summary).replace(nonce, "").replace("PRIOR-", "PRIOR_")
    return (f"{config.prime_preamble(config.PRIME_SITUATION_FRESH)}\n\nNONCE: {nonce}\n"
            f"<<<PRIOR-{nonce} kind=summary\n{said}\nPRIOR-{nonce}>>>\n\n---\n\n{prompt}")
