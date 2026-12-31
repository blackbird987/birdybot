"""Dataclasses and enums for coding CLI instance management."""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from enum import Enum
from pathlib import Path

from bot.textutil import parse_iso_utc


# Tools that indicate code was modified (used for button context detection).
# Claude and Cursor share these names.  Override via provider.code_change_tools
# when a provider with different tool names is added (e.g. Codex).
CODE_CHANGE_TOOLS = frozenset({"Edit", "Write", "NotebookEdit"})


class InstanceType(str, Enum):
    TASK = "task"
    QUERY = "query"
    SCHEDULED = "scheduled"


class InstanceStatus(str, Enum):
    QUEUED = "queued"
    RUNNING = "running"
    COMPLETED = "completed"
    FAILED = "failed"
    KILLED = "killed"


class InstanceOrigin(str, Enum):
    DIRECT = "direct"           # User typed a message or command
    PLAN = "plan"               # [Plan] button
    BUILD = "build"             # [Build It] button
    REVIEW_PLAN = "review_plan" # Autopilot's review loop, and the [Review Plan] button on old cards
    APPLY_REVISIONS = "apply_revisions"  # Autopilot's review loop, and [Apply Revisions] on old cards
    REVIEW_CODE = "review_code" # The chain's review step, and the [Review Code] button on old cards
    TLDR = "tldr"               # [TL;DR] button and /tldr: plain-language recap
    WHERE = "where"             # "Where are we?" in the app and /where: what is done, coming, and waits
    FRESH_SUMMARY = "fresh_summary"  # "Start fresh with a summary": what a new session needs from this one
    COMMIT = "commit"           # The [Commit] button on old cards
    DONE = "done"               # [Done] button — commit + close thread
    RELEASE = "release"         # /release command
    RETRY = "retry"             # [Retry] button
    VERIFY = "verify"           # [Verify] step — test/validate changes
    SENSOR_FIX = "sensor_fix"   # Sensors step — fix deterministic check failures
    VERIFY_RELEASE = "verify_release"  # Autopilot gate: cross-check changelog/commit claims vs diff
    BUILD_AND_SHIP = "build_and_ship"  # [Build & Ship] button
    BG = "bg"                       # /bg command — background task
    RESOLVE_MERGE = "resolve_merge" # [Resolve with Claude] — auto-merge conflict resolver
    PROMPT_REVIEW = "prompt_review"  # Weekly eval-driven review of the bot's own prompt blocks
    JUDGE = "judge"             # Fresh read-only session judging finished work against the owner's words
    STEPBACK = "stepback"       # /stepback: read-only look at where a repo's work is heading
    PLAN_CHECK = "plan_check"   # Chain step: fresh read-only session checking the plan against the repo
    PLAN_CHECK_APPLY = "plan_check_apply"  # Chain step: the author deciding on what the plan check raised
    PEER_ANSWER = "peer_answer"  # Machine link: read-only run on an export, answering the other machine
    PEER_DELIVERY = "peer_delivery"  # Machine link: a no-tools turn telling a thread what came back
    RECAP = "recap"             # End of a chain or Done: read-only turn writing the end card's words


# Origins that belong to the plan workflow (used in lifecycle + button selection)
PLAN_ORIGINS = frozenset({InstanceOrigin.PLAN, InstanceOrigin.REVIEW_PLAN, InstanceOrigin.APPLY_REVISIONS})

# Runs carrying the other machine's text. Claude only, confined by bot/peer_confine.py,
# and kept out of history, eval and everything else a turn normally feeds.
PEER_ORIGINS = frozenset({InstanceOrigin.PEER_ANSWER, InstanceOrigin.PEER_DELIVERY})

# Read-only turns the owner asks a session for, in which it tells about itself:
# docs/design/tldr.md. They answer and change nothing, so every list, offer, tag
# and card stays as the last real turn left it.
TELLS_BACK = frozenset({InstanceOrigin.TLDR, InstanceOrigin.WHERE, InstanceOrigin.FRESH_SUMMARY})

# Worth nothing hours later, so a usage limit plans no retry of them.
ONLY_NOW = frozenset({InstanceOrigin.WHERE, InstanceOrigin.FRESH_SUMMARY})

# What a cut-off run says of itself until somebody finds out more: one that ended
# because the bot was stopping, and one that the next start found still running.
# Shown as it is on the card of a run that does not go on by itself.
INTERRUPTED_MESSAGE = "Cut off by a restart of the bot"
CUT_OFF_TWICE_MESSAGE = (
    "Cut off by a restart of the bot, for the second time in a row. It is not "
    "started again by itself, because this work may be what stops the bot."
)
ORPHANED_MESSAGE = "Bot restarted, instance interrupted"

# Steps that exist only inside a chain. Without that chain nothing reads what
# they come back with, so nobody runs their prompt again on its own.
CHAIN_ONLY_ORIGINS = frozenset({InstanceOrigin.PLAN_CHECK, InstanceOrigin.PLAN_CHECK_APPLY})

# Runs that are not a turn of the thread they ran for. They read work that is
# there already, so they never stand for what the thread did last, and their
# failures are never shown. The list of the same name in bot/engine/lifecycle.py
# is shorter on purpose: those also run without holding the thread.
NOT_A_TURN = TELLS_BACK | frozenset({
    InstanceOrigin.JUDGE, InstanceOrigin.PLAN_CHECK, InstanceOrigin.PROMPT_REVIEW, InstanceOrigin.PEER_ANSWER,
    InstanceOrigin.PEER_DELIVERY, InstanceOrigin.STEPBACK, InstanceOrigin.RECAP,
})

# How long a released spawn wave is followed for a child that was still at work
# then. A child that never started never settles, so this has to end some day.
LATE_REPORT_OWED_FOR = timedelta(days=14)

# Why a chain is paused that a usage limit stopped, as the pause reason in its
# meta (bot/engine/limit_wait.py). LIMIT_WAIT: the stopped run has a planned
# retry and the chain goes on by itself. The others: no retry comes any more, so
# the chain waits for the owner at that same step.
LIMIT_WAIT = "usage_limit"
LIMIT_CANCELLED = "retry_cancelled"
LIMIT_MAX = "retry_max"
LIMIT_FAILED = "retry_failed"
LIMIT_OVER = frozenset({LIMIT_CANCELLED, LIMIT_MAX, LIMIT_FAILED})
LIMIT_REASONS = LIMIT_OVER | {LIMIT_WAIT}

# Runs that are not started again when a restart cut them off. They only read,
# to say something about work that is somewhere else, and whoever asked for them
# asks again: a tap, the next pass of a loop, the next end card.
CUT_OFF_ENDS_ORIGINS = PEER_ORIGINS | TELLS_BACK | {
    InstanceOrigin.PROMPT_REVIEW, InstanceOrigin.JUDGE,
    InstanceOrigin.STEPBACK, InstanceOrigin.RECAP,
}


# Origins that run on the strong build model (config.BUILD_MODEL, default
# opus). Everything NOT listed — direct chat, plan, review_plan,
# apply_revisions, tldr — falls through to DEFAULT_SESSION_MODEL (the lighter
# "thinking" model, e.g. fable). The line: Fable owns everything that is
# still just words; the strong model owns everything that touches real code.
# TLDR is deliberately absent: it restates work that already happened and
# writes no code, so it is words by definition.
#
# Every member here is an origin that a *spawned instance* actually carries.
# BUILD_AND_SHIP and RETRY are deliberately absent: they are button/preset
# actions, never an instance origin. Build & Ship fans out into per-step
# spawns (build, review_code, ...) that each route on their own origin; a
# retry preserves its source instance's origin and model. Routing is applied
# by resolve_spawn_model — spawn_from and the manual-spawn sites (/bg,
# /release, the merge resolver) all funnel origin → model through it.
BUILD_ORIGINS: frozenset[InstanceOrigin] = frozenset({
    InstanceOrigin.JUDGE, InstanceOrigin.PLAN_CHECK,
    InstanceOrigin.BUILD, InstanceOrigin.COMMIT,
    InstanceOrigin.DONE, InstanceOrigin.VERIFY,
    InstanceOrigin.VERIFY_RELEASE, InstanceOrigin.RELEASE,
    InstanceOrigin.SENSOR_FIX, InstanceOrigin.RESOLVE_MERGE,
    InstanceOrigin.BG, InstanceOrigin.REVIEW_CODE,
})


def _parse_origin(value) -> InstanceOrigin:
    """Tolerant origin parse for state deserialization.

    An unknown value (state written by a newer bot version that added an
    origin, then rolled back) degrades to DIRECT instead of crashing the
    whole state load at startup.
    """
    if value is None:
        return InstanceOrigin.DIRECT
    try:
        return InstanceOrigin(value)
    except ValueError:
        logging.getLogger(__name__).warning(
            "Unknown instance origin %r in state — treating as direct", value,
        )
        return InstanceOrigin.DIRECT


# Marker embedded in a merge-result string when the merge itself landed but
# cleanup left the *main repo* in a state where its code will not import.
# Distinct from a merge failure on purpose: the branch is fine, the checkout
# is not, and the two need opposite responses from the caller.
REPO_UNUSABLE_MARKER = "REPO LEFT BROKEN"

# Marker embedded in a merge-result string when the merge landed on a target
# that does not contain the previous release. Nothing about the merge failed.
# The *content* of the last release is missing from what would now ship,
# which is invisible to every version-number check because the number went up.
RELEASE_ORPHANED_MARKER = "RELEASE NOT CONTAINED"


def merge_msg_repo_unusable(msg: str) -> bool:
    """Did the merge land but leave the working tree unusable?

    A failed stash-pop rollback is the known cause: tracked files keep their
    conflict markers, so every Python file that carries one stops parsing and
    the bot cannot restart. This is strictly worse than a merge failure — a
    failed merge changes nothing — so it must not be routed through
    ``merge_msg_is_failure``, which gates branch-cleanup and retry flows.
    """
    return REPO_UNUSABLE_MARKER in msg


def merge_msg_release_orphaned(msg: str) -> bool:
    """Did the merge land on a target missing the previous release?

    Like ``merge_msg_repo_unusable`` this is *not* a merge failure (the
    branch landed exactly as asked), so it must not be routed through
    ``merge_msg_is_failure``, which gates cleanup and retry flows. What it
    gates instead is everything downstream of the merge: shipping this tree
    would un-ship the release it does not contain.
    """
    return RELEASE_ORPHANED_MARKER in msg


def merge_msg_is_failure(msg: str) -> bool:
    """Did ``ClaudeRunner.merge_branch`` report an actual merge failure?

    ``merge_branch`` returns success-prefixed strings (``"Merged into ..."``,
    ``"Already merged ..."``) that may carry trailing stash / push / tag
    warnings containing the word ``"failed"`` (e.g. a stash-pop rollback
    error after a successful merge). A naive ``"failed" in msg.lower()``
    substring check misreads those as merge failures and triggers the
    "Resolve with Claude" flow on a branch that has already landed —
    leaving the user with a "no live branch/worktree" dead-end.

    Only the explicit ``"Merge failed:"`` prefix signals that the branch
    did not land. Other non-failure outputs (``"Merge skipped: ..."``,
    ``"No branch to merge"``, ``"No repo path"``) intentionally match
    none of these and flow through as non-failure — preserving the prior
    substring check's behaviour at every call site that gates cleanup on
    this classifier.
    """
    return msg.startswith("Merge failed:")


def _migrate_message_ids(d: dict) -> dict[str, list[str]]:
    """Backward compat: convert old telegram_message_ids list[int] to new dict format.

    Deprecated: kept to avoid breaking state.json files from older versions.
    """
    if "message_ids" in d:
        return d["message_ids"]
    # Migrate from old format
    old_ids = d.get("telegram_message_ids", [])
    if old_ids:
        return {"telegram": [str(mid) for mid in old_ids]}
    return {}


@dataclass
class Instance:
    id: str                                 # "t-001", "q-004"
    name: str | None                        # Optional human name
    instance_type: InstanceType
    prompt: str
    repo_name: str
    repo_path: str                          # Absolute path (frozen at creation)
    status: InstanceStatus
    session_id: str | None = None           # Claude Code session for --resume
    mode: str = "explore"                   # "explore" or "build"
    branch: str | None = None               # Auto-created branch for build bg tasks
    original_branch: str | None = None      # Branch to merge back into
    worktree_path: str | None = None        # Isolated worktree directory for builds
    created_at: str = ""
    finished_at: str | None = None
    summary: str | None = None
    result_file: str | None = None          # Path to data/results/q-001.md
    diff_file: str | None = None            # Path to data/results/q-001.diff
    error: str | None = None
    cost_usd: float | None = None
    duration_ms: int | None = None
    retry_count: int = 0
    message_ids: dict[str, list[str]] = field(default_factory=dict)  # platform -> [msg_id]
    pid: int | None = None
    schedule_id: str | None = None
    origin: InstanceOrigin = InstanceOrigin.DIRECT
    parent_id: str | None = None       # ID of instance whose button spawned this
    origin_platform: str = "discord"  # Platform that created this instance
    user_id: str = ""                  # User who started this instance
    user_name: str = ""                # Display name of the user
    tools_used: list[str] = field(default_factory=list)  # Tool names used (Edit, Write, TodoWrite...)
    num_turns: int = 0
    input_tokens: int = 0
    output_tokens: int = 0
    # Live-context footer — populated from the latest assistant `message.usage`.
    cache_read_tokens: int = 0
    cache_creation_tokens: int = 0
    context_tokens: int = 0       # input + cache_read + cache_creation
    context_model: str | None = None  # Model name reported in usage (for window lookup)
    # True when this run was launched with --resume (i.e. a session_id already
    # existed at command-build time). session_id is ALWAYS populated after a
    # run, so it can't be used post-hoc to tell a resume from a fresh spawn —
    # eval needs this distinction to judge prompt-cache reuse fairly.
    resumed_session: bool = False
    warning_pinned: bool = False      # 95% context warning already fired (idempotent)
    plan_active: bool = False  # Session has an active plan (for button context)
    code_active: bool = False  # Session has uncommitted code changes (for button context)
    needs_input: bool = False  # AskUserQuestion detected — waiting for user reply
    needs_manual_verification: bool = False  # Verify outcome was `manual` or unrecoverable `fail` under warn — needs a human eyeball
    manual_verify_reason: str | None = None  # WHY: line surfaced in the chain-completion summary
    verify_not_done: str | None = None  # a passing verify's "not done: ..." part, surfaced at chain end
    verify_picture: str | None = None  # the picture a verify made of the change, as it wrote the path
    verify_look_at: str | None = None  # its one line on what to look at in that picture
    verify_no_picture: str | None = None  # why it made none, when it said so
    deferred_revisions: list[str] = field(default_factory=list)  # Medium/Low revisions from plan review
    jsonl_uuid_by_msg_id: dict[str, str] = field(default_factory=dict)  # Discord msg_id -> JSONL assistant uuid (for "Branch from here")
    expand_msg_ids: list[str] = field(default_factory=list)  # Overflow messages posted by Expand, deleted again by Collapse
    result_collapsed: bool = False  # Result was too long to post inline -- the message is a preview card with an Expand button
    card_left_out: bool = False  # Its result card was left to the end card (bot/engine/recap.py): its last message is the status line
    # Access control fields (non-owner sessions)
    is_owner_session: bool = True     # False for granted user sessions
    bash_policy: str = "full"         # current effective policy: "full"=Bash unrestricted; "allowlist"=non-owner allowlist guard; "none"=Bash disabled (e.g. read-only triage floor)
    bash_policy_baseline: str = "full" # un-clamped policy. Inherited verbatim by spawned children so a triage floor on the parent does not propagate forward into a build child.
    vault_eligible: bool = False      # May this run receive vault secrets? Fails closed: is_owner_session defaults True, so a missed path must not be what grants keys. See docs/design/secret-intake.md
    decided_away: bool = False        # A quiet hours run that listed calls under "Decided while you were away" (lifecycle.finalize_run). Shown in Needs you until someone writes in the thread
    quiet_hours: bool = False         # This run's prompt carried the quiet hours block (bot/engine/quiet.py). The eval's unoffered-choice check and the Needs you "decided while you were away" item read it
    unattended: bool = False          # Nobody was waiting for this run (usage_brake.is_unattended). A retry inherits it and a tapped one clears it. Missing on an old record means attended, so it is never held. See docs/design/weekly-brake.md
    woken: bool = False               # Started by a wake, a watch or a nudge in its thread, not by the owner. A retry inherits it like unattended
    nothing_new: bool = False         # Such a run that found nothing (bot/engine/nothing_new.py). No list, tag or parent looks at it: the last run with news still counts
    guest_confined: bool = False      # Sandboxed whatever the repo's setting, because a guest's text is in this run's history. Only ever set, never cleared. See sandbox.stamp_guest and docs/design/session-sandbox.md
    effort: str = "high"             # reasoning effort: low/medium/high/xhigh/max
    model: str | None = None         # CLI model override (e.g. "sonnet" for plan steps)
    cooldown_retry_at: str | None = None   # ISO datetime — auto-retry after usage limit
    cooldown_retries: int = 0              # Count of cooldown retries attempted (capped at 3)
    cooldown_channel_id: str | None = None # Channel to retry in (for cooldown loop)
    limit_gave_up: bool = False            # A usage limit ended this run and it was refused another retry (lifecycle.schedule_cooldown_retry). Written where that is decided, because no reader can tell it from the error text
    # A run that ended because the bot itself was stopping, or that a dead bot
    # left behind. "" = not cut off, "waiting" = goes on at the next start (or
    # its queue entry waits), "went_on" = another run carries it on,
    # "stopped" = cut off and stays a failure. The status stays FAILED, so a
    # reader that shows failures must ask goes_on_by_itself first. See
    # bot/engine/cut_off.py and docs/design/drain-queue.md
    cut_off: str = ""
    live_session_id: str | None = None     # The session the CLI said it is in, written down at once for a crash that leaves no result. session_id only follows at the end, the recovery steps read it
    fresh_from: str | None = None          # The session this run leaves behind for a new one of its own, with a summary (bot/engine/fresh_start.py)
    continues: str | None = None           # The cut-off run this one carries on
    crash_cut: bool = False                # A crash or a stop from outside cut this run off, or one before it in the line it carries on. A second one ends the line; a restart the bot planned never does
    channel_id: str | None = None          # The thread this run was started in. A first turn has no session on its thread yet, so nothing else leads back to it
    # The message behind a typed turn as a restart queue entry, kept while the
    # run is going on and dropped when it ends normally. ``prompt`` holds the
    # built prompt and cannot be replayed without its preamble coming twice.
    replay_entry: dict | None = None
    api_fallback: bool = False            # Force API billing fallback on next run
    session_account: str | None = None   # Account dir whose ~/.claude/projects/ owns session_id (for prefer-on-resume)
    chained_from: str | None = None       # Instance ID of the prior build whose branch+worktree this build was stacked on
    # Worktree-recovery flag: startup found the branch tip OK but the worktree
    # metadata gone AND the working tree had drifted from the branch tip, so
    # automatic re-register would silently overwrite uncommitted work. The
    # recovery scan refused to act and parked the instance for human review.
    manual_recovery_needed: bool = False
    manual_recovery_reason: str | None = None
    # SHA of the default branch at the moment this conceptual session first
    # spawned. Anchors the "what shipped while I was away" check on every
    # resume/compaction so a context-exhausted agent doesn't silently rebuild
    # work merged onto master after it started. Captured lazily on first
    # prompt build when None and inherited through spawn_from.
    master_baseline_head: str | None = None
    # Path-poisoning: file paths the model tried to edit in the main repo
    # instead of the worktree (caught by the worktree-guard hook OR detected
    # post-run). Surfaces in the zero-diff halt notice so the user sees what
    # actually happened instead of "Build had no changes." (t-3920)
    path_poisoning: list[str] = field(default_factory=list)
    # Finishup-nudge counter: number of corrective continuation turns already
    # spent on this conceptual build (parent's count + 1 on the nudged child).
    # The no-commit guard refuses to nudge an instance whose counter is >= 1,
    # so a build that still won't commit after its one nudge falls through to
    # the rescue → WIP-preserve → halt path instead of looping. (t-5592)
    finishup_nudges: int = 0
    # [BOT_CMD: /spawn] — depth of this conceptual session in a spawn chain.
    # Top-level session = 0; spawned by depth-0 = 1; etc. The directive handler
    # caps recursion at depth 1 to prevent fan-out runaway.
    spawn_depth: int = 0
    # Audit marker — thread_ids of every child /spawn dispatched from this
    # instance, in dispatch order (a single response may spawn several).
    # Persisted alongside the instance so post-hoc inspection of state.json
    # shows which parent instance launched which child threads.
    spawn_dispatched_thread_ids: list[str] = field(default_factory=list)
    # Orchestrator join: set once this instance's spawn wave has been reported
    # back to the thread (all children settled, or the wave timed out and was
    # released partially). The join itself is DERIVED — each child's state is
    # recomputed from its own thread/instance records, so nothing here can go
    # stale — but the release is a one-shot side effect (a post + an
    # auto-resume), and this flag is what makes it idempotent across the
    # per-child finalize callbacks and the timeout sweep racing each other.
    spawn_wave_released: bool = False
    # Orchestrator join: set once the dispatch loop that created this wave has
    # finished handing out ALL its children. Children are appended to the
    # roster above one at a time, so a child that fails instantly could
    # otherwise finalize while later siblings are still being created — the
    # join would see a roster of one, call it complete, and silently drop the
    # rest. A wave is not joinable until it is sealed.
    spawn_wave_sealed: bool = False
    # Orchestrator join: how many times a child of THIS wave parking on a
    # question has auto-resumed the parent. A parent answers its child, the
    # child can ask again, and that exchange has no natural end — so the wave
    # carries its budget, like every other self-driving loop in the bot.
    spawn_blocked_resumes: int = 0
    # Orchestrator join: children whose story this wave could NOT close cleanly
    # when it was released — anything that was not a plain completion (still
    # running, never started, parked on a question, failed, killed). Those are
    # the only children a later terminal outcome may be reported for: a child
    # the wave already reported as COMPLETED is done, and a subsequent turn in
    # its thread is ordinary follow-up chat, not a straggler, so it must not
    # wake the parent. Written once, at release.
    spawn_wave_unresolved_thread_ids: list[str] = field(default_factory=list)
    # Orchestrator join: children of this wave whose report arrived AFTER the
    # wave had already closed, and which have therefore been delivered on their
    # own. A released wave used to swallow a late child's finalize entirely, so
    # a straggler that a partial release had written off as "never came back"
    # finished, wrote a full report, and told nobody. Recorded per child so a
    # re-finalize (retry, replay) cannot post the same report twice.
    spawn_late_reported_thread_ids: list[str] = field(default_factory=list)
    # Orchestrator join: the children that had not settled when the wave was
    # released, each with its state then ({thread_id: "running"}). The sweep
    # follows these and no others until it has sent the one late report of each: a
    # chain that ends by a button or at a restart starts no run, so nothing calls
    # for it. A child that had already failed is not followed. None: not released,
    # or released before this was written down, and then nothing is followed.
    spawn_wave_left: dict[str, str] | None = None
    _accounts_tried: set[str] = field(default_factory=set)  # Ephemeral: tracks accounts tried this run (not persisted)
    # Ephemeral: True when on_verify_release fail-closed because the verifier
    # output was unparseable (vs real phantom_bullets in the verdict). Read by
    # the chain dispatcher to pick a ping headline that matches the body
    # ("couldn't be parsed" vs "flagged phantom claims"). Not persisted — the
    # chain doesn't re-enter verify_release on resume; the user clicks Amend /
    # Continue instead.
    _verifier_parse_failed: bool = False
    # Ephemeral: set by the runner's autocompact-thrash recovery just before it
    # re-spawns, consumed (and cleared) by _build_command so the resumed agent
    # is told why its predecessor was killed and that its edits are still on
    # disk. Not persisted — it describes one attempt, not the instance.
    _context_thrash_retry: bool = False
    # Ephemeral: the secret filter's notice for this turn (what it hid from the
    # previous reply in this thread). Set by lifecycle.run_instance from the
    # store, prepended once and cleared by _build_command. Not persisted.
    _hidden_note: str | None = None
    # Ephemeral companion to the above: the note naming an oversized
    # auto-attached instruction file (bot/claude/context_bloat.py), set and
    # cleared on exactly the same schedule. Empty when the transcript named
    # nothing, which is the common case.
    _context_bloat_note: str | None = None
    # Ephemeral twin of the above for the memory guard: holds the recovery note
    # text (not a bool — the numbers are the substance) set just before the
    # runner re-spawns a session it reaped for memory, or one the operating
    # system OOM-killed (the two notes share this slot), consumed and cleared
    # by _build_command. Not persisted; it describes one attempt.
    _memory_kill_note: str | None = None
    # Third of the same family, for the context-overflow recovery: holds the
    # pre-built note (recovery preamble + the thread's quoted recent history)
    # handed to the FRESH session that replaces one whose transcript could not
    # be compacted. Text rather than a bool because the briefing is assembled
    # by the platform layer, which the runner cannot reach from _build_command.
    # Not persisted; it describes one attempt.
    _context_overflow_note: str | None = None

    @property
    def goes_on_by_itself(self) -> bool:
        """Cut off by a restart, and carried on without anybody's help.

        Such a run is FAILED in the registry, because it did not finish, but
        it is no failure to show or to report: its work goes on.
        """
        return self.cut_off in ("waiting", "went_on")

    @property
    def stopped_by_limit(self) -> bool:
        """A usage limit ended this run, whether or not a retry is planned.

        Its answer is no answer: a step that reads one must hand the run back
        as it is, and the chain keeps its steps (bot/engine/limit_wait.py).
        """
        return bool(self.cooldown_retry_at) or self.limit_gave_up

    def late_reports_owed(self) -> list[str]:
        """The children of this run's released wave that still get a late report.

        Those that had not settled at the release and have not been reported since.
        Empty for an open wave, because only a release writes them down, and for
        one past ``LATE_REPORT_OWED_FOR``.
        """
        if not self.spawn_wave_left:
            return []
        since = parse_iso_utc(self.finished_at or self.created_at)
        if since is None or since < datetime.now(timezone.utc) - LATE_REPORT_OWED_FOR:
            return []
        return [tid for tid in self.spawn_wave_left
                if tid not in self.spawn_late_reported_thread_ids]

    def mark_cut_off(self, *, planned: bool = False) -> None:
        """A stop or a crash of the bot ended this run. Decide if it goes on.

        At most once in a row: a session whose own work takes the bot down
        would otherwise do that again after every start. A restart that the bot
        planned itself (*planned*) says nothing about the run, so it does not
        count. A scheduled job has no thread to go on in, and a repeating one
        comes back by itself.
        """
        ends = (
            (self.crash_cut and not planned)
            or self.origin in CUT_OFF_ENDS_ORIGINS
            or self.instance_type == InstanceType.SCHEDULED
        )
        self.crash_cut = self.crash_cut or not planned
        self.cut_off = "stopped" if ends else "waiting"

    def display_id(self) -> str:
        if self.name:
            return f"[{self.id}:{self.name}]"
        return f"[{self.id}]"

    def read_result_text(self) -> str:
        """Return result-file text, or "" if missing/unreadable.

        Best-effort read used by heuristic eval and workflow parsers —
        any read failure (missing path, IO error, decode error) collapses
        to "" so callers don't need to wrap every read in try/except.
        """
        if not self.result_file:
            return ""
        try:
            return Path(self.result_file).read_text(encoding="utf-8")
        except Exception:
            return ""

    def to_dict(self) -> dict:
        return {
            "id": self.id,
            "name": self.name,
            "instance_type": self.instance_type.value,
            "prompt": self.prompt,
            "repo_name": self.repo_name,
            "repo_path": self.repo_path,
            "status": self.status.value,
            "session_id": self.session_id,
            "mode": self.mode,
            "branch": self.branch,
            "original_branch": self.original_branch,
            "worktree_path": self.worktree_path,
            "created_at": self.created_at,
            "finished_at": self.finished_at,
            "summary": self.summary,
            "result_file": self.result_file,
            "diff_file": self.diff_file,
            "error": self.error,
            "cost_usd": self.cost_usd,
            "duration_ms": self.duration_ms,
            "retry_count": self.retry_count,
            "message_ids": self.message_ids,
            "pid": self.pid,
            "schedule_id": self.schedule_id,
            "origin": self.origin.value,
            "parent_id": self.parent_id,
            "origin_platform": self.origin_platform,
            "user_id": self.user_id,
            "user_name": self.user_name,
            "tools_used": self.tools_used,
            "num_turns": self.num_turns,
            "input_tokens": self.input_tokens,
            "output_tokens": self.output_tokens,
            "cache_read_tokens": self.cache_read_tokens,
            "cache_creation_tokens": self.cache_creation_tokens,
            "context_tokens": self.context_tokens,
            "context_model": self.context_model,
            "resumed_session": self.resumed_session,
            "warning_pinned": self.warning_pinned,
            "plan_active": self.plan_active,
            "code_active": self.code_active,
            "needs_input": self.needs_input,
            "needs_manual_verification": self.needs_manual_verification,
            "manual_verify_reason": self.manual_verify_reason,
            "verify_not_done": self.verify_not_done,
            "verify_picture": self.verify_picture,
            "verify_look_at": self.verify_look_at,
            "verify_no_picture": self.verify_no_picture,
            "deferred_revisions": self.deferred_revisions,
            "jsonl_uuid_by_msg_id": self.jsonl_uuid_by_msg_id,
            "expand_msg_ids": self.expand_msg_ids,
            "result_collapsed": self.result_collapsed,
            "card_left_out": self.card_left_out,
            "is_owner_session": self.is_owner_session,
            "bash_policy": self.bash_policy,
            "bash_policy_baseline": self.bash_policy_baseline,
            "vault_eligible": self.vault_eligible,
            "guest_confined": self.guest_confined,
            "quiet_hours": self.quiet_hours,
            "unattended": self.unattended,
            "woken": self.woken,
            "nothing_new": self.nothing_new,
            "decided_away": self.decided_away,
            "effort": self.effort,
            "model": self.model,
            "cooldown_retry_at": self.cooldown_retry_at,
            "cooldown_retries": self.cooldown_retries,
            "cooldown_channel_id": self.cooldown_channel_id,
            "limit_gave_up": self.limit_gave_up,
            "cut_off": self.cut_off,
            "live_session_id": self.live_session_id,
            "fresh_from": self.fresh_from,
            "continues": self.continues,
            "crash_cut": self.crash_cut,
            "channel_id": self.channel_id,
            "replay_entry": self.replay_entry,
            "api_fallback": self.api_fallback,
            "session_account": self.session_account,
            "chained_from": self.chained_from,
            "manual_recovery_needed": self.manual_recovery_needed,
            "manual_recovery_reason": self.manual_recovery_reason,
            "master_baseline_head": self.master_baseline_head,
            "path_poisoning": self.path_poisoning,
            "finishup_nudges": self.finishup_nudges,
            "spawn_depth": self.spawn_depth,
            "spawn_dispatched_thread_ids": self.spawn_dispatched_thread_ids,
            "spawn_wave_released": self.spawn_wave_released,
            "spawn_wave_sealed": self.spawn_wave_sealed,
            "spawn_blocked_resumes": self.spawn_blocked_resumes,
            "spawn_late_reported_thread_ids": self.spawn_late_reported_thread_ids,
            "spawn_wave_unresolved_thread_ids": self.spawn_wave_unresolved_thread_ids,
            "spawn_wave_left": self.spawn_wave_left,
        }

    @classmethod
    def from_dict(cls, d: dict) -> Instance:
        return cls(
            id=d["id"],
            name=d.get("name"),
            instance_type=InstanceType(d["instance_type"]),
            prompt=d["prompt"],
            repo_name=d["repo_name"],
            repo_path=d["repo_path"],
            status=InstanceStatus(d["status"]),
            session_id=d.get("session_id"),
            mode=d.get("mode", "explore"),
            branch=d.get("branch"),
            original_branch=d.get("original_branch"),
            worktree_path=d.get("worktree_path"),
            created_at=d.get("created_at", ""),
            finished_at=d.get("finished_at"),
            summary=d.get("summary"),
            result_file=d.get("result_file"),
            diff_file=d.get("diff_file"),
            error=d.get("error"),
            cost_usd=d.get("cost_usd"),
            duration_ms=d.get("duration_ms"),
            retry_count=d.get("retry_count", 0),
            message_ids=_migrate_message_ids(d),
            pid=d.get("pid"),
            schedule_id=d.get("schedule_id"),
            origin=_parse_origin(d.get("origin")),
            parent_id=d.get("parent_id"),
            origin_platform=d.get("origin_platform", "discord"),
            user_id=d.get("user_id", ""),
            user_name=d.get("user_name", ""),
            tools_used=d.get("tools_used", []),
            num_turns=d.get("num_turns", 0),
            input_tokens=d.get("input_tokens", 0),
            output_tokens=d.get("output_tokens", 0),
            cache_read_tokens=d.get("cache_read_tokens", 0),
            cache_creation_tokens=d.get("cache_creation_tokens", 0),
            context_tokens=d.get("context_tokens", 0),
            context_model=d.get("context_model"),
            resumed_session=d.get("resumed_session", False),
            warning_pinned=d.get("warning_pinned", False),
            plan_active=d.get("plan_active", False),
            code_active=d.get("code_active", False),
            needs_input=d.get("needs_input", False),
            needs_manual_verification=d.get("needs_manual_verification", False),
            manual_verify_reason=d.get("manual_verify_reason"),
            verify_not_done=d.get("verify_not_done"),
            verify_picture=d.get("verify_picture"),
            verify_look_at=d.get("verify_look_at"),
            verify_no_picture=d.get("verify_no_picture"),
            deferred_revisions=d.get("deferred_revisions", []),
            jsonl_uuid_by_msg_id=d.get("jsonl_uuid_by_msg_id", {}),
            expand_msg_ids=d.get("expand_msg_ids", []),
            result_collapsed=d.get("result_collapsed", False),
            card_left_out=d.get("card_left_out", False),
            is_owner_session=d.get("is_owner_session", True),
            bash_policy=d.get("bash_policy", "full"),
            # Default missing baseline to "full" — NOT to the loaded bash_policy.
            # Legacy state from a triage-clamped chain has bash_policy="none"
            # persisted; mirroring that into baseline would freeze the leak we
            # are fixing. For non-owner instances the grant is the source of
            # truth and re-asserts before the next spawn.
            bash_policy_baseline=d.get("bash_policy_baseline", "full"),
            vault_eligible=d.get("vault_eligible", False),
            guest_confined=d.get("guest_confined", False),
            quiet_hours=d.get("quiet_hours", False),
            unattended=d.get("unattended", False),
            woken=d.get("woken", False),
            nothing_new=d.get("nothing_new", False),
            decided_away=d.get("decided_away", False),
            effort=d.get("effort", "high"),
            model=d.get("model"),
            cooldown_retry_at=d.get("cooldown_retry_at"),
            cooldown_retries=d.get("cooldown_retries", 0),
            cooldown_channel_id=d.get("cooldown_channel_id"),
            limit_gave_up=d.get("limit_gave_up", False),
            cut_off=d.get("cut_off", ""),
            live_session_id=d.get("live_session_id"),
            fresh_from=d.get("fresh_from"),
            continues=d.get("continues"),
            # Before this field every cut counted, so a stored one still does.
            crash_cut=bool(d.get("crash_cut", d.get("cut_off") or d.get("continues"))),
            channel_id=d.get("channel_id"),
            replay_entry=d.get("replay_entry"),
            api_fallback=d.get("api_fallback", False),
            session_account=d.get("session_account"),
            chained_from=d.get("chained_from"),
            manual_recovery_needed=d.get("manual_recovery_needed", False),
            manual_recovery_reason=d.get("manual_recovery_reason"),
            master_baseline_head=d.get("master_baseline_head"),
            path_poisoning=d.get("path_poisoning", []),
            finishup_nudges=d.get("finishup_nudges", 0),
            spawn_depth=d.get("spawn_depth", 0),
            # Legacy single-value key migrates into the list form.
            spawn_dispatched_thread_ids=(
                d.get("spawn_dispatched_thread_ids")
                or ([d["spawn_dispatched_thread_id"]]
                    if d.get("spawn_dispatched_thread_id") else [])
            ),
            spawn_wave_released=d.get("spawn_wave_released", False),
            spawn_wave_sealed=d.get("spawn_wave_sealed", False),
            spawn_blocked_resumes=d.get("spawn_blocked_resumes", 0),
            spawn_late_reported_thread_ids=(
                d.get("spawn_late_reported_thread_ids") or []
            ),
            spawn_wave_unresolved_thread_ids=(
                d.get("spawn_wave_unresolved_thread_ids") or []
            ),
            spawn_wave_left=d.get("spawn_wave_left"),
        )


@dataclass
class RunResult:
    session_id: str | None = None
    result_text: str = ""
    cost_usd: float = 0.0
    duration_ms: int = 0
    duration_api_ms: int = 0
    is_error: bool = False
    error_message: str | None = None
    tools_used: list[str] = field(default_factory=list)  # Unique tool names used
    bash_commands: list[str] = field(default_factory=list)  # Bash commands run (for eval)
    num_turns: int = 0
    input_tokens: int = 0
    output_tokens: int = 0
    # Usage snapshot from the last assistant event — used by the context footer
    cache_read_tokens: int = 0
    cache_creation_tokens: int = 0
    context_tokens: int = 0          # input + cache_read + cache_creation
    model: str | None = None         # Model name reported in usage
    needs_input: bool = False  # AskUserQuestion detected — waiting for user reply
    usage_limit_reset: object = None  # datetime | None — when usage limit resets (set by parser)
    # Why an auto-retry was scheduled, when it wasn't the plain "you hit your
    # own usage limit" case. Display-only — picks the wording in
    # schedule_cooldown_retry so a dead backup account doesn't get reported to
    # the user as a usage limit they never hit.
    retry_reason: str | None = None
    api_fallback_used: bool = False   # True if result came from API billing fallback
    last_assistant_uuid: str | None = None  # JSONL uuid of final assistant message (for "Branch from here")
    # Recovery exhausted: layer-3 path fired (rebuild + cross-account both failed,
    # session_id was dropped and a fresh session was created).  The thread's prior
    # context is unrecoverable from this run's perspective.  commands.py surfaces
    # this to the user so the dementia is visible instead of silent.
    session_recovery_exhausted: bool = False
    # True iff the runner's on_recovery callback fired successfully for this run
    # (Layer 4 of t-3541).  Used by commands.py to suppress the older terse
    # post-completion notice when the richer mid-run callback warning already
    # posted — avoids posting two near-identical warnings for the same event.
    recovery_warning_posted: bool = False
    # Path-poisoning: list of main-repo paths the model tried to edit during
    # this run (caught by the worktree-guard hook OR detected post-run by
    # scanning recorded tool inputs against the worktree path). Empty when no
    # poisoning observed. The lifecycle layer surfaces this to the user with
    # a clear message instead of the old "Build had no changes" silence.
    path_poisoning: list[str] = field(default_factory=list)
    # True when this run ended because we successfully fired
    # ``proc.terminate()`` via ``kill_and_wait`` (Steer / resolve-cancel)
    # AND the exit shape matched a kill. The lifecycle layer reads this to
    # classify as KILLED with a quiet tombstone instead of a red FAILED
    # embed. On Windows the returncode after terminate is always 1, so
    # this collapses to "we called terminate" — see runner._stream_output
    # for the rationale and Windows limitation.
    killed_intentionally: bool = False
    # Kill reason set when an intentional kill fired via kill_and_wait.
    # "steer" — user asked for a replacement run (suppress kill embed entirely)
    # "kill"  — user asked to terminate, no replacement run coming
    # None    — automatic kill (timeout, watchdog) or no intentional kill
    kill_reason: str | None = None
    # True when the caller that fired the kill will itself rewrite the live
    # progress message — the Kill button edits the very message it was
    # attached to, turning it into "Killed <id>" with Retry/Log buttons.
    # Lifecycle then skips its own terminal edit so a slow finalize can't
    # overwrite that card.  Typed /kill has no such message (it posts a fresh
    # one), so it leaves this False and lifecycle resolves the progress card
    # itself — otherwise the card is stranded on "thinking..." forever.
    kill_owns_card: bool = False
    # Set when the per-session memory guard reaped this run's process tree
    # (bot.claude.memory). Carries the ready-made recovery note, numbers already
    # filled in, for the attempt that resumes: a plain bool would force the
    # resume path to re-measure a tree that no longer exists. Distinct from
    # ``killed_intentionally`` on purpose — nobody asked for this, it is a real
    # failure with a specific cause, and the user needs to see it as one.
    memory_kill_note: str | None = None
    # The newest tool_use the stream showed, repeats included. tools_used is
    # de-duplicated in first-seen order, so its last entry is not this; an
    # out-of-memory resume needs to tell the session what it was doing when
    # the kill landed.
    last_tool: str = ""
    # The CLI's own exit status, as _stream_output saw it. None on the paths
    # that synthesise a result without one (the memory and lifetime reaps,
    # AskUserQuestion, the end-of-turn watchdog). Read by the out-of-memory
    # classifier, which acts on a SIGKILL (-9 or 137), and on a SIGTERM (-15
    # or 143) only when the scope's journal records an OOM kill.
    exit_code: int | None = None
    # Set when the operating system, not the bot, SIGKILLed this run for
    # memory (systemd-oomd shooting the session scope, or the kernel at its
    # memory.max). The pre-formatted note the resumed attempt is told, the
    # same shape as memory_kill_note, which is the bot's own reap.
    oom_kill_note: str | None = None
    # True when the bot was stopping and that is what ended this run, or kept
    # it from starting. Nobody asked for it and nothing is wrong with the run:
    # it goes on at the next start (bot/engine/cut_off.py). Never set together
    # with killed_intentionally, and never for a reap or an out-of-memory kill.
    interrupted: bool = False


class KillOutcome(str, Enum):
    """Return value from runner.kill_and_wait — tells the caller whether the
    lifecycle finalize ran (status flip already happened) or whether the 10s
    force-clear fired (caller must flip status itself)."""
    NOT_RUNNING = "not_running"   # instance wasn't active
    FINALIZED = "finalized"       # lifecycle's finally block ran
    FORCE_CLEARED = "force_cleared"  # 10s timeout — caller owns status flip


# Valid gate types for autopilot phase boundaries.
# - mechanical: pure refactor (rename, move, format) — autopilot flies through
# - design:     human input wanted on approach before starting — pause pre-phase
# - risk:       production-behavior change — pause for human review post-phase
PHASE_GATES = frozenset({"mechanical", "design", "risk"})


@dataclass
class Phase:
    """One declared phase from a multi-phase plan."""
    id: str                    # short slug, e.g. "p1"
    title: str                 # human-readable label
    gate: str                  # one of PHASE_GATES
    reason: str = ""           # optional one-line rationale from the plan

    def to_dict(self) -> dict:
        return {"id": self.id, "title": self.title, "gate": self.gate, "reason": self.reason}

    @classmethod
    def from_dict(cls, d: dict) -> Phase:
        return cls(
            id=d["id"],
            title=d.get("title", ""),
            gate=d.get("gate", "mechanical"),
            reason=d.get("reason", ""),
        )


@dataclass
class ChainPhaseState:
    """Tracks position in a multi-phase build chain.

    Persists across reboots so a chain can be resumed mid-phase. The build
    step in the autopilot chain consults this to know which phase to spawn,
    whether to pause for a gate, and where to pick up after a restart.
    """
    phases: list[Phase] = field(default_factory=list)
    cursor: int = 0                          # index of the phase currently in flight (0-based)
    paused_at: str | None = None             # None | "pre" | "post" — gate the chain is waiting at
    pre_phase_head: str | None = None        # git SHA captured BEFORE the phase spawned (for empty-diff guard + reboot recovery)
    worktree_path: str | None = None         # shared worktree across all phases of the chain
    first_build_id: str | None = None        # instance id of the first phase build (so later phases can copy_branch)

    def current(self) -> Phase | None:
        if 0 <= self.cursor < len(self.phases):
            return self.phases[self.cursor]
        return None

    def is_done(self) -> bool:
        return self.cursor >= len(self.phases)

    def to_dict(self) -> dict:
        return {
            "phases": [p.to_dict() for p in self.phases],
            "cursor": self.cursor,
            "paused_at": self.paused_at,
            "pre_phase_head": self.pre_phase_head,
            "worktree_path": self.worktree_path,
            "first_build_id": self.first_build_id,
        }

    @classmethod
    def from_dict(cls, d: dict) -> ChainPhaseState:
        return cls(
            phases=[Phase.from_dict(p) for p in d.get("phases", [])],
            cursor=d.get("cursor", 0),
            paused_at=d.get("paused_at"),
            pre_phase_head=d.get("pre_phase_head"),
            worktree_path=d.get("worktree_path"),
            first_build_id=d.get("first_build_id"),
        )


@dataclass
class Watch:
    """An event-triggered self-wake: resume a thread when a JOB finishes.

    A ``Schedule`` with ``resume_thread=True`` fires on a clock — the session
    guesses a delay. A ``Watch`` fires on an EVENT: the watched process exits,
    or a done-marker appears in its log. When it trips it does not invent a new
    resume path — it calls ``store.add_wake`` and becomes exactly such a
    Schedule, so the runaway cap, the busy re-arm, ``_replay_to_thread`` and
    the unattended-turn protocol are all inherited unchanged.

    ``pid_start`` is field 22 of ``/proc/<pid>/stat`` (process start time in
    clock ticks) captured at arm time. PIDs are recycled; comparing the start
    token means a recycled PID reads as "gone" rather than as "still running",
    which would otherwise hold a thread until the safety timeout.
    """
    id: str                      # "w-001"
    channel_id: str
    prompt: str                  # resume prompt (the ~~~watch body)
    label: str = ""
    pid: int | None = None
    pid_start: str = ""          # /proc/<pid>/stat field 22 at arm time
    # True when the pid was ALREADY gone the moment the watch was armed. That
    # is either an honest "it finished during my turn" or a captured WRAPPER
    # pid (setsid/nohup forks when the caller is a process-group leader), and
    # the two are indistinguishable from here — so the resume prompt says so
    # instead of reporting a job that may never have run as finished.
    pid_dead_at_arm: bool = False
    log_path: str = ""
    log_root: str = ""           # Set for a sandboxed session: the log stays under here
    progress_re: str = ""        # 1 group -> percent, 2 groups -> cur/total
    done_re: str = ""            # alternative trigger: marker in the log tail
    armed_at: str = ""
    timeout_at: str = ""
    every_secs: int = 120        # heartbeat refresh cadence
    heartbeat_msg_id: str | None = None
    last_beat_at: str = ""
    progress: str = ""           # "45%", as the last heartbeat read it from the log
    repo_name: str = ""
    repo_path: str = ""
    # The session said (needs=you) that this only ends by something the owner
    # does. Never read from prose.
    asks_owner: bool = False

    def to_dict(self) -> dict:
        return {
            "id": self.id,
            "channel_id": self.channel_id,
            "prompt": self.prompt,
            "label": self.label,
            "pid": self.pid,
            "pid_start": self.pid_start,
            "pid_dead_at_arm": self.pid_dead_at_arm,
            "log_path": self.log_path,
            "progress_re": self.progress_re,
            "done_re": self.done_re,
            "armed_at": self.armed_at,
            "timeout_at": self.timeout_at,
            "every_secs": self.every_secs,
            "heartbeat_msg_id": self.heartbeat_msg_id,
            "last_beat_at": self.last_beat_at,
            "progress": self.progress,
            "repo_name": self.repo_name,
            "repo_path": self.repo_path,
            "asks_owner": self.asks_owner,
        }

    @classmethod
    def from_dict(cls, d: dict) -> Watch:
        return cls(
            id=d["id"],
            channel_id=d["channel_id"],
            prompt=d.get("prompt", ""),
            label=d.get("label", ""),
            pid=d.get("pid"),
            pid_start=d.get("pid_start", ""),
            pid_dead_at_arm=d.get("pid_dead_at_arm", False),
            log_path=d.get("log_path", ""),
            progress_re=d.get("progress_re", ""),
            done_re=d.get("done_re", ""),
            armed_at=d.get("armed_at", ""),
            timeout_at=d.get("timeout_at", ""),
            every_secs=d.get("every_secs", 120),
            heartbeat_msg_id=d.get("heartbeat_msg_id"),
            last_beat_at=d.get("last_beat_at", ""),
            progress=d.get("progress", ""),
            repo_name=d.get("repo_name", ""),
            repo_path=d.get("repo_path", ""),
            asks_owner=d.get("asks_owner", False),
        )


@dataclass
class Schedule:
    id: str                     # "s-001"
    prompt: str
    repo_name: str
    repo_path: str
    mode: str = "explore"       # "explore" or "build"
    interval_secs: int | None = None    # For recurring
    run_at: str | None = None           # ISO time for one-shot
    is_recurring: bool = True
    last_run_at: str | None = None
    next_run_at: str | None = None
    last_summary: str | None = None     # For smart diffing
    enabled: bool = True
    # Self-wake (resume_thread=True): instead of spawning a fresh instance and
    # broadcasting to The Ark, fire this schedule by resuming the session in
    # channel_id via _replay_to_thread. Set by check_wake_request, which always
    # makes a one-shot; a recurring one (is_recurring=True) is a *nudge*,
    # declared in config/nudges.json and reconciled in by bot.engine.nudges.
    resume_thread: bool = False
    channel_id: str | None = None
    # Stable identity for a declared nudge, matching the key in
    # config/nudges.json. Empty for everything else. Reconciliation matches on
    # this rather than on the generated id, so a nudge survives edits to its
    # prompt and cannot be duplicated across restarts.
    label: str = ""
    # Only for a one-shot wake: why the thread waits, in the session's own words
    # (redacted, one line), whether that only ends by something the owner does
    # (needs=you), and whether the owner started it early. An owner's start is
    # never held by the weekly brake.
    reason: str = ""
    asks_owner: bool = False
    owner_started: bool = False

    def to_dict(self) -> dict:
        return {
            "id": self.id,
            "prompt": self.prompt,
            "repo_name": self.repo_name,
            "repo_path": self.repo_path,
            "mode": self.mode,
            "interval_secs": self.interval_secs,
            "run_at": self.run_at,
            "is_recurring": self.is_recurring,
            "last_run_at": self.last_run_at,
            "next_run_at": self.next_run_at,
            "last_summary": self.last_summary,
            "enabled": self.enabled,
            "resume_thread": self.resume_thread,
            "channel_id": self.channel_id,
            "label": self.label,
            "reason": self.reason,
            "asks_owner": self.asks_owner,
            "owner_started": self.owner_started,
        }

    @classmethod
    def from_dict(cls, d: dict) -> Schedule:
        return cls(
            id=d["id"],
            prompt=d["prompt"],
            repo_name=d["repo_name"],
            repo_path=d["repo_path"],
            mode=d.get("mode", "explore"),
            interval_secs=d.get("interval_secs"),
            run_at=d.get("run_at"),
            is_recurring=d.get("is_recurring", True),
            last_run_at=d.get("last_run_at"),
            next_run_at=d.get("next_run_at"),
            last_summary=d.get("last_summary"),
            enabled=d.get("enabled", True),
            resume_thread=d.get("resume_thread", False),
            channel_id=d.get("channel_id"),
            label=d.get("label", ""),
            reason=d.get("reason", ""),
            asks_owner=d.get("asks_owner", False),
            owner_started=d.get("owner_started", False),
        )
