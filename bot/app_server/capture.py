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
from typing import Any, Literal

from bot import replay_queue
from bot.claude.types import InstanceOrigin, InstanceStatus
from bot.engine import live_state, usage_brake
from bot.engine.branch_actions import branches_in_flight
from bot.engine.waiting import ThreadIndex, _epoch, thread_index
from bot.engine.watches import label_of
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
    why: Literal["usage", "brake", "restart"]
    prompt: str                   # empty when they are not a person's own words
    asked_at: float
    until: float | None = None    # when it goes, where that is known
    asks: bool = False            # not before the owner said when, on its card


@dataclass(frozen=True, slots=True)
class Wait:
    """A session that goes on by itself: its one wake, or the job it watches."""
    thread_id: str
    why: Literal["wake", "watch"]
    what: str                     # in the session's own words
    since: float | None           # None for a wake: since its last answer
    until: float | None           # a wake's time, or when a watch gives up
    asks_owner: bool = False      # only the owner can end it, says the session
    owner_started: bool = False   # they did, so it is on its way


@dataclass(frozen=True, slots=True)
class Brake:
    """The weekly brake as it was read last. No answer means it holds nothing."""
    holding: bool = False
    lifts_at: float | None = None


@dataclass
class Capture:
    now: float
    threads: ThreadIndex = field(default_factory=ThreadIndex)
    live: list[live_state.LiveEntry] = field(default_factory=list)
    tracked: frozenset[str] = frozenset()
    held: list[Held] = field(default_factory=list)
    waits: list[Wait] = field(default_factory=list)
    brake: Brake = Brake()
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


def _brake(store: Any) -> Brake:
    said = usage_brake.holding_now(store)   # never fetches and never waits
    return Brake(said.holding, said.lifts_at.timestamp() if said.lifts_at else None)


def _held(now: float, brake: Brake) -> list[Held]:
    try:
        entries = replay_queue.read_queue()
    except OSError as exc:
        log.warning("App: the queue could not be read (%s)", type(exc).__name__)
        return []

    def held(e: dict) -> Held:
        why, until = "usage", _epoch(e.get("run_at"))
        if replay_queue.is_brake(e) or (brake.holding and replay_queue.waits_for_brake(e)):
            why, until = "brake", brake.lifts_at
        elif replay_queue.is_drain(e):
            why, until = "restart", None
        return Held(
            id=str(e.get("qid") or ""), thread_id=str(e.get("channel_id") or ""), why=why,
            prompt=str(e.get("prompt") or "") if e.get("source") in HUMAN_SOURCES else "",
            asked_at=_epoch(e.get("created_at")) or now, until=until,
            asks=e.get("status") == "awaiting_choice")

    return [held(e) for e in entries]


def _parked(store: Any, instances: list[Any], now: float, brake: Brake) -> list[Held]:
    """Runs that hit the usage limit and start again by themselves later."""
    def held(i: Any) -> Held:
        why, until = "usage", _epoch(i.cooldown_retry_at)
        # As the retry loop decides it: only a turn nobody waited for, and never
        # one in the middle of a chain.
        if brake.holding and (until or 0) <= now and i.unattended and not store.get_autopilot_chain(i.session_id):
            why, until = "brake", brake.lifts_at
        return Held(id=i.id, thread_id=str(i.cooldown_channel_id), why=why, prompt="",
                    asked_at=_epoch(i.finished_at) or _epoch(i.created_at) or now, until=until)

    return [held(i) for i in instances if i.cooldown_retry_at and i.cooldown_channel_id]


def _waits(store: Any) -> list[Wait]:
    """The watch of a thread goes before its wake: when it fires, it is one."""
    def job(watch: Any) -> str:
        how_far = "already ended" if watch.pid_dead_at_arm else watch.progress
        return label_of(watch) + (f", {how_far}" if how_far else "")

    return [
        *(Wait(thread_id=w.channel_id, why="watch", what=job(w), since=_epoch(w.armed_at),
               until=_epoch(w.timeout_at), asks_owner=w.asks_owner) for w in store.list_watches()),
        *(Wait(thread_id=s.channel_id, why="wake", what=s.reason, since=None,
               until=_epoch(s.next_run_at), asks_owner=s.asks_owner, owner_started=s.owner_started)
          for s in store.one_shot_wakes()),
    ]


def take(*, store: Any, runner: Any, forum_projects: Any, now: float,
         guild_id: Any = "", lobby_id: Any = None) -> Capture:
    """Call it on the event loop."""
    repos = dict(store.list_repos())
    instances = store.list_instances(all_=True)
    brake = _brake(store)
    return Capture(
        now=now,
        threads=thread_index(forum_projects),
        live=live_state.snapshot(runner),
        tracked=frozenset(runner.tracked_ids),
        held=_held(now, brake) + _parked(store, instances, now, brake),
        waits=_waits(store),
        brake=brake,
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
