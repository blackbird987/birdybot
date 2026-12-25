"""Plain copies of what the bot knows right now, for a worker to read.

``take`` runs on the event loop in one step, without an await. The live runs,
the thread map and the queue file all change on the loop, and reading them has
side effects (``live_state.snapshot`` sweeps, ``read_queue`` can move a broken
file aside), so a worker never does it. What comes out of here is a copy that
nothing changes any more.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from typing import Any

from bot import replay_queue
from bot.claude.types import InstanceOrigin, InstanceStatus
from bot.engine import live_state
from bot.engine.branch_actions import branches_in_flight
from bot.engine.waiting import ThreadIndex, _epoch, thread_index
from bot.platform.base import HUMAN_SOURCES
from bot.platform.modes import model_suggestions
from bot.store import event_log

log = logging.getLogger(__name__)


@dataclass(frozen=True, slots=True)
class Run:
    """What the app needs of one instance. The names are the instance's own, so
    ``chain_git.branch_offer`` can read either."""
    id: str
    session_id: str | None
    status: InstanceStatus
    origin: InstanceOrigin
    repo_name: str | None
    repo_path: str
    branch: str | None
    original_branch: str | None   # the one it was split off from
    worktree_path: str | None
    created_at: float | None
    finished_at: float | None
    summary: str
    children: tuple[str, ...]     # the threads this turn started


@dataclass(frozen=True, slots=True)
class Held:
    """A start that waits: in the queue file, or a run parked until a limit resets."""
    id: str
    thread_id: str
    lane: str                     # drain, brake, or empty for the usage limit
    prompt: str                   # empty when they are not a person's own words
    asked_at: float


@dataclass
class Capture:
    now: float
    threads: ThreadIndex = field(default_factory=ThreadIndex)
    live: list[live_state.LiveEntry] = field(default_factory=list)
    tracked: frozenset[str] = frozenset()
    held: list[Held] = field(default_factory=list)
    runs: list[Run] = field(default_factory=list)     # newest first
    recaps: dict[str, dict] = field(default_factory=dict)
    chained: frozenset[str] = frozenset()         # sessions with a stored chain
    pending_merges: frozenset[str] = frozenset()  # runs whose merge failed
    in_flight: frozenset[tuple[str, str]] = frozenset()  # (repo, branch) being merged or discarded
    repos: dict[str, str] = field(default_factory=dict)
    descriptions: dict[str, str] = field(default_factory=dict)
    hidden: frozenset[str] = frozenset()
    guild_id: str = ""
    lobby_id: str | None = None   # The Ark
    log_on: bool = False
    mode: str = ""                # what a thread without its own follows
    effort: str = ""
    models: tuple[str, ...] = ()  # those the bot can name, not a closed list


def _run(inst: Any) -> Run:
    return Run(
        id=inst.id, session_id=inst.session_id, status=inst.status,
        origin=inst.origin or InstanceOrigin.DIRECT, repo_name=inst.repo_name or None,
        repo_path=inst.repo_path or "", branch=inst.branch,
        original_branch=inst.original_branch, worktree_path=inst.worktree_path,
        created_at=_epoch(inst.created_at), finished_at=_epoch(inst.finished_at),
        summary=inst.summary or "", children=tuple(map(str, inst.spawn_dispatched_thread_ids or ())),
    )


def _held(now: float) -> list[Held]:
    try:
        entries = replay_queue.read_queue()
    except OSError as exc:
        log.warning("App: the queue could not be read (%s)", type(exc).__name__)
        return []
    # An entry that waits for a pick on its card is not going to start by itself.
    return [
        Held(id=str(e.get("qid") or ""), thread_id=str(e.get("channel_id") or ""),
             lane=str(e.get("lane") or ""),
             prompt=str(e.get("prompt") or "") if e.get("source") in HUMAN_SOURCES else "",
             asked_at=_epoch(e.get("created_at")) or now)
        for e in entries if e.get("status", "queued") == "queued"
    ]


def _parked(instances: list[Any], now: float) -> list[Held]:
    """Runs that hit the usage limit and start again by themselves later."""
    return [
        Held(id=i.id, thread_id=str(i.cooldown_channel_id), lane="", prompt="",
             asked_at=_epoch(i.finished_at) or _epoch(i.created_at) or now)
        for i in instances if i.cooldown_retry_at and i.cooldown_channel_id
    ]


def take(*, store: Any, runner: Any, forum_projects: Any, now: float,
         guild_id: Any = "", lobby_id: Any = None) -> Capture:
    """Call it on the event loop."""
    repos = dict(store.list_repos())
    instances = store.list_instances(all_=True)
    return Capture(
        now=now,
        threads=thread_index(forum_projects),
        live=live_state.snapshot(runner),
        tracked=frozenset(runner.tracked_ids),
        held=_held(now) + _parked(instances, now),
        runs=[_run(i) for i in instances],
        recaps={str(k): dict(v) for k, v in store.list_recaps().items() if isinstance(v, dict)},
        chained=frozenset(store.get_all_autopilot_chains()),
        pending_merges=frozenset(store.list_pending_merges()),
        in_flight=branches_in_flight(),
        repos=repos,
        descriptions={name: str((store.get_repo_description_entry(name) or {}).get("text") or "")
                      for name in repos},
        hidden=frozenset(name for name in repos if store.is_repo_dormant(name)),
        guild_id=str(guild_id or ""), lobby_id=str(lobby_id) if lobby_id else None,
        log_on=event_log.active(),
        mode=store.mode, effort=store.effort, models=tuple(model_suggestions(store)),
    )
