"""Orchestrator loop: parent waits for its whole spawn wave, then resumes.

A parent thread that fans out N children used to receive N independent
callbacks, each carrying 400 characters of the child's report and its own
"Resume parent" button. The human was the join point (deciding when enough
children were back), the relay (pasting the reports the truncation ate), and
the watchdog (noticing children that stalled on a question). This module
removes all three jobs.

**The join is derived, never stored.** ``_child_state`` recomputes a child's
status from records that already exist and are already authoritative: the
child's ThreadInfo gives its session, the session's newest Instance gives its
terminal status and whether it parked on a question. Nothing is written down
that a reboot mid-wave could desynchronise, and a child that is killed — or
that dies without ever invoking the finalize callback — still reads as settled
(or as never-arriving, which the timeout sweep handles).

**Reports travel as file paths, not text.** Every run already writes its full
final output to ``data/results/<id>.md`` and persists the path on the instance
(``Instance.result_file``). The parent is handed those paths plus a short
excerpt, so it reads the reports it cares about with its own file tools. No
truncation ceiling, and no multi-KB blobs accumulating in ``state.json``.

Five fields are persisted on the parent instance, and each exists because a
purely derived join has one blind spot the records cannot answer:
``spawn_wave_released`` (the release is a one-shot side effect — a post plus an
auto-resume — and the per-child callbacks, the seal and the timeout sweep all
race for it), ``spawn_wave_sealed`` (whether the dispatch loop has finished
writing the roster; nothing else can tell a two-child wave from a four-child
wave still being built), ``spawn_blocked_resumes`` (the budget for the
parent↔child question exchange, which is a loop and therefore bounded),
``spawn_wave_unresolved_thread_ids`` (which children the release could not
account for, snapshotting a derived state at the one instant it stops being
recomputable — afterwards the records only say what the child is doing *now*,
not what the parent was told), and ``spawn_late_reported_thread_ids`` (which of
those stragglers have since been reported on their own).

**The timeout is for children that are gone, not children that are slow.** A
wave past ``ORCH_WAVE_TIMEOUT_MIN`` is held open while any outstanding child
still has a live CLI process (``_child_is_live``, asked of the runner rather
than of a status field a crash could freeze), up to ``ORCH_WAVE_MAX_MIN``. And
because no deadline can be right for every child, a report that lands after its
wave closed is delivered on its own instead of dropped (``_deliver_late_child``)
— that is what makes a wrong release recoverable rather than lossy.

**A held child is not a missing child.** Near the weekly limit a child's start
can wait in the queue for days (``docs/design/weekly-brake.md``). It reads as
``held``, no clock closes its wave while it waits, and once it is let go the
clocks count from that moment.

Blocked children (parked on a question) do not settle. They are reported to the
parent immediately, because the parent wrote the child's brief and is the right
one to answer it. See the ``/reply`` directive in ``bot/engine/directives/reply.py``.
"""

from __future__ import annotations

import asyncio
import logging
import secrets
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import TYPE_CHECKING, NamedTuple

import discord

from bot.textutil import parse_iso_utc
from bot import config, replay_queue
from bot.claude.types import Instance, InstanceStatus
from bot.platform.base import ButtonSpec

if TYPE_CHECKING:
    from bot.discord.bot import ClaudeBot

log = logging.getLogger(__name__)

_PAYLOAD_KEY = "orch_resume_payloads"
# A parked resume prompt is only reachable through the button that carries its
# token, and nothing else removes one, so without an age limit the store only
# ever grew (949 entries, 590 KB of state.json, when this was added). A week is
# well past the 12h wave horizon: a "Resume parent" button left overnight or
# over a weekend still works, and the tap after that gets the existing
# "expired" notice.
_PAYLOAD_RETENTION_DAYS = 7
# Excerpt shown inline per child, in the human-facing post AND in the parent's
# resume prompt. Deliberately small: the full report is a file path away, and
# padding the prompt with prose the parent may not need is what the old
# truncate-then-hand-over design got wrong in the other direction.
_EXCERPT = 400
# Terminal instance states. KILLED counts: a child the user cancelled is never
# coming back, so it must settle or it would hold the wave open until timeout.
_TERMINAL = (InstanceStatus.COMPLETED, InstanceStatus.FAILED, InstanceStatus.KILLED)
# A wave this old is not released, it is retired: no post, no resume, just
# marked done so the sweep stops re-examining it. Two cases need it. Waves
# recorded before this join existed have `spawn_wave_released` defaulting to
# False, so the first sweep after deploy would otherwise "release" every
# historical wave at once — waking days-old parents and spraying The Ark. And a
# wave stranded across a long outage is past being useful to anybody.
_WAVE_ABANDON_HOURS = 12
# A blocked child wakes its parent so the parent can answer it. If the parent's
# answer makes the child ask again, that is a two-CLI-run ping-pong with no
# natural end, so it is bounded like every other self-driving loop here
# (_MAX_SPAWN_WAVES, CONTEXT_THRASH_MAX_RETRIES). Past the cap the notice still
# arrives — it just needs a tap.
_MAX_BLOCKED_RESUMES = 4
# Detached resume tasks. asyncio only holds a weak reference to a running task,
# so without this a resume could be garbage-collected mid-flight — silently,
# and this is the task that spends money.
_BG_TASKS: set[asyncio.Task] = set()


def _spawn_detached(coro) -> None:
    task = asyncio.create_task(coro)
    _BG_TASKS.add(task)
    task.add_done_callback(_BG_TASKS.discard)


class ChildState(NamedTuple):
    """Derived view of one spawned child.

    ``state`` is one of:
      ``completed`` / ``failed`` / ``killed`` — settled, wave may close
      ``blocked``  — finished a turn parked on a question; NOT settled, the
                     parent (or the user) has to answer before it moves
      ``running``  — a turn is in flight
      ``held``: its next turn waits for the weekly brake; NOT settled
      ``pending``  — dispatched but no session recorded yet (still starting,
                     or it died before its first turn produced one)
      ``gone``     — the thread is no longer in the forum map
    """
    thread_id: str
    state: str
    title: str
    inst: Instance | None

    @property
    def settled(self) -> bool:
        return self.state in ("completed", "failed", "killed", "gone")


# --- Resume payload store ---------------------------------------------------
# Discord caps a button's custom_id at 100 chars, so the prompt a button would
# replay is parked here under a short token and the id carries only the token.


def _get_payloads(bot: ClaudeBot) -> dict:
    state = bot._store.get_platform_state("discord")
    payloads = state.get(_PAYLOAD_KEY)
    if payloads is None:
        payloads = {}
        state[_PAYLOAD_KEY] = payloads
        bot._store.set_platform_state("discord", state, persist=False)
    return payloads


def store_resume_payload(bot: ClaudeBot, prompt: str, thread_id: str | None = None) -> str:
    """Persist a resume prompt and return a short opaque token.

    ``thread_id`` is the parent thread the Resume button goes into, so the
    "Needs you" list can show it. Entries without one are not shown there.
    """
    token = secrets.token_urlsafe(8)
    payloads = _get_payloads(bot)
    entry = {"prompt": prompt, "at": datetime.now(timezone.utc).isoformat()}
    if thread_id:
        entry["thread_id"] = str(thread_id)
    payloads[token] = entry
    bot._store.save()
    return token


def resume_card(bot: ClaudeBot, token: str) -> str | None:
    """The message that carries the button of this payload."""
    entry = _get_payloads(bot).get(token)
    return entry.get("msg_id") if isinstance(entry, dict) else None   # an old one is a string


def pop_resume_payload(bot: ClaudeBot, token: str) -> str | None:
    """Look up and consume a resume prompt by token."""
    payloads = _get_payloads(bot)
    entry = payloads.pop(token, None)
    if entry is None:
        return None
    bot._store.save()
    # Entries written before the age limit are the bare prompt string.
    return entry.get("prompt") if isinstance(entry, dict) else entry


def prune_resume_payloads(bot: ClaudeBot, now: datetime | None = None) -> int:
    """Drop parked resume prompts older than the retention. Returns count dropped.

    An entry written before entries carried a timestamp is stamped with *now*
    instead of being dropped: its button may have been posted an hour ago, and
    stamping gives it the full retention from the first sweep that sees it.
    """
    now = now or datetime.now(timezone.utc)
    payloads = _get_payloads(bot)
    cutoff = now - timedelta(days=_PAYLOAD_RETENTION_DAYS)
    changed = dropped = 0
    for token, entry in list(payloads.items()):
        if not isinstance(entry, dict):
            payloads[token] = {"prompt": entry, "at": now.isoformat()}
            changed += 1
            continue
        try:
            at = datetime.fromisoformat(entry.get("at", ""))
        except (TypeError, ValueError):
            at = None
        if at is None or at.tzinfo is None:
            entry["at"] = now.isoformat()
            changed += 1
        elif at < cutoff:
            del payloads[token]
            dropped += 1
    if changed or dropped:
        # The sweep runs every five minutes; a deferred write is plenty.
        bot._store.mark_dirty()
    return dropped


# --- Derived child + wave state ---------------------------------------------


def _parent_is_alive(bot: ClaudeBot, parent_thread_id: str) -> bool:
    """True iff the parent thread is still present and usable.

    Treats archived/locked threads as not-alive — we never want to ping a
    thread the user has wrapped up.
    """
    lookup = bot._forums.thread_to_project(parent_thread_id)
    if lookup is None:
        return False
    try:
        ch = bot.get_channel(int(parent_thread_id))
    except Exception:
        return False
    if ch is None:
        return False
    if isinstance(ch, discord.Thread):
        if ch.archived or ch.locked:
            return False
    return True


async def _parent_reachable(bot: ClaudeBot, parent_thread_id: str) -> bool:
    """``_parent_is_alive``, and wakes a parent Discord archived by itself.

    A wave the weekly brake held can outlast the forum's auto-archive, which is
    not the owner wrapping the thread up. The two are told apart by the silence
    before the archive: closing a thread follows its last message, Discord waits
    out the whole auto-archive time.
    """
    if _parent_is_alive(bot, parent_thread_id):
        return True
    if bot._forums.thread_to_project(parent_thread_id) is None:
        return False
    try:
        # An archived thread leaves discord.py's cache.
        ch = await bot.fetch_channel(int(parent_thread_id))
        if not isinstance(ch, discord.Thread) or ch.locked:
            return False
        if not ch.archived:
            return True
        if ch.last_message_id is None or ch.archive_timestamp is None:
            return False
        silence = ch.archive_timestamp - discord.utils.snowflake_time(ch.last_message_id)
        # Discord archives a little around the mark, not on it.
        if silence < timedelta(minutes=ch.auto_archive_duration * 0.9):
            return False
        await ch.edit(archived=False)
        log.info("orchestrator: woke auto-archived parent %s", parent_thread_id)
        return True
    except Exception:
        log.debug("could not check parent %s", parent_thread_id, exc_info=True)
        return False


def _latest_instance_for_session(bot: ClaudeBot, session_id: str) -> Instance | None:
    """Newest instance belonging to a session, or None.

    Thin bot-shaped wrapper; the scan itself lives on the store so /tldr and
    the wave join cannot drift apart on what "latest" means.
    """
    return bot._store.latest_instance_for_session(session_id)


def _child_state(bot: ClaudeBot, child_thread_id: str) -> ChildState:
    """One child's state, from its records and from what the weekly brake holds."""
    child = _recorded_child_state(bot, child_thread_id)
    if child.state == "gone":
        return child
    if child_thread_id in replay_queue.held_channels():
        return child._replace(state="held")
    if child.settled:
        return child
    # A start cancelled while it was held leaves no record of its own, so the
    # child would never settle. A turn begun after the cancel counts again.
    cancelled = bot._forums.thread_to_project(child_thread_id)[1].held_cancelled_at
    if cancelled is not None and child.state != "running":
        created = parse_iso_utc(child.inst.created_at) if child.inst else None
        if created is None or created.timestamp() < cancelled:
            return child._replace(state="killed")
    return child


def _recorded_child_state(bot: ClaudeBot, child_thread_id: str) -> ChildState:
    """Recompute one child's state from thread + instance records."""
    lookup = bot._forums.thread_to_project(child_thread_id)
    if lookup is None:
        return ChildState(child_thread_id, "gone", f"<#{child_thread_id}>", None)
    _, info = lookup
    title = (info.topic or "").strip() or f"<#{child_thread_id}>"
    if len(title) > 60:
        title = title[:60].rstrip() + "…"

    if not info.session_id:
        # No session recorded yet: either the first turn hasn't produced one,
        # or the child died before it could. Either way it hasn't reported.
        return ChildState(child_thread_id, "pending", title, None)

    inst = _latest_instance_for_session(bot, info.session_id)
    if inst is None:
        return ChildState(child_thread_id, "pending", title, None)
    if inst.status not in _TERMINAL or inst.goes_on_by_itself:
        # A run that a restart cut off is stored as failed, and goes on.
        return ChildState(child_thread_id, "running", title, inst)
    if inst.needs_input:
        # finalize_run flips status to COMPLETED whenever the model paused with
        # a question, so a status-only read would call this child done while it
        # is actually waiting for an answer.
        return ChildState(child_thread_id, "blocked", title, inst)
    if inst.status == InstanceStatus.FAILED:
        return ChildState(child_thread_id, "failed", title, inst)
    if inst.status == InstanceStatus.KILLED:
        return ChildState(child_thread_id, "killed", title, inst)
    return ChildState(child_thread_id, "completed", title, inst)


def _newest_wave(
    bot: ClaudeBot, parent_thread_id: str, containing: str | None,
    *, include_released: bool = False,
) -> Instance | None:
    """Newest unreleased wave on the parent's session, optionally one holding
    a specific child. Ignores the seal — callers decide whether it matters.

    ``include_released`` is for the late-child path only: a report that arrives
    after its wave closed still has to reach the parent, and the wave instance
    is where "have we already delivered this one?" is recorded.
    """
    lookup = bot._forums.thread_to_project(parent_thread_id)
    if lookup is None:
        return None
    _, info = lookup
    if not info.session_id:
        return None
    best: Instance | None = None
    for inst in bot._store.list_instances(all_=True):
        if inst.session_id != info.session_id:
            continue
        if not inst.spawn_dispatched_thread_ids:
            continue
        if containing is not None and containing not in inst.spawn_dispatched_thread_ids:
            continue
        if best is None or (inst.created_at or "") > (best.created_at or ""):
            best = inst
    if best is None:
        return None
    if best.spawn_wave_released and not include_released:
        return None
    return best


def find_wave_instance(
    bot: ClaudeBot, parent_thread_id: str, *, containing: str | None = None,
) -> Instance | None:
    """The parent instance owning a current, joinable spawn wave.

    A parent thread accumulates one instance per turn, and a parent resumed by
    one wave can dispatch another while the first is still filling up. So a
    child's callback resolves the wave that actually LISTS that child
    (``containing``) rather than "the newest wave" — otherwise a second wave
    would hijack the first wave's callbacks and neither would ever close.
    Returns None once released, so a late callback can't fire it twice.
    """
    best = _newest_wave(bot, parent_thread_id, containing)
    if best is None:
        return None
    if not best.spawn_wave_sealed:
        # The dispatch loop is still handing out children — the roster is
        # incomplete, so joining on it now would drop the siblings that have
        # not been created yet. The seal callback re-checks the moment the
        # loop finishes.
        return None
    return best


def _wave_threads(bot: ClaudeBot, inst: Instance) -> list[str]:
    """The threads whose hold stops the wave: its children and its parent, which
    may be the one that has to answer a child."""
    parent = _thread_for_instance(bot, inst)
    return [*inst.spawn_dispatched_thread_ids, *([parent] if parent else [])]


def _wave_held(bot: ClaudeBot, inst: Instance) -> bool:
    """Is a turn this wave waits for held by the weekly brake?"""
    return not replay_queue.held_channels().isdisjoint(_wave_threads(bot, inst))


def _wave_started(bot: ClaudeBot, inst: Instance) -> datetime | None:
    """When the wave's clocks began, or None if unparseable.

    The end of the dispatching turn, or the last time the weekly brake let one
    of its threads go: a child cannot be late for the days it was held.
    """
    stamp = inst.finished_at or inst.created_at
    if not stamp:
        return None
    started = parse_iso_utc(stamp)
    if started is None:
        return None
    for tid in _wave_threads(bot, inst):
        lookup = bot._forums.thread_to_project(tid)
        released = lookup[1].brake_released_at if lookup else None
        if released is not None:
            started = max(started, datetime.fromtimestamp(released, timezone.utc))
    return started


def _wave_age_exceeds(bot: ClaudeBot, inst: Instance, delta: timedelta) -> bool:
    """True once the wave's clocks have run longer than *delta*."""
    started = _wave_started(bot, inst)
    if started is None:
        return False
    return started < datetime.now(timezone.utc) - delta


def _wave_age_min(bot: ClaudeBot, inst: Instance) -> int | None:
    """Whole minutes the wave's clocks have run, or None if unknown."""
    started = _wave_started(bot, inst)
    if started is None:
        return None
    return max(0, int((datetime.now(timezone.utc) - started).total_seconds() // 60))


def _wave_deadline_passed(bot: ClaudeBot, inst: Instance) -> bool:
    """True once a wave has been open longer than ORCH_WAVE_TIMEOUT_MIN.

    A timeout of 0 disables the partial release entirely — a wave then waits
    for its children however long they take.
    """
    if config.ORCH_WAVE_TIMEOUT_MIN <= 0:
        return False
    return _wave_age_exceeds(bot, inst, timedelta(minutes=config.ORCH_WAVE_TIMEOUT_MIN))


def _wave_ceiling_passed(bot: ClaudeBot, inst: Instance) -> bool:
    """True once a wave is past ORCH_WAVE_MAX_MIN — release even if a child lives.

    The liveness extension below has to have an end: a child that heartbeats
    forever without finishing would otherwise hold its parent open until the
    12h abandon retire, which reports nothing to anybody.
    """
    if config.ORCH_WAVE_MAX_MIN <= 0:
        return False
    return _wave_age_exceeds(bot, inst, timedelta(minutes=config.ORCH_WAVE_MAX_MIN))


def _child_is_live(bot: ClaudeBot, child: ChildState) -> bool:
    """True iff this child has a CLI process running RIGHT NOW in this bot, or
    is a cut-off run whose turn to go on is still to come.

    The timeout exists for children that are *gone* — killed during a reboot,
    dead before recording a session. It was firing on children that were merely
    *slow*: a 3h benchmark child was released as "never came back" at 45
    minutes, every time. So a wave's deadline is suspended while any outstanding
    child is genuinely in flight.

    Deliberately asks the runner, not the stored status. An instance left
    RUNNING by a crash or a reboot keeps that status forever, and trusting it
    would turn the timeout off permanently for exactly the case it was written
    for. The channel lookup covers a child too young to have recorded a session
    yet ("pending"), which is the shape a wave sees seconds after dispatch.

    ``cut_off == "waiting"`` is the one stored state that is trusted. It cannot
    last: the queue or the chain that picks the run up also ends it when nothing
    started (``cut_off.settle_released``).
    """
    if child.inst is not None and child.inst.cut_off == "waiting":
        return True
    runner = getattr(bot, "_runner", None)
    if runner is None:
        return False
    try:
        if child.inst is not None and runner.is_session_active(child.inst.session_id):
            return True
        return runner.active_instance_for_channel(child.thread_id) is not None
    except Exception:
        log.debug("liveness check failed for child %s", child.thread_id, exc_info=True)
        return False


def _wave_abandoned(bot: ClaudeBot, inst: Instance) -> bool:
    """True once a wave is too old to be worth waking anyone over."""
    return _wave_age_exceeds(bot, inst, timedelta(hours=_WAVE_ABANDON_HOURS))


# --- Rendering --------------------------------------------------------------

_STATE_LABEL = {
    "completed": "COMPLETED",
    "failed": "FAILED",
    "killed": "KILLED (cancelled)",
    "blocked": "WAITING ON A QUESTION",
    "running": "still running",
    "pending": "never started",
    "held": "on hold",
    "gone": "thread gone",
}


def _excerpt_of(child: ChildState) -> str:
    """First few hundred characters of a child's report, or "" if none."""
    if child.inst is None:
        return ""
    text = (child.inst.read_result_text() or "").strip()
    if not text:
        text = (child.inst.summary or "").strip()
    if not text:
        return ""
    if len(text) > _EXCERPT:
        text = text[:_EXCERPT].rstrip() + "…"
    return text


def _report_path(child: ChildState) -> str | None:
    """Absolute path to the child's full report file, if it still exists."""
    if child.inst is None or not child.inst.result_file:
        return None
    try:
        p = Path(child.inst.result_file)
        return str(p) if p.exists() else None
    except Exception:
        return None


def _render_wave(
    children: list[ChildState], *, partial: bool, waited_min: int | None = None,
) -> tuple[str, str]:
    """Build (human-facing post, parent resume prompt) for a closing wave.

    The human copy stays short — statuses plus a short excerpt each. The
    parent's copy carries the same statuses but points at the full report
    FILES, which it can open itself. That asymmetry is the whole point: the
    parent is no longer limited to what fits in a chat message.
    """
    done = sum(1 for c in children if c.settled)
    total = len(children)
    # The real elapsed time, not the configured deadline: a wave whose child is
    # still running is now held open well past ORCH_WAVE_TIMEOUT_MIN, and
    # printing the knob there told the parent it had waited 45 minutes when it
    # had in fact waited six hours.
    waited = config.ORCH_WAVE_TIMEOUT_MIN if waited_min is None else waited_min
    head = (
        f"Spawn wave released early — {done}/{total} children back "
        f"(waited {waited}m)"
        if partial
        else f"Spawn wave complete — {total}/{total} children back"
    )

    post_lines = [f"**{head}**"]
    prompt_lines = [
        f"{head}.",
        "",
        "Children you dispatched, and where their full reports are:",
    ]
    for c in children:
        label = _STATE_LABEL.get(c.state, c.state)
        post_lines.append("")
        post_lines.append(f"**{c.title}** — {label} · <#{c.thread_id}>")
        prompt_lines.append("")
        prompt_lines.append(f'- "{c.title}" — {label} (thread <#{c.thread_id}>)')

        path = _report_path(c)
        if path:
            prompt_lines.append(f"  Full report: {path}")
        excerpt = _excerpt_of(c)
        if excerpt:
            post_lines.append(excerpt)
            # Indent every line of the excerpt, not just the first — an
            # unindented continuation line reads as a new list item and makes
            # a two-child wave look like a six-child one.
            body = excerpt.replace("\n", "\n  ")
            prompt_lines.append(f"  Opens with: {body}")
        elif c.state in ("pending", "running", "held", "gone"):
            prompt_lines.append("  No report — this child never reported back.")

    prompt_lines += [
        "",
        "Read the report files above with your file tools before drawing any "
        "conclusion — the excerpts are openings, not summaries. Then continue "
        "the work you spawned these children for.",
    ]
    if partial:
        prompt_lines.append(
            "This wave was released before every child returned. Anything "
            "marked still running / never started contributed nothing, so say "
            "plainly what is missing rather than filling the gap by guessing.",
        )
    return "\n".join(post_lines), "\n".join(prompt_lines)


def _render_late(
    child: ChildState, outstanding: list[ChildState],
) -> tuple[str, str]:
    """Build (post, resume prompt) for a child that finished after its wave closed."""
    label = _STATE_LABEL.get(child.state, child.state)
    head = f'Late report — child "{child.title}" finished after its wave closed'
    post_lines = [f"**{head}** · {label} · <#{child.thread_id}>"]
    prompt_lines = [
        f'{head}.',
        "",
        f'- "{child.title}" — {label} (thread <#{child.thread_id}>)',
    ]
    path = _report_path(child)
    if path:
        prompt_lines.append(f"  Full report: {path}")
    excerpt = _excerpt_of(child)
    if excerpt:
        post_lines += ["", excerpt]
        prompt_lines.append("  Opens with: " + excerpt.replace("\n", "\n  "))
    if outstanding:
        names = ", ".join(
            f"{c.title} ({_STATE_LABEL.get(c.state, c.state)})" for c in outstanding[:4]
        )
        if len(outstanding) > 4:
            names += f", +{len(outstanding) - 4} more"
        post_lines += ["", f"Still out from that wave: {names}."]
        prompt_lines += ["", f"Still out from that same wave: {names}."]
    prompt_lines += [
        "",
        "This wave was closed without a final result from this child, so "
        "whatever you were told about it then — still running, failed, "
        "contributed nothing — is now out of date. Read the report file above "
        "with your file tools — the excerpt is an opening, not a summary — "
        "and fold the result into the work.",
    ]
    return "\n".join(post_lines), "\n".join(prompt_lines)


def _render_blocked(child: ChildState) -> tuple[str, str]:
    """Build (post, resume prompt) for a child parked on a question."""
    excerpt = _excerpt_of(child)
    post_lines = [
        f'**Child "{child.title}" is waiting on an answer** · <#{child.thread_id}>',
    ]
    if excerpt:
        post_lines += ["", excerpt]

    prompt_lines = [
        f'The child session "{child.title}" you spawned has stopped and is '
        "waiting for an answer before it can continue.",
        f"Child thread id: {child.thread_id}",
    ]
    path = _report_path(child)
    if path:
        prompt_lines.append(f"Its full message: {path}")
    if excerpt:
        prompt_lines += ["", "It said:", excerpt]
    prompt_lines += [
        "",
        "You wrote this child's brief, so you are the one who can answer it. "
        "Read its full message, then reply to it directly with a "
        "[BOT_CMD: /reply thread=" + child.thread_id + "] directive and a "
        "~~~reply body — do NOT ask the user unless the answer genuinely "
        "depends on something only they know. Your wave stays open until this "
        "child finishes.",
    ]
    return "\n".join(post_lines), "\n".join(prompt_lines)


# --- Delivery ---------------------------------------------------------------


async def _deliver(
    bot: ClaudeBot,
    parent_id: str,
    post_body: str,
    resume_prompt: str,
    *,
    auto_resume: bool,
) -> None:
    """Post into the parent thread and either auto-resume it or offer a button."""
    buttons = None
    if not auto_resume:
        try:
            token = store_resume_payload(bot, resume_prompt, thread_id=parent_id)
            buttons = [[ButtonSpec(label="Resume parent", callback_data=f"orch_resume:{token}")]]
        except Exception:
            log.exception("failed to store orch resume payload")

    try:
        msg_id = await bot.messenger.send_text(parent_id, post_body, buttons=buttons)
        if buttons and (entry := _get_payloads(bot).get(token)):
            entry["msg_id"] = msg_id   # for a tap in the own app, which takes the button off
            bot._store.save()
    except Exception:
        log.exception("failed to post orchestrator callback to parent %s", parent_id)

    if auto_resume:
        # Dispatched detached: _replay_to_thread awaits the parent's whole run,
        # and this is called from a child's finalize path (or the autonomy
        # loop's tick) — neither may block on it.
        async def _resume() -> None:
            try:
                # The post is out and carries no Resume button: the card of the
                # held turn has Run now, so the parent cannot be woken twice.
                if await bot._hold_start(
                    {"source": "wave_resume", "channel_id": parent_id,
                     "prompt": resume_prompt},
                    "a parent's next turn", "This session's next turn",
                ):
                    return
                # Not "callback_resume": that is the owner's own tap.
                await bot._replay_to_thread(
                    parent_id, resume_prompt, source="wave_resume",
                )
            except Exception:
                log.exception("orchestrator auto-resume failed for %s", parent_id)

        _spawn_detached(_resume())


async def _notify_ark_undelivered(bot: ClaudeBot, parent_id: str, what: str) -> None:
    """Surface a callback we could not deliver, instead of only logging it.

    A parent thread archived mid-wave used to swallow its children's reports
    with nothing but a log line — invisible from a phone.
    """
    ark_id = getattr(bot, "_lobby_channel_id", None)
    if not ark_id:
        return
    try:
        await bot.messenger.send_text(
            str(ark_id),
            f"Orchestrator: {what} could not be delivered to <#{parent_id}> — "
            "that thread is archived, locked or gone. Reopen it to pick the "
            "work back up.",
            silent=True,
        )
    except Exception:
        log.debug("Ark notice for undelivered orch callback failed", exc_info=True)


# --- Entry points -----------------------------------------------------------


async def release_wave(
    bot: ClaudeBot, parent_id: str, wave_inst: Instance, *, partial: bool,
) -> bool:
    """Close a wave: mark it released, post once, resume the parent.

    Returns True if the wave was released by this call. The released flag is
    written BEFORE the post so a concurrent finalize callback and the timeout
    sweep can't both deliver it.
    """
    if wave_inst.spawn_wave_released:
        return False
    children = [
        _child_state(bot, tid) for tid in wave_inst.spawn_dispatched_thread_ids
    ]
    # Record which children this release could NOT account for cleanly, in the
    # same await-free block as the flag so the two can never disagree. Those
    # are the only ones a later terminal outcome is allowed to be reported
    # for; a child already reported as done is done, and its next turn is
    # ordinary follow-up chat in that thread, not a straggler.
    wave_inst.spawn_wave_released = True
    wave_inst.spawn_wave_unresolved_thread_ids = [
        c.thread_id for c in children if c.state != "completed"
    ]
    bot._store.update_instance(wave_inst, critical=True)

    post_body, resume_prompt = _render_wave(
        children, partial=partial, waited_min=_wave_age_min(bot, wave_inst),
    )

    if not await _parent_reachable(bot, parent_id):
        log.info("orchestrator wave release skipped — parent %s archived/missing", parent_id)
        await _notify_ark_undelivered(bot, parent_id, "a completed spawn wave")
        return True

    # A partial release is a judgment call about proceeding without a
    # straggler, so it always waits for a human tap.
    await _deliver(
        bot, parent_id, post_body, resume_prompt,
        auto_resume=config.ORCH_AUTO_RESUME and not partial,
    )
    return True


async def post_parent_callback(
    bot: ClaudeBot,
    child_thread_id: str,
    status: str,
    summary: str,
) -> None:
    """A child finalized — re-evaluate its parent's wave.

    Called from ``engine.lifecycle`` for every terminal child outcome,
    including one that parked on a question (``status == "BLOCKED"``). The
    status/summary arguments describe the child that just landed; everything
    the parent is told is re-derived, so a callback that never fires (crash,
    kill) only costs the wave its timeout, not its correctness.

    Errors are logged but never raised — child finalize must complete.
    """
    child_lookup = bot._forums.thread_to_project(child_thread_id)
    if child_lookup is None:
        return
    _, child_info = child_lookup
    parent_id = child_info.parent_thread_id
    if not parent_id:
        return

    # A blocked child never settles, so it can't close a wave. Report it on its
    # own so the parent can unblock it rather than the wave silently stalling
    # until the timeout.
    if status == "BLOCKED":
        child = _child_state(bot, child_thread_id)
        post_body, resume_prompt = _render_blocked(child)
        if not await _parent_reachable(bot, parent_id):
            log.info("orchestrator blocked-notice skipped — parent %s archived", parent_id)
            await _notify_ark_undelivered(bot, parent_id, "a blocked child session")
            return
        # Waking the parent to answer its child is the whole point, but the
        # parent's answer can make the child ask again — so the wave that owns
        # this child carries the budget for that exchange. The seal is
        # deliberately ignored here: mid-dispatch the parent's turn still holds
        # the channel lock, so the resume simply queues behind it, which is
        # exactly when we want it to run.
        owning = _newest_wave(bot, parent_id, child_thread_id)
        auto = config.ORCH_AUTO_RESUME
        if owning is None:
            # No wave to charge it to (already released, or the roster is
            # gone). Nothing bounds a loop here, so it needs a tap.
            auto = False
        elif owning.spawn_blocked_resumes >= _MAX_BLOCKED_RESUMES:
            log.info(
                "orchestrator: blocked-child auto-resume cap (%d) reached on wave %s",
                _MAX_BLOCKED_RESUMES, owning.id,
            )
            auto = False
        elif auto:
            owning.spawn_blocked_resumes += 1
            bot._store.update_instance(owning, critical=True)
        await _deliver(bot, parent_id, post_body, resume_prompt, auto_resume=auto)
        return

    wave_inst = find_wave_instance(bot, parent_id, containing=child_thread_id)
    if wave_inst is None:
        # No *joinable* wave for this child. Either its wave already closed
        # (this is a straggler the timeout wrote off — deliver it on its own,
        # see below), or the dispatch loop has not sealed the roster yet, in
        # which case evaluate_wave_now picks it up the moment it does.
        await _deliver_late_child(bot, parent_id, child_thread_id)
        return

    children = [_child_state(bot, tid) for tid in wave_inst.spawn_dispatched_thread_ids]
    outstanding = [c for c in children if not c.settled]
    if outstanding:
        # Progress line only — no button, no resume. The user still sees the
        # wave filling up; the parent isn't woken on partial information.
        done = len(children) - len(outstanding)
        waiting = ", ".join(f"{c.title} ({_STATE_LABEL.get(c.state, c.state)})"
                            for c in outstanding[:4])
        if len(outstanding) > 4:
            waiting += f", +{len(outstanding) - 4} more"
        try:
            await bot.messenger.send_text(
                parent_id,
                f"Spawn wave: {done}/{len(children)} children back. "
                f"Still waiting on {waiting}.",
                silent=True,
            )
        except Exception:
            log.debug("failed to post wave progress to %s", parent_id, exc_info=True)
        return

    await release_wave(bot, parent_id, wave_inst, partial=False)


async def _deliver_late_child(
    bot: ClaudeBot, parent_id: str, child_thread_id: str,
) -> None:
    """Report a child whose wave had already closed when it finished.

    The premature-release safety net. A partial release names a straggler as
    "still running / contributed nothing" and shuts the wave; when that child
    then finished, its finalize found no open wave and was dropped on a debug
    line — the parent never learned the work existed, let alone where the
    report was. Now the report arrives late instead of not at all, which makes
    every wrong release recoverable rather than lossy.

    Gated on the release's own record of what it could not account for
    (``spawn_wave_unresolved_thread_ids``). Gating on "the release was partial"
    instead would be wrong in both directions: a child that hit a usage limit
    is written down as failed and *settled*, so its wave closes as complete and
    its retry's report — the thing the parent is actually waiting for — would
    be dropped; while a wave every child completed cleanly would treat the
    user's next chat message in a child thread as a straggler and wake the
    parent for it.

    Bounded: recorded per child on the wave instance, so at most one late post
    per dispatched child no matter how often finalize re-fires.
    """
    wave = _newest_wave(bot, parent_id, child_thread_id, include_released=True)
    if wave is None:
        log.info(
            "orchestrator: child %s finalized but no wave on parent %s lists it — "
            "nothing to join", child_thread_id, parent_id,
        )
        return
    if not wave.spawn_wave_released:
        # Unreleased but unjoinable = the dispatch loop is still sealing the
        # roster. Not late, just early — evaluate_wave_now owns this case.
        return
    if child_thread_id not in wave.spawn_wave_unresolved_thread_ids:
        # The release already told the parent this child had completed, or the
        # wave predates the unresolved list entirely. Either way there is no
        # missing conclusion to correct — this is a later turn in a child
        # thread, and waking the parent for it would be spam.
        return
    if child_thread_id in wave.spawn_late_reported_thread_ids:
        return

    wave.spawn_late_reported_thread_ids.append(child_thread_id)
    bot._store.update_instance(wave, critical=True)

    child = _child_state(bot, child_thread_id)
    siblings = [
        _child_state(bot, tid) for tid in wave.spawn_dispatched_thread_ids
        if tid != child_thread_id
    ]
    outstanding = [c for c in siblings if not c.settled]
    post_body, resume_prompt = _render_late(child, outstanding)

    if not await _parent_reachable(bot, parent_id):
        log.info("orchestrator late-child report skipped — parent %s archived", parent_id)
        await _notify_ark_undelivered(bot, parent_id, "a late child report")
        return

    log.info(
        "orchestrator: late report for child %s on closed wave %s (%d sibling(s) "
        "still out)", child_thread_id, wave.id, len(outstanding),
    )
    # Only wake the parent once the picture is actually complete. With siblings
    # still running, an auto-resume per straggler would burn one parent turn per
    # child for a report it will have to re-read when the rest land. A wave old
    # enough to have been retired still gets its post — the work is real — but
    # never an unprompted resume: the parent has long since moved on.
    stale = not _wave_held(bot, wave) and _wave_abandoned(bot, wave)
    if stale:
        log.info(
            "orchestrator: late child %s belongs to a retired wave (%s) — "
            "posting without auto-resume", child_thread_id, wave.id,
        )
    await _deliver(
        bot, parent_id, post_body, resume_prompt,
        auto_resume=config.ORCH_AUTO_RESUME and not outstanding and not stale,
    )


async def evaluate_wave_now(bot: ClaudeBot, parent_thread_id: str) -> None:
    """Re-check a freshly sealed wave and close it if every child is already in.

    Called when the /spawn dispatch loop finishes. The normal trigger is the
    last child's finalize callback, but a wave whose children all finished
    while the loop was still dispatching would have had those callbacks arrive
    against an unsealed (not-yet-joinable) wave. Without this the wave would
    hang until the timeout sweep. Silent when children are still outstanding —
    nothing has landed, so there is no progress to report.
    """
    wave_inst = find_wave_instance(bot, parent_thread_id)
    if wave_inst is None:
        return
    children = [_child_state(bot, tid) for tid in wave_inst.spawn_dispatched_thread_ids]
    if any(not c.settled for c in children):
        return
    await release_wave(bot, parent_thread_id, wave_inst, partial=False)


def _retire_wave(bot: ClaudeBot, inst: Instance, reason: str) -> None:
    """Close a wave without telling anyone — it is past being actionable."""
    inst.spawn_wave_released = True
    bot._store.update_instance(inst, critical=True)
    log.info("orchestrator: retired spawn wave %s (%s)", inst.id, reason)


async def sweep_stale_waves(bot: ClaudeBot) -> int:
    """Release waves whose children never all came back. Returns count released.

    Driven by the autonomy loop's tick. Without it, a child that is killed
    during a reboot — or that dies before recording a session — would hold its
    parent open forever, which is strictly worse than the per-child callbacks
    this replaced.
    """
    dropped = prune_resume_payloads(bot)
    if dropped:
        log.info("orchestrator: pruned %d expired resume payload(s)", dropped)
    released = 0
    # Unsealed waves are included on purpose: a bot that died mid-dispatch
    # leaves a roster that will never be sealed, and skipping those here would
    # strand the parent permanently instead of merely late.
    for inst in bot._store.list_instances(all_=True):
        if not inst.spawn_dispatched_thread_ids or inst.spawn_wave_released:
            continue

        # Before any clock: a hold can last days, and none of that is a child
        # being late.
        held = _wave_held(bot, inst)
        if not held and _wave_abandoned(bot, inst):
            # Older than anyone could act on. Retire silently rather than
            # posting a roundup nobody asked for and resuming a dead session —
            # this is also what absorbs waves recorded before the join existed.
            _retire_wave(bot, inst, f"older than {_WAVE_ABANDON_HOURS}h")
            continue
        parent_id = _thread_for_instance(bot, inst)
        if parent_id is None:
            # Can't locate the thread that owns this wave — retire it so the
            # scan doesn't re-examine it on every tick forever.
            _retire_wave(bot, inst, "parent thread not resolvable")
            continue
        children = [_child_state(bot, tid) for tid in inst.spawn_dispatched_thread_ids]
        outstanding = [c for c in children if not c.settled]
        partial = bool(outstanding)
        if partial:
            if held or not _wave_deadline_passed(bot, inst):
                continue
            # Past the deadline, but is anyone actually still working? A live
            # child extends the wave up to the ceiling — the timeout is for
            # children that vanished, not for children that take hours.
            live = [c for c in outstanding if _child_is_live(bot, c)]
            if live and not _wave_ceiling_passed(bot, inst):
                log.debug(
                    "orchestrator: wave %s past deadline but %d child(ren) still "
                    "running — holding it open", inst.id, len(live),
                )
                continue
            if live:
                log.info(
                    "orchestrator: wave %s hit the %dm ceiling with %d child(ren) "
                    "still running — releasing partially",
                    inst.id, config.ORCH_WAVE_MAX_MIN, len(live),
                )
        # A fully-settled wave that reaches the sweep is one whose last child
        # never called back — a child killed by the user takes an early return
        # in finalize, so nothing tells the parent. Closing it here on the
        # normal 5-minute tick beats making the parent wait out the timeout for
        # a wave that is demonstrably complete.
        try:
            if await release_wave(bot, parent_id, inst, partial=partial):
                released += 1
        except Exception:
            log.exception("stale wave release failed for instance %s", inst.id)
    return released


def _thread_for_instance(bot: ClaudeBot, inst: Instance) -> str | None:
    """Reverse-resolve which forum thread an instance ran in, via its session."""
    if not inst.session_id:
        return None
    for proj in bot._forums.forum_projects.values():
        for tid, info in proj.threads.items():
            if info.session_id == inst.session_id:
                return tid
    return None
