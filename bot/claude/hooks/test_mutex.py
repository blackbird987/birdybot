"""Per-repo test-suite mutex hook: serialize full test runs across sessions.

Parallel build sessions get file isolation from git worktrees, but they
share one machine — full test suites launched concurrently fight over
fixed localhost ports, shared databases at absolute paths, and CPU
(observed: five parallel `dotnet test` runs starving each other into
orphaned/hung runs — the t-5976 incident). This hook serializes
test-suite commands per repo while leaving everything else parallel.

Runs as a standalone subprocess invoked by Claude Code's hook system,
in two phases (argv[1]):

  pre   (PreToolUse)  — if the Bash command is a test-suite run, acquire
                        the repo's test lock. If another session holds
                        it, wait up to WAIT_SECS for it to free, then
                        block (exit 2 + reason on stderr) so the model
                        can do other work and retry.
  post  (PostToolUse, PostToolUseFailure) release the lock if this
                        session holds it and the completed command was a
                        test-suite run. A red suite fires only the second
                        event, so both are installed.

Hook protocol (same contract as worktree_guard.py, verified against
Claude Code 2.1.123):
  stdin: JSON like {"tool_name": "Bash", "tool_input": {"command": "..."}}
  exit 0  -> allow / no-op
  exit 2 + reason on stderr -> block (pre phase only; reason fed to model)
  any other exit -> Claude Code treats as allow (fails open on bugs)

Lock design:
  {repo}/.worktrees/.test-mutex/     — atomic os.mkdir() = acquire
  {repo}/.worktrees/.test-mutex/owner.json — holder metadata:
      {"worktree": "...", "acquired_at": <epoch>, "command": "..."}
  Owner identity is the worktree path (worktree dir name == instance id).
  Re-entrant: a session that already holds the lock passes through and
  refreshes the timestamp.

Stale-lock recovery (a crashed holder must not wedge the repo):
  - owner.json older than STALE_TTL_SECS -> steal
  - owner's worktree directory no longer exists -> steal
  - owner.json unreadable/missing and lock dir older than a short
    grace period (mkdir-to-write race window) -> steal
  The bot also releases the lock in the runner's post-run path, so a
  killed session frees the lock as soon as its CLI process exits.

Suites in the background (TRACK_CALLS as argv[4]):
  PostToolUse fires when a background command STARTS, so releasing there
  freed the lock while the suite was still running. With the flag, pre
  leaves a marker per tool call in the lock dir (`fg-<id>` or `bg-<id>`)
  and post keeps the lock for a call that went to the background. The
  runner sees the job end in the stream and calls release_call. A call the
  CLI moved to the background itself has its marker renamed; when the runner
  was first and removed it, the rename fails and nothing is kept.
  While a `bg-` marker is there, a foreground suite of the same session does
  not release the lock, and the stale age is that of the longest job.
  The flag comes from the installer, because this file goes live at a merge
  and the runner that does the releasing only at the next reboot.

Per-repo config (read from the MAIN repo root so a build branch cannot
rewrite its own rules): {repo}/.claude/parallel.json
  {"test_mutex": false}              — disable the mutex for this repo
  {"test_patterns": ["regex", ...]}  — replace the default patterns
  {"extra_test_patterns": [...]}     — extend the default patterns

Paths are passed as positional argv (phase, worktree, repo) — same
rationale as worktree_guard.py: Claude Code does not reliably propagate
settings env blocks to hook subprocesses. WAIT/TTL are env-overridable
(TEST_MUTEX_WAIT_SECS / TEST_MUTEX_STALE_SECS) for the drill script.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import sys
import time

# How long the pre-phase waits for a busy lock before blocking the tool
# call. Must stay below the hook `timeout` in settings.local.json (the
# runner installs 90s) so *we* decide the outcome, not the hook reaper —
# and below the bot's STALL_TIMEOUT_SECS (60s), so a session waiting on
# the lock never fires the "quiet — /kill if stuck" stall warning that
# would invite the user to kill a healthy session.
WAIT_SECS = int(os.environ.get("TEST_MUTEX_WAIT_SECS", "45"))
POLL_SECS = float(os.environ.get("TEST_MUTEX_POLL_SECS", "5"))
# A holder older than this is presumed dead (crash without cleanup).
STALE_TTL_SECS = int(os.environ.get("TEST_MUTEX_STALE_SECS", "1800"))
# The same for a suite in the background: the CLI stops those at 2h at most.
BACKGROUND_STALE_TTL_SECS = int(os.environ.get("TEST_MUTEX_BG_STALE_SECS", "7800"))
# Lock dir exists but owner.json doesn't (mkdir-to-write race window, or
# a crash between the two): give the writer this long before stealing.
NO_OWNER_GRACE_SECS = int(os.environ.get("TEST_MUTEX_GRACE_SECS", "60"))

# argv[4] that turns on the per-call markers, and the events the installers
# hook: (event, phase, timeout). Both installers read these.
TRACK_CALLS = "track-calls"
HOOK_EVENTS = (
    ("PreToolUse", "pre", 90),
    ("PostToolUse", "post", 15),
    ("PostToolUseFailure", "post", 15),
)

# Commands that count as "a test-suite run". False positives are cheap
# (they just serialize); misses leave that runner parallel.
DEFAULT_TEST_PATTERNS = [
    r"\bdotnet\s+test\b",
    r"\bpytest\b",
    r"\bpython(?:3|w)?(?:\.exe)?\s+-m\s+unittest\b",
    r"\b(?:npm|pnpm|yarn|bun)\s+(?:run\s+)?test\b",
    r"\bvitest\b",
    r"\bjest\b",
    r"\bplaywright\s+test\b",
    r"\bgo\s+test\b",
    r"\bcargo\s+test\b",
    r"\bctest\b",
    r"\bgradlew?\b.{0,120}\btest\b",
    r"\bmvn\b.{0,120}\btest\b",
]


def _norm(p: str) -> str:
    p = (p or "").replace("\\", "/").rstrip("/")
    return p.lower() if os.name == "nt" else p


def _lock_dir(repo_path: str) -> str:
    return os.path.join(repo_path, ".worktrees", ".test-mutex")


def _load_patterns(repo_path: str) -> list[str] | None:
    """Resolve test patterns for this repo. None means mutex disabled."""
    patterns = list(DEFAULT_TEST_PATTERNS)
    cfg_path = os.path.join(repo_path, ".claude", "parallel.json")
    try:
        with open(cfg_path, encoding="utf-8") as f:
            cfg = json.load(f)
        if isinstance(cfg, dict):
            if cfg.get("test_mutex") is False:
                return None
            replace = cfg.get("test_patterns")
            if isinstance(replace, list) and replace:
                patterns = [str(p) for p in replace]
            extra = cfg.get("extra_test_patterns")
            if isinstance(extra, list):
                patterns.extend(str(p) for p in extra)
    except (OSError, ValueError):
        pass  # no config / bad config -> defaults
    return patterns


def _is_test_command(command: str, patterns: list[str]) -> bool:
    for pat in patterns:
        try:
            if re.search(pat, command, re.IGNORECASE):
                return True
        except re.error:
            continue  # bad user-supplied regex — skip it, keep the rest
    return False


def _read_owner(lock_dir: str) -> dict | None:
    try:
        with open(os.path.join(lock_dir, "owner.json"), encoding="utf-8") as f:
            data = json.load(f)
        return data if isinstance(data, dict) else None
    except (OSError, ValueError):
        return None


def _write_owner(lock_dir: str, worktree_path: str, command: str) -> None:
    payload = json.dumps({
        "worktree": worktree_path,
        "acquired_at": time.time(),
        "command": command[:200],
    })
    # PID-unique tmp name: the same session can fire parallel Bash calls
    # whose hooks both refresh the owner file; a shared tmp path would
    # collide (PermissionError on Windows while the peer holds it open).
    tmp = os.path.join(lock_dir, f"owner.json.{os.getpid()}.tmp")
    dst = os.path.join(lock_dir, "owner.json")
    with open(tmp, "w", encoding="utf-8") as f:
        f.write(payload)
    os.replace(tmp, dst)


def _markers(lock_dir: str, prefix: str = "") -> list[str]:
    """The call markers in the lock dir, ``fg-`` and ``bg-`` or one of them."""
    try:
        names = os.listdir(lock_dir)
    except OSError:
        return []
    return [n for n in names if n.startswith(("fg-", "bg-")) and n.startswith(prefix)]


def _drop_marker(lock_dir: str, name: str) -> bool:
    try:
        os.unlink(os.path.join(lock_dir, name))
        return True
    except OSError:
        return False


def _is_stale(lock_dir: str, owner: dict | None) -> bool:
    now = time.time()
    if owner is None:
        # No readable owner: steal only after a grace period, measured
        # from the lock dir's mtime (covers the mkdir->write race).
        try:
            return now - os.path.getmtime(lock_dir) > NO_OWNER_GRACE_SECS
        except OSError:
            return False  # dir vanished — the acquire loop will retry mkdir
    acquired = owner.get("acquired_at")
    ttl = STALE_TTL_SECS
    if _markers(lock_dir, "bg-"):
        ttl = max(ttl, BACKGROUND_STALE_TTL_SECS)
    if not isinstance(acquired, (int, float)) or now - acquired > ttl:
        return True
    holder_wt = owner.get("worktree")
    if isinstance(holder_wt, str) and holder_wt and not os.path.isdir(holder_wt):
        return True  # holder's worktree was merged/discarded — it's gone
    return False


def _try_steal(lock_dir: str) -> bool:
    """Atomically claim a stale lock and delete it. True if we freed it.

    A plain rmtree has a double-steal race: two contenders can both
    judge the same lock stale, and the slower one's rmtree may land on
    a FRESH lock re-acquired in between — silently letting two suites
    run at once. rename is atomic, so exactly one contender claims the
    tombstone; re-validating the tombstone's owner catches the case
    where the path already holds a fresh lock, which is renamed back.
    """
    tomb = f"{lock_dir}.stale.{os.getpid()}.{int(time.time() * 1000)}"
    try:
        os.rename(lock_dir, tomb)
    except OSError:
        return False  # another contender claimed the steal, or dir vanished
    owner = _read_owner(tomb)
    if _is_stale(tomb, owner):
        shutil.rmtree(tomb, ignore_errors=True)
        return True
    # We grabbed a lock that was re-acquired after our stale read —
    # restore it. If the restore fails (the path was re-created in the
    # meantime), drop the tombstone; the affected holder is covered by
    # the no-owner grace / TTL recovery.
    try:
        os.rename(tomb, lock_dir)
    except OSError:
        shutil.rmtree(tomb, ignore_errors=True)
    return False


def _block(reason: str) -> None:
    sys.stderr.write(reason)
    sys.stderr.flush()
    sys.exit(2)


def _allow() -> None:
    sys.exit(0)


def _fmt_age(secs: float) -> str:
    if secs < 90:
        return f"{int(secs)}s"
    return f"{int(secs / 60)}m"


def enabled_for(repo_path: str) -> bool:
    """Whether this repo uses the mutex at all (``parallel.json`` can switch it off)."""
    return _load_patterns(repo_path) is not None


def try_acquire(worktree_path: str, repo_path: str, command: str) -> bool:
    """One attempt at the lock. True means go ahead, False means it is busy.

    Go ahead covers taking it fresh, holding it already (re-entrant: back to
    back test commands from the same worktree, or a previous run that died
    before release) and filesystem trouble, which fails open so it can never
    wedge a build. A stale holder is stolen here; a steal that loses a race
    is retried briefly before the lock counts as busy.
    """
    lock_dir = _lock_dir(repo_path)
    for _ in range(20):
        try:
            os.makedirs(os.path.dirname(lock_dir), exist_ok=True)
            os.mkdir(lock_dir)  # atomic acquire
            _write_owner(lock_dir, worktree_path, command)
            return True
        except FileExistsError:
            pass
        except OSError:
            return True  # filesystem trouble: fail open, never wedge builds

        owner = _read_owner(lock_dir)
        holder_wt = (owner or {}).get("worktree")
        if isinstance(holder_wt, str) and _norm(holder_wt) == _norm(worktree_path):
            try:
                _write_owner(lock_dir, worktree_path, command)
            except OSError:
                pass
            return True

        if not _is_stale(lock_dir, owner):
            return False
        _try_steal(lock_dir)
        # Brief settle before racing back to mkdir, whether or not this
        # contender won the steal: a loser finds the winner's fresh lock (or
        # an empty path) on the next pass. Bounded by the loop, so a steal
        # that keeps failing (Windows refusing the rename) cannot spin.
        time.sleep(0.05)
    return False


def acquire(
    worktree_path: str, repo_path: str, command: str,
    wait_secs: float, poll_secs: float | None = None,
) -> bool:
    """Take the lock, waiting up to ``wait_secs`` for a busy one. True if held.

    Blocking (``time.sleep``). The bot's async callers poll ``try_acquire``
    with their own sleep instead, so the event loop never stalls on this.
    """
    poll = POLL_SECS if poll_secs is None else poll_secs
    deadline = time.time() + wait_secs
    while True:
        if try_acquire(worktree_path, repo_path, command):
            return True
        if time.time() >= deadline:
            return False
        time.sleep(min(poll, max(0.1, deadline - time.time())))


def holder_text(repo_path: str) -> str:
    """Who holds the lock and for how long, e.g. "session `t-1` (running 3m)"."""
    owner = _read_owner(_lock_dir(repo_path))
    holder_wt = (owner or {}).get("worktree")
    holder = os.path.basename(holder_wt) if isinstance(holder_wt, str) and holder_wt else ""
    age = ""
    acquired = (owner or {}).get("acquired_at")
    if isinstance(acquired, (int, float)):
        age = f" (running {_fmt_age(time.time() - acquired)})"
    return (f"session `{holder}`" if holder else "another session") + age


def release(worktree_path: str, repo_path: str) -> None:
    """Release the lock if ``worktree_path`` holds it. Never raises."""
    lock_dir = _lock_dir(repo_path)
    owner = _read_owner(lock_dir)
    holder_wt = (owner or {}).get("worktree")
    if isinstance(holder_wt, str) and _norm(holder_wt) == _norm(worktree_path):
        shutil.rmtree(lock_dir, ignore_errors=True)


def _held_by(worktree_path: str, lock_dir: str) -> bool:
    holder_wt = (_read_owner(lock_dir) or {}).get("worktree")
    return isinstance(holder_wt, str) and _norm(holder_wt) == _norm(worktree_path)


def release_call(worktree_path: str, repo_path: str, call_id: str) -> bool:
    """A background command ended: release the lock if this was the last one.

    For the runner. True when the lock was freed. No-op for a call that left
    no marker, so a lock taken by anything else is never touched.
    """
    lock_dir = _lock_dir(repo_path)
    if not _held_by(worktree_path, lock_dir):
        return False
    dropped = [_drop_marker(lock_dir, f"{kind}-{call_id}") for kind in ("bg", "fg")]
    if not any(dropped) or _markers(lock_dir):
        return False
    release(worktree_path, repo_path)
    return True


def _mark_call(worktree_path: str, repo_path: str, envelope: dict) -> None:
    """Pre phase, after the lock is taken: note which call holds it."""
    call_id = _call_id(envelope)
    lock_dir = _lock_dir(repo_path)
    if call_id and _held_by(worktree_path, lock_dir):
        kind = "bg" if envelope["tool_input"].get("run_in_background") is True else "fg"
        try:
            with open(os.path.join(lock_dir, f"{kind}-{call_id}"), "w", encoding="utf-8"):
                pass
        except OSError:
            pass


def _finish_call(worktree_path: str, repo_path: str, envelope: dict) -> None:
    """Post phase with markers: release, unless a suite is still running."""
    lock_dir = _lock_dir(repo_path)
    if not _held_by(worktree_path, lock_dir):
        return
    call_id = _call_id(envelope)
    if call_id and envelope.get("hook_event_name") != "PostToolUseFailure":
        if envelope["tool_input"].get("run_in_background") is True:
            return  # marked bg- by pre, or the runner already saw it end
        response = envelope.get("tool_response")
        if isinstance(response, dict) and response.get("backgroundTaskId"):
            try:
                os.rename(os.path.join(lock_dir, f"fg-{call_id}"),
                          os.path.join(lock_dir, f"bg-{call_id}"))
            except OSError:
                pass
            return
    for kind in ("fg", "bg"):
        _drop_marker(lock_dir, f"{kind}-{call_id}")
    if not _markers(lock_dir, "bg-"):
        release(worktree_path, repo_path)


def _call_id(envelope: dict) -> str:
    """The tool call's id, or "" when it could not serve as a file name."""
    call_id = envelope.get("tool_use_id")
    return call_id if isinstance(call_id, str) and re.fullmatch(r"[\w-]{1,100}", call_id) else ""


def _acquire(worktree_path: str, repo_path: str, command: str) -> None:
    """Pre phase: acquire the lock or block with a reason."""
    if acquire(worktree_path, repo_path, command, WAIT_SECS):
        return
    _block(
        f"Test-suite lock for this repo is held by {holder_text(repo_path)}"
        f": full test runs are serialized across "
        f"parallel sessions because they share ports, databases, "
        f"and CPU. Do other work first, or run a NARROW test "
        f"filter (single test class/file) which is not locked, "
        f"then retry the full suite in a few minutes."
    )


def main() -> None:
    if len(sys.argv) < 4:
        _allow()
    phase, worktree_path, repo_path = sys.argv[1], sys.argv[2], sys.argv[3]
    track_calls = TRACK_CALLS in sys.argv[4:]
    if phase not in ("pre", "post") or not worktree_path or not repo_path:
        _allow()

    try:
        envelope = json.load(sys.stdin)
    except Exception:
        _allow()
    if not isinstance(envelope, dict) or envelope.get("tool_name") != "Bash":
        _allow()
    tool_input = envelope.get("tool_input") or {}
    if not isinstance(tool_input, dict):
        _allow()
    command = tool_input.get("command", "")
    if not isinstance(command, str) or not command.strip():
        _allow()

    patterns = _load_patterns(repo_path)
    if patterns is None or not _is_test_command(command, patterns):
        _allow()

    if phase == "pre":
        _acquire(worktree_path, repo_path, command)
        if track_calls:
            _mark_call(worktree_path, repo_path, envelope)
    elif track_calls:
        _finish_call(worktree_path, repo_path, envelope)
    else:
        release(worktree_path, repo_path)
    _allow()


if __name__ == "__main__":
    try:
        main()
    except SystemExit:
        raise
    except Exception:
        # Any bug in this hook must never wedge a build — fail open.
        sys.exit(0)
