"""What becomes of a run that a stop or a crash of the bot cut off.

The runner says that a run was cut off (``RunResult.interrupted``), or
``StateStore.mark_orphans`` finds it at the next start. ``Instance.mark_cut_off``
then decides if it goes on at all. This module does the rest, once per start and
in one place, so an orderly stop and a crash take the same way:

- ``plan`` runs before Discord starts. A step of a running chain is left to
  ``boot_recovery.resume_interrupted_chains``. Everything else gets one entry in
  the restart queue (``bot/replay_queue.py``).
- ``carry`` ties the run that goes on to the one it carries on. Such a run does
  not go on again when it is cut off too.

The dying process only writes down facts. What to do with them is decided by the
next one, which is there to finish it. See ``docs/design/drain-queue.md``.
"""

from __future__ import annotations

import logging
from datetime import datetime, timedelta, timezone

from bot import config, replay_queue
from bot.claude.runner.session_files import last_line_at
from bot.claude.types import (
    CHAIN_ONLY_ORIGINS, CUT_OFF_ENDS_ORIGINS, CUT_OFF_TWICE_MESSAGE, Instance, InstanceOrigin,
    InstanceStatus,
)
from bot.engine import fresh_start
from bot.platform.base import RequestContext
from bot.textutil import parse_iso_utc

log = logging.getLogger(__name__)

# The same as a chain's (boot_recovery): after two days without the bot, work
# that starts by itself is a surprise and no help.
MAX_AGE = timedelta(hours=48)

GOES_ON_TEXT = "Cut off by a restart of the bot. It goes on by itself."
STOPPED_TEXT = CUT_OFF_TWICE_MESSAGE
CANCELLED_TEXT = "Cut off by a restart of the bot. Going on by itself was cancelled."

# What stands in front of a newer message that takes "carry on" along.
_WITH_NEWER = f"{config.CUT_OFF_NOTE}\n\n{config.CUT_OFF_NEW_MESSAGE}\n\n"

# A line only the CLI's own bookkeeping wrote (a hook, a queue operation) is not
# yet a conversation.
_SPOKEN = frozenset({"user", "assistant"})


def qid_for(instance_id: str) -> str:
    """The queue entry of one cut-off run. The same on every start."""
    return f"cut-{instance_id}"


def has_conversation(inst: Instance) -> bool:
    """Did this run get as far as writing in its session?

    Then its session holds the prompt and everything done since, and can carry
    on. Otherwise only the original message can be sent again. Every copy counts:
    a session can be filed under more than one account and directory.
    """
    started = parse_iso_utc(inst.created_at)
    if not inst.session_id or started is None:
        return False
    for root in config.claude_projects_dirs():
        try:
            copies = list(root.glob(f"*/{inst.session_id}.jsonl"))
        except OSError:
            log.warning("Could not look for session files in %s", root, exc_info=True)
            continue
        for path in copies:
            try:
                last = last_line_at(path, path.stat().st_size, kinds=_SPOKEN)
            except OSError:
                log.warning("Could not read %s", path, exc_info=True)
                continue
            if last and last >= started:
                return True
    return False


# --- A run that carries another one on --------------------------------------


def carry(ctx: RequestContext, new_inst: Instance) -> None:
    """Tie *new_inst* to the cut-off run this request carries on, if any.

    Called where a run is created, before it starts. The old run is done with
    from here on, also when the new one fails.

    A run that a usage limit stopped is handed over the same way, but
    ``continues`` and ``crash_cut`` stay empty for it, because nothing was cut
    off here yet.
    """
    new_inst.channel_id = ctx.channel_id
    if ctx.step_tries:
        new_inst.cooldown_retries = ctx.step_tries
    old = ctx.store.get_instance(ctx.cut_off_id) if ctx.cut_off_id else None
    if old is None:
        return
    if old.cut_off:
        new_inst.continues = old.id
        new_inst.crash_cut = old.crash_cut
    # Who waits for it did not change. The request that replays a step has no
    # source that says so.
    new_inst.unattended = new_inst.unattended or old.unattended
    new_inst.woken = new_inst.woken or old.woken
    if old.cut_off == "waiting":
        _settle(old, "went_on")
        ctx.store.update_instance(old)
    ctx.store.update_instance(new_inst, wait=True)


def taken_over(store, inst: Instance | None) -> None:
    """This cut-off run was picked up, or a person started it again before its turn."""
    if inst is not None and inst.cut_off == "waiting":
        _settle(inst, "went_on")
        store.update_instance(inst, wait=True)


def was_finished(store, inst: Instance | None) -> None:
    """Git says that this cut-off run had done its work, so nothing carries it on.

    It is written down as finished and not as picked up. No newer run would end
    that one, and its thread would be shown as busy for good.
    """
    if inst is None or not inst.cut_off:
        return
    _settle(inst, "")
    inst.status = InstanceStatus.COMPLETED
    inst.error = None
    store.update_instance(inst, critical=True)


def still_owed(ctx: RequestContext) -> str | None:
    """The cut-off run this request has yet to carry on, for whoever queues the request.

    None once a run of it did. The rest of the request is ordinary work then, and
    ``still_due`` would take it for work somebody else already picked up.
    """
    run = ctx.store.get_instance(ctx.cut_off_id) if ctx.cut_off_id else None
    return run.id if run is not None and run.cut_off == "waiting" else None


def note(ctx: RequestContext) -> str:
    """What a session that carries on is told first. Once per request."""
    if not ctx.cut_off_id or ctx.cut_off_told:
        return ""
    ctx.cut_off_told = True
    text = config.LIMIT_STOPPED_NOTE if by_limit(ctx) else config.CUT_OFF_NOTE
    return f"{text}\n\n"


def by_limit(ctx: RequestContext) -> bool:
    """Is the run this request carries on one that a usage limit stopped?

    Every text that tells why the work stopped asks this, so nobody reads of a
    restart that never was.
    """
    run = ctx.store.get_instance(ctx.cut_off_id) if ctx.cut_off_id else None
    return run is not None and not run.cut_off


def goes_on(ctx: RequestContext, result: Instance | None) -> bool:
    """Did a stop of the bot end this step of a chain, so that the next start runs it again?

    No result here means that the stopping or draining bot refused the spawn, so
    nothing ran at all. Asked with the words ``spawn_from`` refuses by.
    """
    if result is None:
        return ctx.runner.holds(ctx.started_by_person)
    return result.goes_on_by_itself


def forget(ctx: RequestContext) -> None:
    """The work that was cut off is done. What follows is new work."""
    ctx.cut_off_id = None
    ctx.cut_off_told = False
    ctx.step_tries = 0


def _settle(inst: Instance, state: str) -> None:
    inst.cut_off = state
    inst.replay_entry = None


def stop(store, inst: Instance | None, why: str, *, told: str = "") -> None:
    """This run does not go on after all. It is an ordinary failure from here.

    A no-op for a run that somebody picked up in the meantime. *told* is what the
    thread was told instead, which its card then says too.
    """
    if inst is None or inst.cut_off != "waiting":
        return
    log.warning("Cut-off run %s does not go on: %s", inst.id, why)
    _settle(inst, "stopped")
    inst.error = told or inst.error
    store.update_instance(inst, critical=True)


def still_due(store, entry: dict) -> bool:
    """The turn of this queue entry came. Is there still something to run?

    A person can have started the cut-off run again while its entry waited, and
    then "carry on" says nothing. An entry that also holds a newer message still
    runs, for that message alone.
    """
    run_id = entry.get("continues")
    if not run_id:
        return True
    run = store.get_instance(run_id)
    if run is not None and run.cut_off == "waiting":
        return True
    if (entry.get("type", "text") != "text" or entry.get("qid") == qid_for(run_id)
            or entry.get("prompt") == config.CUT_OFF_NOTE):
        log.info("Cut-off run %s was already picked up, its entry is dropped", run_id)
        return False
    del entry["continues"]
    entry["prompt"] = entry.get("prompt", "").removeprefix(_WITH_NEWER)
    return True


def settle_released(store, instance_id: str | None) -> None:
    """After its queue entry or its chain ran: is the cut-off run still waiting for somebody?

    Nothing picked it up when the thread was gone, a limit refused it, or its
    step no longer applies. An entry that went back into the queue still names it.
    """
    inst = store.get_instance(instance_id) if instance_id else None
    if inst is None or inst.cut_off != "waiting":
        return
    try:
        if any(e.get("continues") == inst.id for e in replay_queue.read_queue()):
            return
    except OSError:
        log.exception("Restart queue: could not check %s", inst.id)
        return
    stop(store, inst, "its turn came and nothing started")


# --- Chains -----------------------------------------------------------------


def running_chains(store) -> set[str]:
    """Sessions whose chain goes on at the next start."""
    return {
        sid for sid in store.get_all_autopilot_chains()
        if (store.get_autopilot_chain_meta(sid) or {}).get("status") == "running"
    }


def chain_run(store, session_id: str, thread_id: str | None) -> Instance | None:
    """The step a chain was in when it was cut off, else None.

    The newest run of the chain's thread, because a reviewer has a session of its
    own. A read-only helper beside the chain is not one of its steps, and neither
    is a message typed between the start and the moment the chain goes on. Behind
    such a message only a run that still waits counts: a stopped one can be what
    an earlier chain left.
    """
    typed_since = False
    for inst in store.list_instances(all_=True):  # newest first
        if inst.origin in CUT_OFF_ENDS_ORIGINS or (
                inst.session_id != session_id
                and (not thread_id or inst.channel_id != str(thread_id))):
            continue
        if inst.origin == InstanceOrigin.DIRECT:
            typed_since = True
            continue
        counts = ("waiting",) if typed_since else ("waiting", "stopped")
        return inst if inst.cut_off in counts else None
    return None


def cut_twice(inst: Instance | None) -> bool:
    """Was this run already carrying on a cut-off one, and is it cut off too?"""
    return inst is not None and inst.cut_off == "stopped" and bool(inst.continues)


# --- The next start ---------------------------------------------------------


def _threads(store) -> dict[str, dict]:
    """Every session thread as it is stored: ``{thread_id: record}``.

    The records are the live ones, so writing in one is saved with the store.
    """
    projects = store.get_platform_state("discord").get("forum_projects") or {}
    return {
        str(tid): record
        for project in projects.values()
        for tid, record in (project.get("threads") or {}).items()
    }


def _thread_of(inst: Instance, threads: dict[str, dict]) -> str | None:
    if inst.channel_id:
        return inst.channel_id if inst.channel_id in threads else None
    if not inst.session_id:
        return None
    return next((tid for tid, record in threads.items()
                 if record.get("session_id") == inst.session_id), None)


def _bind_empty(inst: Instance, record: dict) -> None:
    """Give a thread without a session the one its cut-off first turn was in.

    Fills a gap and never replaces a binding, and never from a run in a worktree
    (docs/design/thread-session-binding.md).
    """
    if not record.get("session_id") and not inst.worktree_path:
        record["session_id"] = inst.session_id


def _entry_for(inst: Instance, thread_id: str, record: dict) -> dict:
    entry = {
        "platform": inst.origin_platform,
        "prompt": inst.prompt,
        "repo_name": inst.repo_name,
        "user_id": inst.user_id,
        "user_name": inst.user_name,
        "is_owner": inst.is_owner_session,
        **(inst.replay_entry or {}),
        "qid": qid_for(inst.id),
        "channel_id": thread_id,
        "continues": inst.id,
        "lane": replay_queue.DRAIN_LANE,
        "status": "queued",
        # As old as the run itself, so it goes before what was sent after it.
        "run_at": inst.created_at,
        "created_at": inst.created_at,
    }
    if inst.origin != InstanceOrigin.DIRECT:
        entry.pop("prompt")
        return {**entry, "type": "step", "instance_id": inst.id,
                "unattended": inst.unattended}
    entry["type"] = "text"
    if not has_conversation(inst):
        return entry  # nothing to carry on: the message itself, again
    _bind_empty(inst, record)
    if record.get("session_id") != inst.session_id:
        # Its thread is in another conversation, which knows nothing of the work.
        entry["prompt"] = f"{config.CUT_OFF_NOTE}\n\n{entry['prompt']}"
        return entry
    # The thread's binding is what counts. This is for a thread whose binding is
    # lost before the entry runs.
    entry["session_id"] = inst.session_id
    entry["prompt"] = config.CUT_OFF_NOTE
    entry.pop("image_paths", None)
    return entry


def _with_newer_message(entry: dict, entries: list[dict]) -> bool:
    """Put "carry on" in front of the message already waiting for that thread.

    One turn instead of two. Only for a message by the same person that runs the
    same way, so nobody's words run with somebody else's rights.
    """
    if not entry.get("session_id"):
        return False
    for other in entries:
        if (other.get("channel_id") == entry["channel_id"]
                and other.get("type", "text") == "text"
                and replay_queue.is_drain(other)
                and not other.get("continues")
                and str(other.get("user_id") or "") == str(entry.get("user_id") or "")
                and other.get("is_owner") == entry.get("is_owner")
                and replay_queue.replay_source(other) == replay_queue.replay_source(entry)):
            other["prompt"] = _WITH_NEWER + other.get("prompt", "")
            for key in ("continues", "session_id", "run_at", "created_at"):
                other[key] = entry[key]
            return True
    return False


def plan(store) -> list[Instance]:
    """Decide what every run that was cut off does next. Boot only.

    Returns the runs that do not go on after all, because their card can already
    say that they do.

    Runs after ``replay_queue.import_restart_entries`` and before Discord starts:
    the releaser may take an entry, and the forum map is read, as soon as Discord
    is ready. A second start before an entry went writes nothing twice, because
    the entry names its run. The queue is written before the store, for the
    reason ``import_restart_entries`` gives. Never raises.
    """
    waiting = [i for i in store.list_instances(all_=True) if i.cut_off == "waiting"]
    if not waiting:
        return []
    try:
        return _plan(store, waiting)
    except Exception:
        log.exception("Could not plan the work a restart cut off")
        for inst in waiting:
            stop(store, inst, "the restart queue could not be written")
        return waiting


def _plan(store, waiting: list[Instance]) -> list[Instance]:
    chains = running_chains(store)
    threads = _threads(store)
    in_chain = chains | {
        tid for tid, record in threads.items() if record.get("session_id") in chains}
    entries = replay_queue.read_queue()
    named = {e.get("continues") for e in entries}
    now = datetime.now(timezone.utc)
    queued: list[str] = []
    ended: list[tuple[Instance, str]] = []

    for inst in sorted(waiting, key=lambda i: i.created_at):
        thread_id = _thread_of(inst, threads)
        started = parse_iso_utc(inst.created_at)
        if inst.origin != InstanceOrigin.DIRECT and (
                inst.session_id in in_chain or thread_id in in_chain):
            continue  # its chain runs the step again
        if inst.id in named:
            continue
        if started is None or now - started > MAX_AGE:
            ended.append((inst, "it is too long ago"))
        elif thread_id is None:
            ended.append((inst, "its thread is not known"))
        elif inst.origin in CHAIN_ONLY_ORIGINS:
            ended.append((inst, "its chain is gone"))
        else:
            record = threads[thread_id]
            if not inst.worktree_path and has_conversation(inst) and fresh_start.take_over(
                    store, thread_id, inst, inst.session_id, record.get("session_id"), persist=False):
                record["session_id"] = inst.session_id
            entry = _entry_for(inst, thread_id, record)
            if not _with_newer_message(entry, entries):
                entries.append(entry)
            queued.append(inst.id)
    if queued:
        replay_queue.write_queue(entries)
        log.info("Restart queue: %d cut-off run(s) go on: %s", len(queued), ", ".join(queued))
    for inst, why in ended:
        stop(store, inst, why)
    store.save()
    return [inst for inst, _ in ended]
