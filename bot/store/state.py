"""Instance metadata store: persistence, instances, costs, settings and queries.

The other domains are mixins: repos, accounts, schedules and chains.
"""

from __future__ import annotations

import atexit
import json
import logging
import os
import shutil
import tempfile
import threading
import time
from collections.abc import Callable, Iterable
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, NamedTuple

from bot.fsutil import fsync_dir, fsync_file, set_aside_corrupt
from bot.textutil import parse_iso_utc
from bot import paths, replay_queue
from bot.claude import sandbox
from bot.claude.types import (
    NOT_A_TURN,
    ORPHANED_MESSAGE,
    Instance,
    InstanceOrigin,
    InstanceStatus,
    InstanceType,
    Schedule,
    Watch,
)
from bot.store.accounts import AccountsMixin
from bot.store.chains import ChainsMixin
from bot.store.peer import PeerMixin
from bot.store.records import AutoFixState, DeployState
from bot.store.repos import ReposMixin, _publish_repo_roots
from bot.store.schedules import SchedulesMixin

log = logging.getLogger(__name__)

# Absolute paths recorded per instance that are later OPENED — the working
# tree, the build worktree, the account dir that owns the session, and the two
# artefact files behind /log and /diff (also read back when a forum thread
# rebuilds its history). Untranslated, those two are the quiet failure: the
# instance list renders fine and the button just returns nothing.
#
# `prompt` and `path_poisoning` also contain absolute paths
# and are deliberately left alone — they are a record of what was said and
# done, not a handle to open, and rewriting them would falsify history rather
# than repair it.
_INSTANCE_PATH_FIELDS = (
    "repo_path", "worktree_path", "session_account", "result_file", "diff_file",
)
# Maps whose KEYS are account directories.
_ACCOUNT_KEYED = (
    "account_cooldowns", "account_cooldown_fps", "model_cooldowns", "account_alerts",
    "login_expiry_warnings",
)


def _localise_paths(data: dict) -> None:
    """Rewrite stored absolute paths into this machine's spelling, in place.

    The state file is shared verbatim between machines that reach the same
    directories under different names (a mounted Windows drive read from
    Linux, and the same drive read from Windows). Every path in it is correct
    for whichever machine wrote it last, so it is translated on the way in
    rather than migrated on disk — that keeps both machines writing freely and
    means neither has to run a conversion before it can start.

    Unknown paths pass through untouched, so a machine with no path map behaves
    exactly as it did before this existed.
    """
    repos = data.get("repos")
    if isinstance(repos, dict):
        for name, path in list(repos.items()):
            if isinstance(path, str):
                repos[name] = paths.translate(path)

    # The blurb cache records the path it was derived from and re-derives when
    # it differs. Untranslated, the other machine's spelling never matches and
    # every refresh on this machine re-reads the files the cache exists to skip.
    descs = data.get("repo_descriptions")
    if isinstance(descs, dict):
        for entry in descs.values():
            if isinstance(entry, dict) and isinstance(entry.get("path"), str):
                entry["path"] = paths.translate(entry["path"])

    for inst in data.get("instances") or []:
        if not isinstance(inst, dict):
            continue
        for field in _INSTANCE_PATH_FIELDS:
            value = inst.get(field)
            if isinstance(value, str) and value:
                inst[field] = paths.translate(value)

    # A schedule fires unattended, so a repo path spelled for the other machine
    # fails with nobody watching.
    for sched in data.get("schedules") or []:
        if isinstance(sched, dict) and isinstance(sched.get("repo_path"), str):
            sched["repo_path"] = paths.translate(sched["repo_path"])

    # Cooldowns and outage records are keyed by account directory. Left
    # untranslated, a cooldown set under the other machine's spelling is
    # invisible here — the account reads as free, gets spawned, and fails
    # again on the same limit.
    for key in _ACCOUNT_KEYED:
        table = data.get(key)
        if not isinstance(table, dict):
            continue
        merged: dict = {}
        for k, v in table.items():
            local = paths.translate(k) if isinstance(k, str) else k
            if local in merged and merged[local] != v:
                # Two spellings of one account carrying different records.
                # Normal saves can't produce this (the whole table is rewritten
                # in the local spelling every time), so it means a hand-edited
                # file — worth a line in the log rather than a value that
                # vanishes without explanation.
                log.warning(
                    "%s: %r and %r are the same account with different records "
                    "— keeping the first", key, k, local,
                )
                continue
            merged[local] = v
        data[key] = merged


class StateUnreadable(Exception):
    """No copy of the state can be used. Nothing on disk was changed.

    The bot must not start then: with empty memory, its first save would write
    over what a person can still rescue.
    """


# Ids handed out after the copy was made are in branches and threads already. Far
# enough past them that none is given out twice.
_COUNTER_JUMP = 1000

# How long a save waits for the one before it. A disk that takes longer is stuck,
# and nothing the bot does may stand still for that.
_DISK_PATIENCE = 10.0

_NOT_OURS = "it holds no repos and no sessions, so the bot did not write it"


class _Copy(NamedTuple):
    """One of the two state files as it was read. ``data`` is None when it does not parse."""
    path: Path
    data: dict | None
    why: str = ""
    stamp: tuple[int, int] | None = None  # None: there is no file

    @property
    def foreign(self) -> bool:
        return self.data is not None and not {"repos", "instances"} & self.data.keys()


class _Snapshot(NamedTuple):
    number: int
    payload: str
    backup: bool


def _stamp(st: os.stat_result) -> tuple[int, int]:
    """Which version of a file this is. A rename keeps it, any outside edit changes it."""
    return st.st_mtime_ns, st.st_ino


def _read_copy(path: Path) -> _Copy:
    try:
        with path.open("rb") as f:
            stamp = _stamp(os.fstat(f.fileno()))
            raw = f.read()
    except FileNotFoundError:
        return _Copy(path, None, "it is missing")
    except OSError as exc:
        return _Copy(path, None, f"it cannot be read ({exc.strerror or type(exc).__name__})", (0, 0))
    if not raw.strip():
        return _Copy(path, None, "it is empty", stamp)
    try:
        data = json.loads(raw.decode("utf-8"))
    except Exception as exc:
        return _Copy(path, None, f"it is not valid JSON ({exc})", stamp)
    if not isinstance(data, dict):
        return _Copy(path, None, "it is not a JSON object", stamp)
    return _Copy(path, data, stamp=stamp)


def _read_records(
    kind: str, items: Iterable[tuple[str | None, Any]], build: Callable[[Any], Any],
    left_out: list[dict] | None,
) -> dict[str, Any]:
    """Build every record. A bad one raises, or goes on ``left_out`` when that is given.

    An item with no name of its own is kept under its record's id.
    """
    out: dict[str, Any] = {}
    for number, (name, raw) in enumerate(items, 1):
        try:
            record = build(raw)
            out[name if name is not None else record.id] = record
        except Exception as exc:
            rid = name or (raw.get("id") if isinstance(raw, dict) else None) or f"number {number}"
            bad = {"kind": kind, "id": str(rid)[:80], "why": f"{type(exc).__name__}: {exc}"[:120]}
            if left_out is None:
                raise ValueError(f"{kind} {bad['id']} does not read ({bad['why']})") from exc
            left_out.append(bad)
    return out


def _read_fields(data: dict, left_out: list[dict] | None = None) -> dict[str, Any]:
    """The store's fields out of a parsed state file. Changes nothing in the store.

    Raises when anything the bot cannot do without does not read. With ``left_out``
    a single bad record does not: it is noted there and the rest is returned.
    """
    # Deliberately isolated from the rest, which raises. A path rewrite failing is
    # a degradation (paths stay in the other machine's spelling); it must never
    # escalate to refusing the state.
    try:
        _localise_paths(data)
    except Exception:
        log.exception("Path localisation failed, loading paths as stored")
    for key, want in (
        ("instances", list), ("schedules", list), ("watches", list),
        ("repos", dict), ("platform_state", dict), ("autopilot_chains", dict),
        ("autopilot_chain_meta", dict), ("deploy_state", dict), ("auto_fix_state", dict),
    ):
        if key in data and not isinstance(data[key], want):
            raise ValueError(f"{key} is a {type(data[key]).__name__}, not a {want.__name__}")

    def unnamed(key: str) -> Iterable[tuple[None, Any]]:
        return ((None, raw) for raw in data.get(key, []))

    # A value that is not a dict is kept as a marker, not read as "nothing
    # sandboxed": sandbox.setting_for then refuses runs rather than opening them.
    raw_sandboxed = data.get("sandboxed_repos", {})
    return {
        "_instances": _read_records("session", unnamed("instances"), Instance.from_dict, left_out),
        "_repos": data.get("repos", {}),
        "_repo_descriptions": data.get("repo_descriptions", {}),
        "_dormant_repos": set(data.get("dormant_repos", []) or []),
        "_sandboxed_repos": (
            raw_sandboxed if isinstance(raw_sandboxed, dict) else {"__corrupt__": raw_sandboxed}
        ),
        "_active_repo": data.get("active_repo"),
        "_task_counter": int(data.get("task_counter", 0)),
        "_query_counter": int(data.get("query_counter", 0)),
        "_schedule_counter": int(data.get("schedule_counter", 0)),
        "_daily_cost": data.get("daily_cost", 0.0),
        "_cost_date": data.get("cost_date", ""),
        "_total_cost": data.get("total_cost", 0.0),
        "_mode": data.get("mode", "explore"),
        "_context": data.get("context"),
        "_aliases": data.get("aliases", {}),
        "_active_session_id": data.get("active_session_id"),
        "_verbose_level": data.get("verbose_level", 1),
        "_effort": data.get("effort", "high"),
        "_platform_state": data.get("platform_state", {}),
        "_autopilot_chains": data.get("autopilot_chains", {}),
        "_autopilot_chain_meta": data.get("autopilot_chain_meta", {}),
        "_chain_kwargs": data.get("chain_kwargs", {}),
        "_pending_merges": data.get("pending_merges", {}),
        "_scheduled_merges": data.get("scheduled_merges", {}),
        "_chain_plan_overrides": data.get("chain_plan_overrides", {}),
        "_chain_deferred": data.get("chain_deferred", {}),
        "_chain_phases": data.get("chain_phases", {}),
        "_chain_entry_sha": data.get("chain_entry_sha", {}),
        "_peer_asked": data.get("peer_asked", {}),
        "_peer_received": data.get("peer_received", {}),
        "_peer_cursors": data.get("peer_cursors", {}),
        "_peer_daily": data.get("peer_daily", {}),
        "_choice_offers": data.get("choice_offers", {}) or {},
        "_suggestions": data.get("suggestions", {}) or {},
        "_recaps": data.get("recaps", {}) or {},
        "_app_sends": data.get("app_sends", {}) or {},
        "_snoozes": data.get("snoozes", {}) or {},
        "_hidden_notes": data.get("hidden_notes", {}) or {},
        "_deploy_state": _read_records(
            "deploy", data.get("deploy_state", {}).items(), DeployState.from_dict, left_out),
        "_deploy_configs": data.get("deploy_configs", {}),
        "_auto_fix_state": _read_records(
            "auto-fix", data.get("auto_fix_state", {}).items(), AutoFixState.from_dict, left_out),
        "_active_provider": data.get("active_provider"),
        "_fallback_cost": data.get("fallback_cost", 0.0),
        "_fallback_cost_date": data.get("fallback_cost_date", ""),
        "_account_cooldowns": data.get("account_cooldowns", {}),
        "_account_cooldown_fps": data.get("account_cooldown_fps", {}),
        "_model_cooldowns": data.get("model_cooldowns", {}),
        "_account_alerts": data.get("account_alerts", {}),
        "_login_expiry_warnings": data.get("login_expiry_warnings", {}),
        "_schedules": _read_records("schedule", unnamed("schedules"), Schedule.from_dict, left_out),
        "_watch_counter": int(data.get("watch_counter", 0)),
        "_watches": _read_records("watch", unnamed("watches"), Watch.from_dict, left_out),
        "_state_notice": data.get("state_notice"),
    }


class WorkRuns(NamedTuple):
    """The runs of one thread, for whoever tells how its work ended.

    ``turns`` is oldest first and has no helper runs (``NOT_A_TURN``). ``check`` is
    the newest final check of the newest ``build``, never one of a build before it.
    ``card`` is the run that wrote the words of its newest end card.
    """
    turns: tuple[Instance, ...] = ()
    first: Instance | None = None
    build: Instance | None = None
    check: Instance | None = None
    newest: Instance | None = None
    card: Instance | None = None

    @property
    def named(self) -> list[Instance]:
        """The runs a message about this work can name or quote."""
        return [run for run in (self.first, self.build, self.check, self.newest, self.card)
                if run is not None]


class StateStore(ReposMixin, AccountsMixin, SchedulesMixin, ChainsMixin, PeerMixin):
    """In-memory state with atomic JSON persistence."""

    def __init__(self, state_file: Path, results_dir: Path, retention_days: int = 7,
                 max_retained: int = 250):
        self._file = state_file
        self._results_dir = results_dir
        self._retention_days = retention_days
        self._max_retained = max_retained

        self._instances: dict[str, Instance] = {}
        self._repos: dict[str, str] = {}       # name -> path
        # name -> {"text", "source", "sig", "mtime", "path"} — the derived
        # Control Room blurb, cached so a refresh is stat-only.
        # See bot/engine/repo_desc.py.
        self._repo_descriptions: dict[str, dict] = {}
        # Repos hidden from Discord's sidebar and every picker. Display-only:
        # a dormant repo stays registered and its path stays resolvable, so
        # old threads still resume. See list_active_repos().
        self._dormant_repos: set[str] = set()
        # Session sandbox settings by resolved repo path (bot/claude/sandbox.py).
        self._sandboxed_repos: dict = {}
        self._active_repo: str | None = None
        self._task_counter: int = 0
        self._query_counter: int = 0
        self._schedule_counter: int = 0
        self._daily_cost: float = 0.0
        self._cost_date: str = ""               # YYYY-MM-DD
        self._total_cost: float = 0.0
        self._mode: str = "explore"
        self._context: str | None = None
        self._aliases: dict[str, str] = {}      # name -> prompt
        self._schedules: dict[str, Schedule] = {}
        # Ids of the timers whose turn is going on right now. Their row goes only
        # after that turn, so in between it says nothing about what is to come.
        # Never saved, and apart from the rows, which a reload replaces.
        self.firing_wakes: set[str] = set()
        # Event-triggered self-wakes (see bot/engine/watches.py). Kept apart
        # from _schedules because they are polled on a condition, not a
        # clock — a watch only becomes a Schedule at the moment it trips.
        self._watches: dict[str, Watch] = {}
        self._watch_counter: int = 0
        self._active_session_id: str | None = None  # Current conversation session
        self._verbose_level: int = 1  # 0=silent, 1=normal, 2=detailed
        self._effort: str = "high"  # reasoning effort: low/medium/high/xhigh/max
        self._platform_state: dict[str, dict] = {}  # platform -> arbitrary state
        self._autopilot_chains: dict[str, list[str]] = {}  # session_id -> remaining steps
        self._autopilot_chain_meta: dict[str, dict] = {}  # session_id -> {status, updated_at}
        # Chain entry-point kwargs (label + silent_close), persisted so a
        # resumed chain (Continue button or reboot recovery) restores the
        # originating identity rather than defaulting back to "Autopilot".
        self._chain_kwargs: dict[str, dict] = {}  # session_id -> {label, silent_close, hold_reason?, decided_merge?}
        self._pending_merges: dict[str, dict] = {}  # instance_id -> pending merge metadata
        # Auto-merge veto window: instance_id -> {channel_id, session_id,
        # repo_name, branch, merge_at, held, created_at}. Distinct from
        # _pending_merges (which is FAILED-merge recovery) — this is a
        # SUCCESS-path countdown: a completed build branch scheduled to
        # auto-merge unless the user taps Hold before merge_at.
        self._scheduled_merges: dict[str, dict] = {}
        # Conversational-chain plan handoff: session_id -> plan text the agent
        # wrote from the conversation and handed to a /chain directive. Read as
        # the highest-priority source by _extract_latest_plan_text; cleared when
        # the chain finishes (queue empties).
        self._chain_plan_overrides: dict[str, str] = {}
        self._chain_deferred: dict[str, list[str]] = {}  # session_id -> deferred revisions
        self._chain_phases: dict[str, dict] = {}  # session_id -> ChainPhaseState dict
        self._chain_entry_sha: dict[str, str] = {}  # session_id -> HEAD sha snapshot
        # Questions between machines. See bot/store/peer.py.
        self._peer_asked: dict[str, dict] = {}
        self._peer_received: dict[str, dict] = {}
        self._peer_cursors: dict[str, str] = {}
        self._peer_daily: dict[str, dict] = {}
        # Open /choices offers, one per channel: {channel_id: {instance_id,
        # msg_id, labels, offered_at, repo}}. Its own key, not on Instance,
        # because instances are pruned and an offer must outlive a restart.
        self._choice_offers: dict[str, dict] = {}
        self._suggestions: dict[str, dict] = {}
        # The end card's open items, one record per channel (bot/engine/recap.py
        # owns the rules): {channel_id: {msg_id, posted_at, repo, headline,
        # open_items, held, instance_id, branch_instance_id, cards}}. Its own
        # key for the same reason as the offers above: it decides whether the
        # thread may close, so it must outlive a restart and an instance prune.
        self._recaps: dict[str, dict] = {}
        # What the own app sent, one record per message or tapped choice:
        # {client_id: {thread_id, message_ids, at}} (bot/discord/app_inbox.py
        # owns the rules). A retry after a lost answer finds its id here and
        # starts nothing, and ``message_ids`` are the bot's posts in Discord
        # that hold the owner's own words (bot/discord/mirror.py).
        self._app_sends: dict[str, dict] = {}
        # thread id -> until when the owner put it off (docs/design/needs-you.md)
        self._snoozes: dict[str, dict] = {}
        # What the outbound secret filter hid from a thread's replies since the
        # session was last told, one note per channel: {channel_id: {hits, at}},
        # hits being kinds (or key names in an owner thread). The session's
        # next turn in that thread reads it once (bot/claude/runner/
        # prompt_build.py). Kinds and counts only, never a value.
        self._hidden_notes: dict[str, dict] = {}
        self._deploy_state: dict[str, DeployState] = {}  # repo_name -> deploy state
        self._deploy_configs: dict[str, dict] = {}  # repo_name -> deploy config
        self._auto_fix_state: dict[str, AutoFixState] = {}  # "repo:trigger" -> state
        self._active_provider: str | None = None  # Runtime provider override
        self._fallback_cost: float = 0.0     # Rolling daily API fallback spend
        self._fallback_cost_date: str = ""   # YYYY-MM-DD for fallback cost reset
        # account_dir -> ISO timestamp of usage-limit reset.  Persisted across
        # reboots so a build triggered immediately after restart doesn't waste
        # a CLI invocation on a known-cooldown account (the t-3452 dementia).
        self._account_cooldowns: dict[str, str] = {}
        # account_dir -> credentials fingerprint captured when that cooldown was
        # recorded.  A usage limit belongs to the *account*, but the cooldown is
        # keyed by *directory* — and a `/login` can swap which account lives in a
        # directory (2026-08-14: a new subscription was signed into ~/.claude,
        # inheriting the old account's weekly-limit cooldown and refusing every
        # spawn on a subscription with full quota).  Comparing fingerprints at
        # load makes that recoverable without an .env edit.
        self._account_cooldown_fps: dict[str, str] = {}
        # account_dir -> ISO timestamp of the PRIMARY model's own limit reset
        # (e.g. Fable 5 quota).  Separate from _account_cooldowns: the account
        # stays usable for other models, so this only downgrades — never
        # refuses spawns.
        self._model_cooldowns: dict[str, str] = {}
        # account_dir -> {"reason": str, "since": ISO, "notified": bool,
        #                 "snooze_until": ISO|None, "resolved": bool,
        #                 "cred_fp": str|None}.  Tracks accounts sidelined for
        # auth (logged out / OAuth dead) so the Ark notice fires exactly once
        # per outage instead of once per failed task, and survives reboot.
        # "resolved" marks an outage that's over but still owes an all-clear
        # post; "cred_fp" fingerprints the credentials file the verdict was
        # reached against, so a later login is recognisable across a restart.
        self._account_alerts: dict[str, dict] = {}
        # {account_dir -> ISO expiry}: the login end date The Ark has already
        # warned about, so the heads-up fires once per login rather than once
        # a minute, and a fresh /login (a later date) can be told apart.
        self._login_expiry_warnings: dict[str, str] = {}
        self._dirty: bool = False  # Dirty flag — mark_dirty() defers save to auto-save loop
        # What the last start had to do to get a state at all, until The Ark was told
        # (boot_recovery.post_state_notice).
        self._state_notice: dict | None = None

        # How a save reaches the disk (docs/design/state-saves.md). ``_queue``
        # guards the numbers and the one waiting snapshot, ``_disk`` the file. Both
        # can be taken again by the thread that holds them, because the Ctrl+Break
        # handler saves on whatever the main thread was doing.
        self._queue = threading.Condition(threading.RLock())
        self._disk = threading.RLock()
        self._thread: threading.Thread | None = None
        self._stuck = False            # the writer did not end in time: never wait for the disk again
        self._waiting: _Snapshot | None = None
        self._number = 0               # of the newest snapshot taken
        self._written = 0              # of the newest snapshot on disk
        self._last_mtime = 0           # ns, to notice an outside edit
        # The version this store last wrote or read. None: what is there is not ours,
        # and must not become the backup.
        self._on_disk: tuple[int, int] | None = None
        self._backup_behind = False    # saved since the backup was last refreshed

        self._load()

    # --- Persistence ---

    @property
    def _backup_file(self) -> Path:
        return self._file.with_suffix(".bak")

    def _load(self) -> None:
        """Fill this store from ``state.json``, else from the copy next to it.

        Raises ``StateUnreadable`` when neither can be used. A complete older copy
        goes before a newer one with a bad record in it: what a record that does not
        read stood for is a guess. Only when both have one, the newest is used
        without it. After going back to an older bot version both hold the same
        value it does not know, and that must not keep the bot down.
        """
        main, back = _read_copy(self._file), _read_copy(self._backup_file)
        if main.stamp is None and back.stamp is None:
            log.info("No state file found, starting fresh")
            return
        # On its own such a file is a first start somebody prepared. With a copy next
        # to it, something wrote over the state.
        if main.foreign and back.stamp is not None:
            main = main._replace(data=None, why=_NOT_OURS)
        if back.foreign:
            back = back._replace(data=None, why=_NOT_OURS)

        why = {c.path.name: c.why for c in (main, back)}
        newest_first = sorted((main, back), key=lambda c: c.stamp or (0, 0), reverse=True)
        for used, strict in [(main, True), (back, True), *((c, False) for c in newest_first)]:
            if used.data is None:
                continue
            left_out: list[dict] = []
            try:
                fields = _read_fields(used.data, None if strict else left_out)
                break
            except Exception as exc:
                why[used.path.name] = str(exc)
        else:
            raise StateUnreadable("; ".join(f"{name}: {text}" for name, text in why.items()))

        if used is main and not left_out:
            self._adopt(fields)
            self._on_disk = main.stamp
            self._last_mtime = main.stamp[0] if main.stamp else 0
            return
        self._restore(main, used, fields, left_out, why[main.path.name])

    def _restore(
        self, main: _Copy, used: _Copy, fields: dict, left_out: list[dict], why: str,
    ) -> None:
        """Go on from ``used``, with the damaged files kept. Raises before it changes anything.

        ``state.json`` is only moved away when the backup is complete enough to go
        on from: a crash before the save below then finds it missing with a copy.
        """
        kept: Path | None = None
        aside: Path | None = None
        try:
            if left_out:
                # The next save, or the next refresh of the backup, would take the
                # records that are left out with it.
                kept = set_aside_corrupt(used.path, keep=True)
            if used is not main and main.stamp is not None:
                aside = set_aside_corrupt(self._file)
        except OSError as exc:
            if kept is not None:
                kept.unlink(missing_ok=True)
            raise StateUnreadable(
                f"{self._file.name}: {why}. The damaged file could not be kept aside, "
                f"so nothing is written over it ({exc})") from exc

        self._adopt(fields)
        if used is not main:
            self._task_counter += _COUNTER_JUMP
            self._query_counter += _COUNTER_JUMP
            self._schedule_counter += _COUNTER_JUMP
            self._watch_counter += _COUNTER_JUMP
        self._state_notice = {
            "what": ("records" if used is main else
                     "missing" if main.stamp is None else "unreadable"),
            "at": time.time(),
            "copy_at": None if used is main else used.stamp[0] / 1e9,
            "kept": [p.name for p in (aside, kept) if p is not None],
            "left_out": left_out,
        }
        log.error(
            "%s could not be used as it is: %s. Went on from %s%s. Kept: %s", self._file.name, why,
            used.path.name, f" without {len(left_out)} record(s)" if left_out else "",
            ", ".join(self._state_notice["kept"]) or "nothing, there was no file")
        for bad in left_out:
            log.error("Left out of the state: %s %s (%s)", bad["kind"], bad["id"], bad["why"])
        # With no backup, so the copy this came from stays until the next refresh.
        self.save(wait=True)

    def _adopt(self, fields: dict[str, Any]) -> None:
        """Swap in what ``_read_fields`` read, all of it at once."""
        self.__dict__.update(fields)
        _publish_repo_roots(self._repos)
        # Migration: pre-meta chain queues have no status record. Drop them
        # rather than guess: a stale unmetered chain that resumes after
        # reboot is exactly the bug this field exists to prevent.
        for sid in [s for s in self._autopilot_chains if s not in self._autopilot_chain_meta]:
            log.warning(
                "Dropping unmetered autopilot chain on load: session=%s steps=%s",
                sid, self._autopilot_chains.pop(sid),
            )
            self.mark_dirty()
        log.info("Loaded state: %d instances, %d repos, %d schedules",
                 len(self._instances), len(self._repos), len(self._schedules))

    def reload_if_changed(self) -> bool:
        """Re-read state from disk if the file was modified externally.
        Returns True if a reload occurred."""
        # A snapshot on its way to the disk replaces the outside edit in a moment.
        if self._number != self._written or not self._disk.acquire(blocking=False):
            return False
        try:
            return self._reload_if_changed()
        finally:
            self._disk.release()

    def _reload_if_changed(self) -> bool:
        try:
            current = self._file.stat().st_mtime_ns if self._file.exists() else 0
        except OSError:
            return False
        if current <= self._last_mtime:
            return False
        self._last_mtime = current
        self._on_disk = None
        # Unsaved changes win: this process owns the file, and the next
        # auto-save overwrites the outside edit either way. Reloading over
        # them would silently drop records created since the last save.
        if self._dirty:
            log.warning("State file changed externally with unsaved changes "
                        "pending; keeping memory, the next save overwrites it")
            return False
        # All of it is read before anything in memory changes: a half-written or
        # corrupt file must leave memory alone, or the next save would write the
        # damage back.
        copy = _read_copy(self._file)
        try:
            if copy.data is None or copy.foreign:
                raise ValueError(copy.why or _NOT_OURS)
            fields = _read_fields(copy.data)
        except Exception as exc:
            log.error("State file changed externally but does not read; keeping memory: %s", exc)
            return False
        log.info("State file changed externally, reloading")
        self._adopt(fields)
        self._on_disk = copy.stamp
        self._last_mtime = copy.stamp[0] if copy.stamp else current
        return True

    # --- what a start had to do to get a state (boot_recovery.post_state_notice) ---

    @property
    def state_notice(self) -> dict | None:
        return self._state_notice

    def clear_state_notice(self) -> None:
        self._state_notice = None
        self.save(wait=True)

    # --- /choices offers (bot/engine/directives/choices.py owns the rules) ---

    def get_choice_offer(self, channel_id: str) -> dict | None:
        return self._choice_offers.get(str(channel_id))

    def put_choice_offer(self, channel_id: str, offer: dict) -> None:
        self._choice_offers[str(channel_id)] = offer
        self.save()

    def pop_choice_offer(self, channel_id: str) -> dict | None:
        """Remove and return the channel's offer. Synchronous on purpose: a
        tap claims the offer with no await between the check and this."""
        offer = self._choice_offers.pop(str(channel_id), None)
        if offer is not None:
            self.save()
        return offer

    def list_choice_offers(self) -> dict[str, dict]:
        return dict(self._choice_offers)

    # --- suggested replies (bot/engine/directives/suggest.py owns the rules) ---

    def put_suggestion(self, thread_id: str, entry: dict) -> None:
        self._suggestions[str(thread_id)] = entry
        self.save()

    def pop_suggestion(self, thread_id: str) -> dict | None:
        entry = self._suggestions.pop(str(thread_id), None)
        if entry is not None:
            self.save()
        return entry

    def list_suggestions(self) -> dict[str, dict]:
        return dict(self._suggestions)

    # --- secret-filter notes (bot/platform/redact.py decides what was hidden) ---

    def put_hidden_note(self, channel_id: str, note: dict) -> None:
        self._hidden_notes[str(channel_id)] = note
        self.save()

    def get_hidden_note(self, channel_id: str) -> dict | None:
        return self._hidden_notes.get(str(channel_id))

    def pop_hidden_note(self, channel_id: str) -> dict | None:
        note = self._hidden_notes.pop(str(channel_id), None)
        if note is not None:
            self.save()
        return note

    # --- end card records (bot/engine/recap.py owns the rules) ---

    def get_recap(self, channel_id: str) -> dict | None:
        return self._recaps.get(str(channel_id))

    def put_recap(self, channel_id: str, record: dict) -> None:
        """A newer card supersedes the older one: one record per channel.

        Records older than 30 days are dropped on the way, so threads that
        never get another card do not keep one forever.
        """
        cutoff = time.time() - 30 * 86400
        for cid in [c for c, r in self._recaps.items()
                    if not isinstance(r, dict)
                    or float(r.get("posted_at") or 0) < cutoff]:
            self._recaps.pop(cid, None)
        self._recaps[str(channel_id)] = record
        self.save()

    def list_recaps(self) -> dict[str, dict]:
        return dict(self._recaps)

    # --- what the own app sent (bot/discord/app_inbox.py owns the rules) ---

    APP_SENDS_MAX = 2000
    APP_SENDS_DAYS = 90

    def get_app_send(self, client_id: str) -> dict | None:
        return self._app_sends.get(client_id)

    def put_app_send(self, client_id: str, thread_id: str, message_ids: list[str]) -> None:
        """Remember a send, on disk before this returns. Called again for the same one
        it fills in where that stands, and the send is as old as it was.

        Old records go on the way, by age and then by count. Past that a mirror
        reads as the bot's own message again, which only a thread nobody touched
        for months can notice.
        """
        now = time.time()
        cutoff = now - self.APP_SENDS_DAYS * 86400
        kept = {cid: r for cid, r in self._app_sends.items()
                if isinstance(r, dict) and float(r.get("at") or 0) >= cutoff}
        earlier = kept.get(client_id)
        # Written in order, so the first ones are the oldest.
        for cid in [] if earlier else list(kept)[:max(0, len(kept) - self.APP_SENDS_MAX + 1)]:
            del kept[cid]
        kept[client_id] = {
            "thread_id": str(thread_id), "message_ids": [str(m) for m in message_ids],
            "at": earlier["at"] if earlier else round(now, 3),
        }
        self._app_sends = kept
        self.save(wait=True)

    def drop_app_send(self, client_id: str) -> None:
        """Nothing came of it, so its id is free again."""
        if self._app_sends.pop(client_id, None) is not None:
            self.save()

    def list_app_sends(self) -> dict[str, dict]:
        return dict(self._app_sends)

    # A record still counts after it ran out: what it kept back is as old as the
    # moment it came back. So it outlives the longest age limit in waiting.py.
    SNOOZE_KEEP_DAYS = 10

    def get_snooze(self, thread_id: str) -> dict | None:
        return self._snoozes.get(str(thread_id))

    def put_snooze(self, thread_id: str, record: dict | None, *, now: float, persist: bool = True) -> None:
        """Store one, or drop it, on disk before this returns. Old ones go on the way.
        Without ``persist`` the caller saves, for several at once."""
        cutoff = now - self.SNOOZE_KEEP_DAYS * 86400
        kept = {tid: r for tid, r in self._snoozes.items()
                if isinstance(r, dict) and float(r.get("until") or 0) >= cutoff}
        kept.pop(str(thread_id), None)
        if record is not None:
            kept[str(thread_id)] = record
        self._snoozes = kept
        if persist:
            self.save(wait=True)
        else:
            self.mark_dirty()

    def list_snoozes(self) -> dict[str, dict]:
        return dict(self._snoozes)

    def mark_dirty(self) -> None:
        """Mark state as changed — actual write deferred to auto-save loop."""
        self._dirty = True

    def save_if_dirty(self, backup: bool = False) -> None:
        """Write to disk only if state has changed since last save.

        With ``backup`` also when it was saved since the backup was refreshed. Most
        saves are direct ones with no backup, and they leave nothing marked.
        """
        if self._dirty or (backup and self._backup_behind):
            self.save(backup=backup)

    def _serialize(self) -> str:
        """Build a JSON snapshot of all state. Compact separators — the file is
        machine-read, so pretty-printing several MB is pure CPU waste (cuts
        serialize time ~4x vs indent=2)."""
        data = {
            "instances": [i.to_dict() for i in self._instances.values()],
            "repos": self._repos,
            "repo_descriptions": self._repo_descriptions,
            "dormant_repos": sorted(self._dormant_repos),
            "sandboxed_repos": self._sandboxed_repos,
            "active_repo": self._active_repo,
            "task_counter": self._task_counter,
            "query_counter": self._query_counter,
            "schedule_counter": self._schedule_counter,
            "daily_cost": self._daily_cost,
            "cost_date": self._cost_date,
            "total_cost": self._total_cost,
            "mode": self._mode,
            "context": self._context,
            "aliases": self._aliases,
            "active_session_id": self._active_session_id,
            "verbose_level": self._verbose_level,
            "effort": self._effort,
            "platform_state": self._platform_state,
            "autopilot_chains": self._autopilot_chains,
            "autopilot_chain_meta": self._autopilot_chain_meta,
            "chain_kwargs": self._chain_kwargs,
            "pending_merges": self._pending_merges,
            "scheduled_merges": self._scheduled_merges,
            "chain_plan_overrides": self._chain_plan_overrides,
            "chain_deferred": self._chain_deferred,
            "chain_phases": self._chain_phases,
            "chain_entry_sha": self._chain_entry_sha,
            "peer_asked": self._peer_asked,
            "peer_received": self._peer_received,
            "peer_cursors": self._peer_cursors,
            "peer_daily": self._peer_daily,
            "choice_offers": self._choice_offers,
            "suggestions": self._suggestions,
            "recaps": self._recaps,
            "app_sends": self._app_sends,
            "snoozes": self._snoozes,
            "hidden_notes": self._hidden_notes,
            "deploy_state": {k: v.to_dict() for k, v in self._deploy_state.items()},
            "deploy_configs": self._deploy_configs,
            "auto_fix_state": {k: v.to_dict() for k, v in self._auto_fix_state.items()},
            "active_provider": self._active_provider,
            "fallback_cost": self._fallback_cost,
            "fallback_cost_date": self._fallback_cost_date,
            "account_cooldowns": self._account_cooldowns,
            "account_cooldown_fps": self._account_cooldown_fps,
            "model_cooldowns": self._model_cooldowns,
            "account_alerts": self._account_alerts,
            "login_expiry_warnings": self._login_expiry_warnings,
            "schedules": [s.to_dict() for s in self._schedules.values()],
            "watches": [w.to_dict() for w in self._watches.values()],
            "watch_counter": self._watch_counter,
            "state_notice": self._state_notice,
        }
        return json.dumps(data, separators=(",", ":"))

    def _write_payload(self, payload: str, backup: bool) -> bool:
        """Put a snapshot on the disk, whole or not at all. False when that failed."""
        try:
            self._file.parent.mkdir(parents=True, exist_ok=True)
            fd, tmp_path = tempfile.mkstemp(
                dir=str(self._file.parent), prefix=self._file.name + ".", suffix=".tmp"
            )
            try:
                with os.fdopen(fd, "w", encoding="utf-8") as f:
                    f.write(payload)
                    fsync_file(f)
                # The rename keeps both, so an outside edit right after it is not
                # taken for this one.
                stamp = _stamp(os.stat(tmp_path))
                # Refresh the last-known-good backup only when asked (periodic).
                rotated = backup and self._rotate_backup()
                os.replace(tmp_path, str(self._file))  # atomic overwrite
            except BaseException:
                Path(tmp_path).unlink(missing_ok=True)
                raise
            fsync_dir(self._file.parent)
        except Exception:
            log.exception("Failed to save state")
            return False
        self._on_disk = stamp
        self._last_mtime = stamp[0]
        self._backup_behind = not rotated
        return True

    def _rotate_backup(self) -> bool:
        """Make the current file the .bak without copying it (best effort).

        A hard link names the same bytes twice, so the replace that follows
        repoints state.json at the new snapshot and leaves .bak holding the
        old one: no 4 MB copy, and state.json never stops existing in between,
        which a rename of the live file would cost. A filesystem without hard
        links falls back to the copy.

        Only a file this store wrote or read: anything else on disk may be what
        the backup is there to repair.
        """
        if self._on_disk is None:
            return False
        bak = self._backup_file
        tmp_bak = bak.with_name(bak.name + ".tmp")
        try:
            tmp_bak.unlink(missing_ok=True)
            try:
                os.link(self._file, tmp_bak)
                same = tmp_bak
            except FileNotFoundError:
                return False
            except OSError:
                shutil.copy2(str(self._file), str(tmp_bak))
                with tmp_bak.open("rb+") as f:
                    fsync_file(f)
                same = self._file
            if _stamp(os.stat(same)) != self._on_disk:
                log.warning("%s was changed by something else, so the backup stays as it is",
                            self._file.name)
                tmp_bak.unlink(missing_ok=True)
                return False
            os.replace(tmp_bak, bak)
            return True
        except OSError:
            log.warning("The backup of the state could not be refreshed", exc_info=True)
            try:
                tmp_bak.unlink(missing_ok=True)
            except OSError:
                pass
            return False

    def save(self, backup: bool = False, *, wait: bool = False) -> None:
        """Save everything. With the writer thread on, the disk part happens there.

        The caller then goes on before it is on disk, and a hard kill in that
        moment loses it. ``wait=True`` returns after the attempt, and is for a caller
        that next does something which cannot be taken back and counts on this save
        (docs/design/state-saves.md lists them). A write that fails never raises: it
        is logged and tried again at the next tick. ``backup=True`` also refreshes
        the .bak.
        """
        with self._queue:
            snapshot = _Snapshot(self._number + 1, self._serialize(), backup)
            self._number = snapshot.number
            self._dirty = False
            if self._waiting is not None and self._waiting.backup:
                snapshot = snapshot._replace(backup=True)
            if self._thread is not None and not wait:
                self._waiting = snapshot
                self._queue.notify()
                return
            self._waiting = None
        self._write(snapshot)

    def _write(self, snapshot: _Snapshot) -> None:
        """The disk part of a save. A failure leaves the store dirty, so the next tick retries."""
        if not self._disk.acquire(timeout=0 if self._stuck else _DISK_PATIENCE):
            log.error("State not saved: the disk still holds an earlier save")
            self._dirty = True
            return
        try:
            if snapshot.number <= self._written:
                # A newer one overtook it. Its backup is still owed.
                self._backup_behind |= snapshot.backup
            elif self._write_payload(snapshot.payload, snapshot.backup):
                self._written = snapshot.number
            else:
                self._dirty = True
        finally:
            self._disk.release()

    def start_writer(self) -> None:
        """From here on ``save()`` leaves the disk to a thread. Only ``bot/app.py`` calls this.

        Forcing 4 MB onto a busy disk takes up to a second and a half, and the event
        loop would stand still for it.
        """
        with self._queue:
            if self._thread is not None:
                return
            self._stuck = False
            self._thread = threading.Thread(
                target=self._write_waiting, name="state-writer", daemon=True)
            self._thread.start()
        # For an exit that never reaches the shutdown in app.run.
        atexit.register(self.stop_writer)

    def stop_writer(self, timeout: float = 5.0) -> bool:
        """Write what waits and end the thread, in at most ``timeout`` seconds.

        Saves after this are written by whoever makes them. False when the disk did
        not answer in time: those saves then give up at once, so a stuck disk costs
        the shutdown this one wait.
        """
        atexit.unregister(self.stop_writer)
        with self._queue:
            thread, self._thread = self._thread, None
            self._queue.notify_all()
        if thread is None:
            return True
        thread.join(timeout)
        if thread.is_alive():
            self._stuck = True
            log.error("The last save of the state was not on disk after %.0fs", timeout)
            return False
        return True

    def _write_waiting(self) -> None:
        me = threading.current_thread()
        while True:
            with self._queue:
                while self._waiting is None:
                    if self._thread is not me:
                        return
                    self._queue.wait()
                snapshot, self._waiting = self._waiting, None
            try:
                self._write(snapshot)
            except Exception:
                log.exception("Failed to save state")
                self._dirty = True

    # --- Instance Management ---

    def create_instance(
        self,
        instance_type: InstanceType,
        prompt: str,
        name: str | None = None,
        mode: str | None = None,
        schedule_id: str | None = None,
    ) -> Instance:
        if instance_type == InstanceType.TASK:
            self._task_counter += 1
            iid = f"t-{self._task_counter:03d}"
        elif instance_type == InstanceType.SCHEDULED:
            self._task_counter += 1
            iid = f"s-{self._task_counter:03d}"
        else:
            self._query_counter += 1
            iid = f"q-{self._query_counter:03d}"

        repo_name = self._active_repo or ""
        repo_path = self._repos.get(repo_name, "") if repo_name else ""

        inst = Instance(
            id=iid,
            name=name,
            instance_type=instance_type,
            prompt=prompt,
            repo_name=repo_name,
            repo_path=repo_path,
            status=InstanceStatus.QUEUED,
            mode=mode or self._mode,
            created_at=datetime.now(timezone.utc).isoformat(),
            schedule_id=schedule_id,
        )
        self._instances[iid] = inst
        self.save()
        return inst

    def clone_instance_for_rerun(
        self,
        inst: Instance,
        *,
        name_suffix: str | None = None,
        origin_platform: str,
        effort: str,
        model: str | None,
    ) -> Instance:
        """Clone *inst* into a fresh QUEUED instance for a re-run.

        Shared by /retry and the Retry button, the cooldown auto-retry, and
        continue-on-pay-per-use. Each caller still sets what it alone owns
        (``api_fallback``, ``cooldown_retries``, a prompt suffix), still calls
        ``update_instance``, and still backfills the thread's session itself:
        see "A thread must always know its session".

        ``model`` is a parameter, not a copy. Both retry paths pass
        ``inst.model`` for faithful replay, so a re-run build stays on
        BUILD_MODEL. Pay-per-use passes None deliberately: the provider
        ignores it under ``api_fallback``, and a later plain retry must not
        inherit a model the pay-per-use turn never ran on.
        """
        new_inst = self.create_instance(
            instance_type=inst.instance_type,
            prompt=inst.prompt,
            name=f"{inst.name}-{name_suffix}" if inst.name and name_suffix else None,
            mode=inst.mode,
        )
        new_inst.origin = inst.origin
        new_inst.model = model
        new_inst.origin_platform = origin_platform
        new_inst.effort = effort
        new_inst.parent_id = inst.id
        new_inst.repo_name = inst.repo_name
        new_inst.repo_path = inst.repo_path
        # A re-run is the same person's turn. Without these, retrying a guest's
        # failed run started it as the owner (the field defaults say so).
        new_inst.is_owner_session = inst.is_owner_session
        new_inst.vault_eligible = inst.vault_eligible
        new_inst.guest_confined = sandbox.is_guest_confined(inst)
        # A retry says nothing about who was waiting, the run it repeats does.
        # A tapped retry clears it (instance_cmds._start_retry).
        new_inst.unattended = inst.unattended
        new_inst.woken = inst.woken
        new_inst.user_id = inst.user_id
        new_inst.user_name = inst.user_name
        new_inst.bash_policy = inst.bash_policy
        new_inst.bash_policy_baseline = inst.bash_policy_baseline
        new_inst.channel_id = inst.channel_id
        # Still the same piece of work. A tapped retry starts it anew.
        new_inst.continues = inst.continues
        new_inst.crash_cut = inst.crash_cut
        if inst.session_id:
            new_inst.session_id = inst.session_id
        else:
            # It never got into the new session it was to start, so this one does.
            new_inst.fresh_from = inst.fresh_from
        if inst.branch:
            new_inst.branch = inst.branch
            new_inst.original_branch = inst.original_branch
            new_inst.worktree_path = inst.worktree_path
        return new_inst

    def get_instance(self, id_or_name: str) -> Instance | None:
        # Try by ID first
        inst = self._instances.get(id_or_name)
        if inst:
            return inst
        # Try by name
        return self.find_by_name(id_or_name)

    def update_instance(self, inst: Instance, *, critical: bool = False, wait: bool = False) -> None:
        """``critical`` saves now and not at the next tick, ``wait`` returns after the disk part."""
        self._instances[inst.id] = inst
        if critical or wait:
            self.save(wait=wait)
        else:
            self.mark_dirty()

    def drop_planned_retry(self, inst: Instance) -> None:
        """The retry a usage limit planned for this run goes: it runs now, or never."""
        inst.cooldown_retry_at = None
        inst.cooldown_channel_id = None
        self.update_instance(inst)

    def find_by_name(self, name: str) -> Instance | None:
        name_lower = name.lower()
        for inst in self._instances.values():
            if inst.name and inst.name.lower() == name_lower:
                return inst
        return None

    def list_instances(self, all_: bool = False) -> list[Instance]:
        """Return instances, most recent first. Default: last 24h only."""
        now = datetime.now(timezone.utc)
        cutoff = now - timedelta(hours=24)
        result = []
        for inst in self._instances.values():
            if all_:
                result.append(inst)
            else:
                created = parse_iso_utc(inst.created_at)
                if created is None or created > cutoff:
                    result.append(inst)
        result.sort(key=lambda i: i.created_at, reverse=True)
        return result

    def latest_instance_for_session(self, session_id: str | None) -> Instance | None:
        """Newest turn belonging to a session, or None.

        Scanning by session_id is how the codebase resolves thread -> instance
        (tags.py, forums.py, eval.py, the spawn-wave join): there is no index,
        and this is the one implementation of that scan so a caller cannot
        drift onto "first match" and pick a stale turn. A helper run in the same
        session (``NOT_A_TURN``: an end card's words, a TL;DR) is never the
        answer: it says nothing about how the work ended. Nor is a check that found
        nothing new, as long as there is a turn that did have news.
        """
        if not session_id:
            return None
        return max(
            (i for i in self._instances.values()
             if i.session_id == session_id and i.origin not in NOT_A_TURN),
            key=lambda i: (not i.nothing_new, i.created_at or ""), default=None)

    def work_runs(self, thread_id: str, session_id: str | None) -> WorkRuns:
        """The runs of one thread, and those that tell how its work ended.

        By thread as well as by session: the reviewer in a chain has a session of
        its own, and a run from before runs carried their thread has only the session.
        """
        runs = sorted(
            (i for i in self._instances.values()
             if i.channel_id == thread_id or (session_id and i.session_id == session_id)),
            key=lambda i: i.created_at or "")
        turns = [i for i in runs if i.origin not in NOT_A_TURN]

        def newest(origin: InstanceOrigin, among: list[Instance]) -> Instance | None:
            return next((i for i in reversed(among) if i.origin == origin), None)

        build = newest(InstanceOrigin.BUILD, turns)
        after_build = [i for i in turns
                       if build is None or (i.created_at or "") >= (build.created_at or "")]
        return WorkRuns(
            turns=tuple(turns),
            first=turns[0] if turns else None,
            build=build,
            check=newest(InstanceOrigin.VERIFY, after_build),
            # A check that found nothing new is not how the work ended.
            newest=next((i for i in reversed(turns) if not i.nothing_new), turns[-1] if turns else None),
            card=newest(InstanceOrigin.RECAP, runs),
        )

    def instance_count(self) -> int:
        """Total number of instances (all time)."""
        return len(self._instances)

    def mark_orphans(self) -> list["Instance"]:
        """Mark running/queued instances as failed (for startup recovery).

        Returns the list of orphaned instances so callers can update their
        thinking messages after platform connections are established.
        """
        orphans: list["Instance"] = []
        for inst in self._instances.values():
            if inst.status in (InstanceStatus.RUNNING, InstanceStatus.QUEUED):
                inst.status = InstanceStatus.FAILED
                inst.error = ORPHANED_MESSAGE
                inst.finished_at = datetime.now(timezone.utc).isoformat()
                # No result came, so the session the CLI named is all there is.
                inst.session_id = inst.live_session_id or inst.session_id
                inst.mark_cut_off()
                orphans.append(inst)
        if orphans:
            self.save()
        return orphans

    def _needed_by_open_work(self) -> set[str]:
        """Instances that work still waiting reads, however old they are.

        The weekly brake can hold a start for days. A chain it holds needs its
        source. An open spawn wave needs its parent, which lists the children,
        and the runs of each child that its message will name. So does a released
        one, for the children it still owes a late report.
        A run that goes on after a restart is read when its turn comes. A planned
        retry lives only on its run, and after a weekly limit it can be days away.
        A stored chain names the runs its steps go on from.
        """
        keep = replay_queue.held_chain_sources() | self.runs_chains_go_on_from()
        children: set[str] = set()
        for inst in self._instances.values():
            if inst.cut_off == "waiting" or inst.cooldown_retry_at:
                keep.add(inst.id)
            awaited = (inst.late_reports_owed() if inst.spawn_wave_released
                       else inst.spawn_dispatched_thread_ids)
            if awaited:
                keep.add(inst.id)
                children.update(awaited)
        if children:
            projects = self.get_platform_state("discord").get("forum_projects") or {}
            for proj in projects.values():
                for tid in children & set(proj.get("threads") or {}):
                    runs = self.work_runs(tid, proj["threads"][tid].get("session_id"))
                    keep.update(run.id for run in runs.named)
        return keep

    def archive_old(self) -> int:
        """Prune terminal instances: first by age (older than retention), then
        enforce a hard cap so only the most-recent N survive. The cap bounds
        state.json size regardless of churn — without it, a busy week leaves
        hundreds of instances and every save stalls the event loop."""
        now = datetime.now(timezone.utc)
        cutoff = now - timedelta(days=self._retention_days)
        keep = self._needed_by_open_work()
        terminal = (InstanceStatus.COMPLETED, InstanceStatus.FAILED,
                    InstanceStatus.KILLED)
        to_remove = []
        for inst in self._instances.values():
            if inst.status in terminal and inst.id not in keep:
                created = parse_iso_utc(inst.created_at)
                if created is not None and created < cutoff:
                    to_remove.append(inst)
        # Hard cap: of the terminal instances that survived the age pass, keep
        # only the most-recent _max_retained (by created_at); drop the oldest.
        removing = {i.id for i in to_remove}
        survivors = [i for i in self._instances.values()
                     if i.status in terminal and i.id not in removing
                     and i.id not in keep]
        if len(survivors) > self._max_retained:
            # Oldest first, and before those the checks of days past that found
            # nothing new: a watch that looks every few minutes would push out the
            # runs that still have something to say.
            day_ago = (now - timedelta(days=1)).isoformat()
            survivors.sort(key=lambda i: (
                not (i.nothing_new and (i.created_at or "") < day_ago), i.created_at or ""))
            to_remove.extend(survivors[: len(survivors) - self._max_retained])
        for inst in to_remove:
            # Clean up result files
            for fpath in (inst.result_file, inst.diff_file):
                if fpath:
                    Path(fpath).unlink(missing_ok=True)
            del self._instances[inst.id]
        if to_remove:
            self.save()
        return len(to_remove)

    # --- Cost Tracking ---

    def add_cost(self, amount: float) -> None:
        today = datetime.now(timezone.utc).strftime("%Y-%m-%d")
        if self._cost_date != today:
            self._daily_cost = 0.0
            self._cost_date = today
        self._daily_cost += amount
        self._total_cost += amount
        # Deferred, not saved through: this runs after every finished run,
        # straight after the critical update_instance that already persisted
        # the run's own cost, and state.json is megabytes.
        self.mark_dirty()

    def get_daily_cost(self) -> float:
        today = datetime.now(timezone.utc).strftime("%Y-%m-%d")
        if self._cost_date != today:
            return 0.0
        return self._daily_cost

    def get_repo_daily_cost(self, repo_name: str) -> float:
        """Sum today's costs for instances of a specific repo.

        Uses instance-level cost fields filtered to today, not the global
        accumulator (which can't be split by repo).
        """
        today = datetime.now(timezone.utc).strftime("%Y-%m-%d")
        total = 0.0
        for inst in self.list_by_repo(repo_name):
            if inst.cost_usd and inst.created_at:
                try:
                    if inst.created_at[:10] == today:
                        total += inst.cost_usd
                except (ValueError, TypeError):
                    pass
        return total

    def reset_daily_budget(self) -> None:
        self._daily_cost = 0.0
        self._cost_date = datetime.now(timezone.utc).strftime("%Y-%m-%d")
        self.save()

    def add_fallback_cost(self, amount: float) -> None:
        """Track API fallback (pay-per-use) spending separately."""
        today = datetime.now(timezone.utc).strftime("%Y-%m-%d")
        if self._fallback_cost_date != today:
            self._fallback_cost = 0.0
            self._fallback_cost_date = today
        self._fallback_cost += amount
        self.save()

    def get_fallback_spend_today(self) -> float:
        """Return total API fallback spend in the last 24h."""
        today = datetime.now(timezone.utc).strftime("%Y-%m-%d")
        if self._fallback_cost_date != today:
            return 0.0
        return self._fallback_cost

    # --- Mode ---

    @property
    def mode(self) -> str:
        return self._mode

    @mode.setter
    def mode(self, value: str) -> None:
        self._mode = value
        self.save()

    # --- Context ---

    @property
    def context(self) -> str | None:
        return self._context

    @context.setter
    def context(self, value: str | None) -> None:
        self._context = value
        self.save()

    # --- Active Session ---

    @property
    def active_session_id(self) -> str | None:
        return self._active_session_id

    @active_session_id.setter
    def active_session_id(self, value: str | None) -> None:
        self._active_session_id = value
        self.save()

    # --- Verbose Level ---

    @property
    def verbose_level(self) -> int:
        return self._verbose_level

    @verbose_level.setter
    def verbose_level(self, value: int) -> None:
        self._verbose_level = max(0, min(2, value))
        self.save()

    # --- Effort ---

    @property
    def effort(self) -> str:
        return self._effort

    @effort.setter
    def effort(self, value: str) -> None:
        self._effort = value
        self.save()

    # --- Active Provider ---

    @property
    def active_provider(self) -> str | None:
        return self._active_provider

    @active_provider.setter
    def active_provider(self, value: str | None) -> None:
        self._active_provider = value
        self.mark_dirty()

    # --- Platform State ---

    def get_platform_state(self, platform: str) -> dict:
        return self._platform_state.get(platform, {})

    def set_platform_state(self, platform: str, data: dict, *, persist: bool = True) -> None:
        self._platform_state[platform] = data
        if persist:
            self.save()

    # --- Deploy State ---

    def get_deploy_state(self, repo_name: str) -> DeployState | None:
        return self._deploy_state.get(repo_name)

    def set_deploy_state(self, repo_name: str, state: DeployState) -> None:
        self._deploy_state[repo_name] = state
        self.mark_dirty()

    # --- Deploy Config ---

    def get_deploy_config(self, repo_name: str) -> dict | None:
        return self._deploy_configs.get(repo_name)

    def set_deploy_config(self, repo_name: str, config: dict) -> None:
        self._deploy_configs[repo_name] = config
        self.mark_dirty()

    def remove_deploy_config(self, repo_name: str) -> None:
        self._deploy_configs.pop(repo_name, None)
        self.mark_dirty()

    # --- Auto-Fix State ---

    def get_auto_fix_state(self, repo_name: str, trigger: str) -> AutoFixState:
        key = f"{repo_name}:{trigger}"
        return self._auto_fix_state.get(key, AutoFixState())

    def set_auto_fix_state(self, repo_name: str, trigger: str, state: AutoFixState) -> None:
        key = f"{repo_name}:{trigger}"
        self._auto_fix_state[key] = state
        self.mark_dirty()

    # --- Aliases ---

    def set_alias(self, name: str, prompt: str) -> None:
        self._aliases[name] = prompt
        self.save()

    def get_alias(self, name: str) -> str | None:
        return self._aliases.get(name)

    def delete_alias(self, name: str) -> bool:
        if name in self._aliases:
            del self._aliases[name]
            self.save()
            return True
        return False

    def list_aliases(self) -> dict[str, str]:
        return dict(self._aliases)

    # --- Stats ---

    def instance_count_today(self) -> int:
        today = datetime.now(timezone.utc).strftime("%Y-%m-%d")
        return sum(1 for i in self._instances.values()
                   if i.created_at.startswith(today))

    def failure_count_today(self) -> int:
        today = datetime.now(timezone.utc).strftime("%Y-%m-%d")
        return sum(1 for i in self._instances.values()
                   if i.status == InstanceStatus.FAILED and not i.goes_on_by_itself
                   and i.created_at.startswith(today))

    def running_count(self) -> int:
        return sum(1 for i in self._instances.values()
                   if i.status == InstanceStatus.RUNNING)

    # --- Query Helpers ---

    def list_by_repo(self, repo_name: str) -> list[Instance]:
        """Return recent instances for a specific repo, newest first."""
        return [i for i in self.list_instances() if i.repo_name == repo_name]

    def list_by_status(self, *statuses: InstanceStatus) -> list[Instance]:
        """Return recent instances matching any of the given statuses."""
        status_set = set(statuses)
        return [i for i in self.list_instances() if i.status in status_set]

