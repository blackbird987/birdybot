"""Watches — an event-triggered self-wake.

A self-wake fires on a clock: a session facing a 40-minute job has to GUESS a
delay, and the thread looks dead while it waits. A *watch* fires on the job
itself. The session names a process (or a done-marker in its log), the poller
below checks it on the scheduler's existing 30s tick, and the moment it
finishes the watch calls ``store.add_wake`` with ``next_run_at=now``.

That last part is the whole design: a watch is **not** a second resume path.
It manufactures an ordinary wake, so the runaway cap, the busy re-arm,
``_replay_to_thread`` and the unattended-turn protocol are inherited unchanged
from code that already works.

While a watch is armed the thread carries a heartbeat message that EDITS
itself in place (never posts again), so "still running" is visible at a glance
without the thread filling up. ``bot/discord/tags.py`` and ``idle.py`` also
consult ``has_armed_watch`` so a watching thread keeps its *active* tag and
never picks up the 💤 idle marker — a thread that is genuinely busy must not
look asleep.
"""

from __future__ import annotations

import errno
import logging
import os
import re
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import TYPE_CHECKING

from bot import config
from bot.claude.types import Watch
from bot.engine import waiting
from bot.fsutil import is_env_file, is_within, open_contained
from bot.platform.base import ButtonSpec
from bot.platform.formatting import format_delay_secs
from bot.platform.recording import only_now
from bot.textutil import directive_duration, directive_kv, directive_needs_owner, directive_re, find_tilde_block, is_quoted_example, mask_tilde_bodies, parse_duration, parse_iso_utc, read_duration, text_bar, unreadable_duration_note

if TYPE_CHECKING:
    from bot.platform.base import Messenger
    from bot.store.state import StateStore

log = logging.getLogger(__name__)


# --- Directive parsing ------------------------------------------------------
# Deliberately a sibling of lifecycle._parse_wake_directive rather than a
# generalisation of it: same kv + tilde-body + quoted-line-skip shape, but the
# fields, defaults and failure modes are different enough that sharing would
# mean a parameterised parser nobody can read.
_WATCH_DIRECTIVE_RE = directive_re("watch", args_optional=True)
# `parse_duration` now lives in `bot.textutil` and is re-exported here: /wake's
# delay= grew the same unit suffixes, and the chip that renders both sits in
# `bot.platform`, upstream of this package. Kept importable under this name
# because callers and the harness already reach for `watches.parse_duration`.


def _unquoted_directives(text: str):
    """Yield every ``[BOT_CMD: /watch ...]`` match that is a REQUEST.

    Skips EXAMPLES, not requests — the same three ways a directive can be a
    quoted demo that ``lifecycle._parse_wake_directive`` guards against: a
    quoted/code/heading line, a position inside an open ``` fence, or inline
    backticks in prose. Discussing this feature must not arm it. Runs on the
    tilde-masked text, so a /watch written into another directive's body (a
    /spawn brief) is that session's, not this one's; offsets still index the
    original text.
    """
    if not text:
        return
    text = mask_tilde_bodies(text)
    for m in _WATCH_DIRECTIVE_RE.finditer(text):
        if not is_quoted_example(text, m.start()):
            yield m


def has_watch_directive(text: str) -> bool:
    """True if the turn WROTE a real /watch directive, parseable or not.

    ``parse_watch_directive`` returning None is ambiguous on its own: no
    directive at all, or one that couldn't be armed. The caller needs to tell
    those apart, because the second case must be explained rather than met
    with silence — an unexplained non-armed watch is exactly the dead-end
    this feature exists to remove.
    """
    return any(True for _ in _unquoted_directives(text))


def parse_watch_directive(text: str) -> dict | None:
    """Extract a ``[BOT_CMD: /watch ...]`` directive from a turn's output.

    Returns the raw kv dict plus the resume ``prompt``, or ``None`` when there
    is no real (unquoted) directive carrying both a prompt and a usable
    trigger. Usable means a ``pid=``, or a ``done=`` regex WITH the ``log=``
    it is matched against — a done marker with nothing to read from can only
    ever end in a timeout, so it is refused up front and reported by the
    caller instead of silently becoming a six-hour wait.
    """
    for m in _unquoted_directives(text):
        kv = directive_kv(m.group(1) or "")
        span = find_tilde_block(text, "watch", m.end())
        prompt = (text[span[0]:span[1]].strip() if span
                  else (kv.get("prompt") or "").strip())
        if not prompt:
            continue
        pid: int | None = None
        raw_pid = (kv.get("pid") or "").strip()
        if raw_pid:
            try:
                pid = int(raw_pid)
            except ValueError:
                pid = None
        done_re = (kv.get("done") or "").strip()
        log_path = (kv.get("log") or "").strip()
        if pid is None and not (done_re and log_path):
            # No usable trigger: nothing to poll, or a done marker with no log
            # to find it in. Skip so a later real directive can engage.
            continue
        return {
            "prompt": prompt,
            "pid": pid,
            "done": done_re,
            "log": log_path,
            "progress": (kv.get("progress") or "").strip(),
            "label": (kv.get("label") or "").strip(),
            "timeout": directive_duration(m.group(1) or "", "timeout"),
            "every": directive_duration(m.group(1) or "", "every"),
            "asks_owner": directive_needs_owner(kv),
        }
    return None


# --- Process liveness -------------------------------------------------------

def read_pid_start(pid: int) -> str:
    """Start-time token for ``pid``, or ``""`` when it can't be read.

    Field 22 of ``/proc/<pid>/stat``. The comm field is parenthesised and may
    itself contain spaces and parens, so everything up to the LAST ``)`` is
    discarded before splitting — the usual bug in naive stat parsers.
    """
    try:
        raw = Path(f"/proc/{pid}/stat").read_text(encoding="utf-8", errors="replace")
    except (OSError, ValueError):
        return ""
    close = raw.rfind(")")
    if close == -1:
        return ""
    fields = raw[close + 2:].split()
    # fields[0] is state (stat field 3), so starttime (field 22) is index 19.
    return fields[19] if len(fields) > 19 else ""


def process_alive(pid: int, start_token: str = "") -> bool:
    """True if ``pid`` is running AND is the process we armed on.

    PIDs are recycled. Without the start-time comparison a watch could latch
    onto a stranger's process and sit until its safety timeout while the job
    it actually cares about finished an hour ago. A zombie counts as finished:
    the work is over, only the exit status is unreaped.
    """
    proc = Path(f"/proc/{pid}")
    if proc.exists():
        current = read_pid_start(pid)
        if start_token and current and current != start_token:
            return False          # PID reused by a different process
        try:
            raw = (proc / "stat").read_text(encoding="utf-8", errors="replace")
            close = raw.rfind(")")
            if close != -1:
                state = raw[close + 2:].split()[0]
                if state == "Z":
                    return False  # exited, just not reaped
        except (OSError, IndexError, ValueError):
            pass
        return True
    if proc.parent.exists():
        return False              # /proc is mounted and the pid is not there
    # No procfs (non-Linux): fall back to a signal-0 probe. EPERM means the
    # process exists but belongs to someone else — alive, not gone.
    try:
        os.kill(pid, 0)
        return True
    except OSError as exc:
        return exc.errno == errno.EPERM
    except Exception:
        return True               # unknown -> assume alive; the timeout catches it


# --- Log reading ------------------------------------------------------------

def _contained_regular(path: Path, root: str) -> bool:
    fh = open_contained(path, root)
    if fh is None:
        return False
    fh.close()
    return True


def sandbox_refusal(data: dict, working_dir: str) -> str | None:
    """Why a sandboxed session cannot arm this watch, or None."""
    if data.get("pid"):
        return (
            "(Can't watch a pid from a sandboxed session: it has its own process "
            "numbering, so that number means another process out here. Watch a "
            "log file inside this directory instead, with a done marker.)"
        )
    log_path = data.get("log")
    if log_path:
        p = Path(log_path)
        if not p.is_absolute():
            p = Path(working_dir) / p
        if not is_within(p, working_dir) or is_env_file(os.path.basename(os.path.realpath(p))):
            return "(Can't watch that log: a sandboxed session only watches files inside its directory, and no env file.)"
    return None


def _resolve_log(watch: Watch) -> Path | None:
    if not watch.log_path:
        return None
    p = Path(watch.log_path)
    if not p.is_absolute() and watch.repo_path:
        p = Path(watch.repo_path) / p
    # Checked on every read: the session can swap a log for a link after arming,
    # and a FIFO would hang the poller.
    if watch.log_root:
        if not _contained_regular(p, watch.log_root):
            return None
    return p


def _read_tail_contained(path: Path, root: str) -> str:
    """The tail of a session's log, checked on the descriptor that was opened."""
    fh = open_contained(path, root)
    if fh is None:
        return ""
    with fh:
        size = os.fstat(fh.fileno()).st_size
        if size > config.WATCH_LOG_TAIL_BYTES:
            fh.seek(size - config.WATCH_LOG_TAIL_BYTES)
        return fh.read(config.WATCH_LOG_TAIL_BYTES).decode("utf-8", errors="replace")


def read_log_tail(watch: Watch) -> str:
    """Last ``WATCH_LOG_TAIL_BYTES`` of the watched log, or ``""``."""
    p = _resolve_log(watch)
    if p is None:
        return ""
    try:
        if watch.log_root:
            return _read_tail_contained(p, watch.log_root)
        size = p.stat().st_size
        with p.open("rb") as fh:
            if size > config.WATCH_LOG_TAIL_BYTES:
                fh.seek(size - config.WATCH_LOG_TAIL_BYTES)
            return fh.read().decode("utf-8", errors="replace")
    except (OSError, ValueError):
        return ""


def _sanitize_excerpt(raw: str) -> str:
    """Make a line lifted out of a log file safe to paste into a message.

    Two problems, both caused by echoing a file nobody wrote for Discord: a
    stray backtick pairs with the progress bar's backticks and mangles the
    whole heartbeat, and an ``@everyone`` in a build log would ping the server.
    """
    clean = raw.replace("`", "'")
    clean = clean.replace("@everyone", "@\u200beveryone").replace("@here", "@\u200bhere")
    return clean


def _last_line(tail: str) -> str:
    for line in reversed(tail.splitlines()):
        if line.strip():
            return _sanitize_excerpt(line.strip())
    return ""


def parse_progress(tail: str, pattern: str) -> tuple[float, str] | None:
    """``(fraction, "cur/total")`` from the LAST match of ``pattern``.

    One capture group is read as a percentage, two as current/total. A bad
    regex, no match, or a nonsensical total returns ``None`` — progress is a
    nicety, so every failure degrades to "elapsed time only" rather than
    breaking the heartbeat.
    """
    if not pattern or not tail:
        return None
    try:
        rx = re.compile(pattern)
    except re.error:
        log.debug("watch progress regex invalid: %r", pattern)
        return None
    last = None
    for last in rx.finditer(tail):
        pass
    if last is None:
        return None
    groups = [g for g in last.groups() if g is not None]
    try:
        if len(groups) >= 2:
            cur, total = float(groups[0]), float(groups[1])
            if total <= 0:
                return None
            return max(0.0, min(1.0, cur / total)), f"{groups[0]}/{groups[1]}"
        if len(groups) == 1:
            pct = float(groups[0])
            return max(0.0, min(1.0, pct / 100.0)), f"{groups[0]}%"
    except (TypeError, ValueError):
        return None
    return None


# --- Heartbeat rendering ----------------------------------------------------

_BAR_WIDTH = 16


def label_of(watch: Watch, unnamed: str = "the job") -> str:
    """What the session calls the job, or its pid."""
    return watch.label or (f"pid {watch.pid}" if watch.pid else unnamed)


def _elapsed_secs(watch: Watch, now: datetime) -> int:
    armed = parse_iso_utc(watch.armed_at)
    if armed is None:
        return 0
    try:
        return max(0, int((now - armed).total_seconds()))
    except (TypeError, OverflowError, OSError):
        return 0


def render_heartbeat(watch: Watch, now: datetime) -> str:
    """The live "still running" message body. Remembers how far the job is."""
    elapsed = format_delay_secs(_elapsed_secs(watch, now))
    lines = [f"⏳ **{label_of(watch, 'job')}**, running {elapsed}"]

    tail = read_log_tail(watch)
    prog = parse_progress(tail, watch.progress_re)
    if prog is not None:
        frac, detail = prog
        watch.progress = f"{round(frac * 100)}%"
        bar = text_bar(frac, _BAR_WIDTH)
        lines.append(f"`{bar}`  {round(frac * 100)}%  ·  {detail}")
    if watch.log_path:
        lines.append(f"-# {watch.log_path[:180]}")
    last = _last_line(tail)
    if last:
        lines.append(f"-# last: {last[:180]}")
    return "\n".join(lines)


def _stop_buttons(watch: Watch) -> list[list[ButtonSpec]]:
    return [[ButtonSpec("Stop watching", f"watch_stop:{watch.id}")]]


# --- Arming -----------------------------------------------------------------

def _timeout_secs(data: dict) -> int:
    timeout = parse_duration(data.get("timeout"), config.WATCH_DEFAULT_TIMEOUT_SECS)
    return max(60, min(timeout, config.WATCH_MAX_TIMEOUT_SECS))


def _every_secs(data: dict) -> int:
    every = parse_duration(data.get("every"), config.WATCH_HEARTBEAT_SECS)
    return max(config.WATCH_MIN_HEARTBEAT_SECS, every)


def unreadable_fields(data: dict) -> list[str]:
    """One sentence per duration that was written but not understood.

    Said once, in the message that confirms the watch, so it is not kept on
    the Watch record.
    """
    return [
        unreadable_duration_note(name, data[key], format_delay_secs(used(data)))
        for key, name, used in (("timeout", "timeout", _timeout_secs),
                                ("every", "update interval", _every_secs))
        if data.get(key) and read_duration(data[key]) is None
    ]


def build_watch(
    data: dict, *, channel_id: str, repo_name: str = "", repo_path: str = "",
    now: datetime | None = None,
) -> Watch:
    """Turn a parsed directive into a Watch record (not yet stored)."""
    now = now or datetime.now(timezone.utc)
    pid = data.get("pid")
    return Watch(
        id="",                    # assigned by store.add_watch
        channel_id=channel_id,
        prompt=data.get("prompt", ""),
        label=data.get("label", ""),
        pid=pid,
        pid_start=read_pid_start(pid) if pid else "",
        log_path=data.get("log", ""),
        progress_re=data.get("progress", ""),
        done_re=data.get("done", ""),
        armed_at=now.isoformat(),
        timeout_at=(now + timedelta(seconds=_timeout_secs(data))).isoformat(),
        every_secs=_every_secs(data),
        repo_name=repo_name,
        repo_path=repo_path,
        asks_owner=bool(data.get("asks_owner")),
    )


def has_armed_watch(store: StateStore, channel_id: str) -> bool:
    """True if ``channel_id`` is waiting on a job right now.

    Read by the tag and idle paths so a watching thread stays visibly busy.
    """
    try:
        return store.watch_for_channel(channel_id) is not None
    except Exception:
        return False


# --- Polling ----------------------------------------------------------------

def _fire_reason(watch: Watch, now: datetime) -> str | None:
    """``"done"`` / ``"exited"`` / ``"timeout"``, or ``None`` to keep waiting."""
    if watch.done_re:
        tail = read_log_tail(watch)
        if tail:
            try:
                if re.search(watch.done_re, tail):
                    return "done"
            except re.error:
                log.debug("watch done regex invalid: %r", watch.done_re)
    if watch.pid and not process_alive(watch.pid, watch.pid_start):
        return "exited"
    deadline = parse_iso_utc(watch.timeout_at)
    if deadline is None or now >= deadline:
        return "timeout"          # unreadable deadline -> don't wait forever
    return None


def _resume_prompt(watch: Watch, reason: str, now: datetime) -> str:
    label = label_of(watch)
    elapsed = format_delay_secs(_elapsed_secs(watch, now))
    if reason == "asked":
        head = (
            f"The owner woke you before **{label}** was done. After {elapsed} it "
            "was still running, and it was not touched. Do NOT assume a result: "
            "look at how far it is. If you still need it, arm a fresh "
            "[BOT_CMD: /watch]."
        )
    elif reason == "timeout":
        head = (
            f"The watch on **{label}** timed out after {elapsed} — the job did "
            "NOT report finishing. Check whether it is still making progress: "
            "if it is, arm a fresh [BOT_CMD: /watch]; if it is stuck or dead, "
            "say so plainly rather than assuming it succeeded."
        )
    elif reason == "done":
        head = (
            f"**{label}** finished after {elapsed} — its log hit the done "
            "marker you were watching for."
        )
    elif watch.pid_dead_at_arm:
        # Fired on a pid that was already gone before the first poll. Could be
        # an honest finish during the turn — or a WRAPPER pid: setsid/nohup
        # fork when the caller is a process-group leader, so `echo $!` can
        # hand back a launcher that exits instantly while the real job runs
        # on. Reporting that as a clean finish is how a session ends up
        # confidently describing output that was never produced.
        head = (
            f"The watch on **{label}** fired immediately — pid {watch.pid} was "
            "already gone when the watch was armed. That means the job either "
            "finished during your turn OR you captured a short-lived wrapper "
            "pid instead of the job itself. Do NOT assume it succeeded: check "
            "the log (and whether the real process is still running) before "
            "reporting anything."
        )
    else:
        head = f"**{label}** finished after {elapsed} — the process exited."
    if watch.log_path:
        head += f" Log: {watch.log_path}"
    return f"{head}\n\n{watch.prompt}"


def _final_line(watch: Watch, reason: str, now: datetime) -> str:
    label = label_of(watch, "job")
    elapsed = format_delay_secs(_elapsed_secs(watch, now))
    if reason == "asked":
        return f"▶️ **{label}** was still running after {elapsed}. You woke the session early."
    if reason == "timeout":
        return f"⚠️ **{label}** — still running after {elapsed}, waking anyway"
    return f"✅ **{label}** — finished after {elapsed}"


def _fire(store: StateStore, watch: Watch, reason: str, now: datetime,
          *, owner_started: bool = False) -> None:
    """Hand a watch off to the ordinary wake path and stand down."""
    store.add_wake(
        prompt=_resume_prompt(watch, reason, now),
        channel_id=watch.channel_id,
        next_run_at=now.isoformat(),
        repo_name=watch.repo_name,
        repo_path=watch.repo_path,
        reason=waiting.one_line(label_of(watch), config.WAKE_REASON_CHARS),
        owner_started=owner_started,
    )
    store.delete_watch(watch.id)


async def _close_heartbeat(messenger: Messenger | None, watch: Watch, text: str) -> None:
    if messenger is None or not watch.heartbeat_msg_id:
        return
    try:
        await messenger.edit_text(
            watch.channel_id, watch.heartbeat_msg_id, text, buttons=None)
    except Exception:
        log.debug("watch final edit failed", exc_info=True)


async def poll_watches(
    store: StateStore,
    messenger: Messenger | None = None,
    *,
    now: datetime | None = None,
) -> int:
    """One poll pass. Returns how many watches fired.

    Called from the scheduler's 30s tick. A fired watch becomes a wake due
    immediately, which that same scheduler picks up on its next tick — so the
    end-to-end lag between a job exiting and the session resuming is under a
    minute, without a second polling loop existing anywhere.
    """
    now = now or datetime.now(timezone.utc)
    fired = 0
    for watch in store.list_watches():
        try:
            reason = _fire_reason(watch, now)
        except Exception:
            log.exception("Watch %s check failed — leaving armed", watch.id)
            continue
        if reason is None:
            try:
                await _beat(store, messenger, watch, now)
            except Exception:
                # A heartbeat is cosmetic; aborting the loop here would leave
                # every watch after this one unpolled for the whole tick.
                log.debug("watch %s heartbeat pass failed", watch.id, exc_info=True)
            continue
        try:
            _fire(store, watch, reason, now)
        except Exception:
            log.exception("Watch %s failed to convert into a wake", watch.id)
            continue
        fired += 1
        log.info(
            "Watch %s fired (%s) for thread %s after %ds",
            watch.id, reason, watch.channel_id, _elapsed_secs(watch, now),
        )
        await _close_heartbeat(messenger, watch, _final_line(watch, reason, now))
    return fired


async def _beat(
    store: StateStore, messenger: Messenger | None, watch: Watch, now: datetime,
) -> None:
    """Refresh (or first-post) the heartbeat message if it's due."""
    if messenger is None:
        return
    last = parse_iso_utc(watch.last_beat_at) if watch.last_beat_at else None
    if last is not None and now < last + timedelta(seconds=watch.every_secs):
        return
    body = render_heartbeat(watch, now)
    try:
        if watch.heartbeat_msg_id:
            await messenger.edit_text(
                watch.channel_id, watch.heartbeat_msg_id, body,
                buttons=_stop_buttons(watch),
            )
        else:
            with only_now():
                msg_id = await messenger.send_text(
                    watch.channel_id, body,
                    buttons=_stop_buttons(watch), silent=True,
                )
            # An empty id means the channel is gone/unresolvable. Leave it unset
            # so the next beat retries a post rather than editing nothing.
            if msg_id:
                watch.heartbeat_msg_id = str(msg_id)
    except Exception:
        log.debug("watch heartbeat failed for %s", watch.id, exc_info=True)
        return
    watch.last_beat_at = now.isoformat()
    try:
        store.update_watch(watch)
    except Exception:
        log.debug("watch heartbeat persist failed", exc_info=True)


# --- What the owner can do about a wait --------------------------------------
# Used by the button in Discord and by the own app. The deciding part has no
# await, so of two taps only one can win. A nudge is not a wait: a thread with
# nothing but one has nothing to start or to stop.

@dataclass(frozen=True)
class Ended:
    """A wait the owner ended, and what to say about it in the thread."""

    line: str
    watch: Watch | None = None


def start_now(store: StateStore, channel_id: str,
              now: datetime | None = None) -> Ended | None:
    """Let the wait of this thread end now. ``None`` when there is none.

    The scheduler starts it on its next tick, so there is no second way in.
    """
    now = now or datetime.now(timezone.utc)
    if (watch := store.watch_for_channel(channel_id)) is not None:
        _fire(store, watch, "asked", now, owner_started=True)
        return Ended(_final_line(watch, "asked", now), watch)
    wake = next(iter(store.one_shot_wakes(channel_id)), None)
    if wake is None or wake.owner_started:
        return None
    planned = parse_iso_utc(wake.next_run_at)
    when = f"It was planned for {planned:%Y-%m-%d %H:%M} UTC. " if planned else ""
    wake.prompt = (
        f"The owner woke you before the time you asked for. {when}What you were "
        f"waiting for may not be there yet, so check that first.\n\n{wake.prompt}"
    )
    wake.next_run_at = now.isoformat()
    wake.owner_started = True
    store.update_schedule(wake)
    return Ended("▶️ You woke this session early.")


def stop_waiting(store: StateStore, channel_id: str) -> Ended | None:
    """Drop the wait of this thread. ``None`` when there is none. The job a
    watch looked at goes on."""
    if (watch := store.watch_for_channel(channel_id)) is not None:
        store.cancel_wakes(channel_id)
        return stop_watch(store, watch)
    if not store.cancel_wakes(channel_id):
        return None
    return Ended("⏹ Stopped waiting. This session will not wake by itself.")


def stop_watch(store: StateStore, watch: Watch) -> Ended:
    store.delete_watch(watch.id)
    log.info("Watch %s stopped by user in thread %s", watch.id, watch.channel_id)
    return Ended(f"⏹ Stopped watching **{label_of(watch)}**. The job itself is untouched.", watch)


async def tell_ended(messenger: Messenger, channel_id: str, ended: Ended) -> None:
    """Say it on the watch's own message, or as a small line of its own."""
    if ended.watch is not None and ended.watch.heartbeat_msg_id:
        await _close_heartbeat(messenger, ended.watch, ended.line)
        return
    try:
        await messenger.send_text(channel_id, ended.line, silent=True)
    except Exception:
        log.debug("could not say that a wait ended", exc_info=True)
