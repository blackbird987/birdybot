"""Plain copies of what the bot knows right now, for a worker to read.

``take`` runs on the event loop in one step, without an await. The live runs,
the thread map and the queue file all change on the loop, and reading them has
side effects (``live_state.snapshot`` sweeps, ``read_queue`` can move a broken
file aside), so a worker never does it. What comes out of here is a copy that
nothing changes any more.
"""

from __future__ import annotations

import logging
from collections.abc import Container, Mapping
from dataclasses import dataclass, field
from typing import Any, Literal

from bot import auto_update, replay_queue, vault
from bot.claude.types import InstanceOrigin, InstanceStatus
from bot.engine import (
    fresh_start,
    live_state,
    missed,
    notices,
    owner_marks,
    peer_questions,
    pending,
    projects,
    steering,
    still_to_come,
    usage_brake,
)
from bot.engine.branch_actions import branches_in_flight
from bot.engine.cmd_state import _channel_locks
from bot.engine.deploy import LastRun, what_runs
from bot.engine.directives import suggest
from bot.engine.owner_marks import Marks
from bot.engine.steering import Interrupt
from bot.engine.waiting import ThreadIndex, _epoch, thread_index
from bot.engine.watches import label_of
from bot.platform.base import HUMAN_SOURCES
from bot.platform.buttons import button_names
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
    answers: tuple[str, ...]      # its messages in Discord that a new session can start from
    nothing_new: bool = False     # a check that found nothing, which no list counts
    buttons: frozenset[str] = frozenset()   # what its card in Discord offers, by name
    long: bool = False            # only the start of its answer is on that card
    held: bool = False            # a check stopped its chain here, for the owner to decide


@dataclass(frozen=True, slots=True)
class Held:
    """A start that waits: in the queue file, a run parked until a limit resets,
    or one that a restart cut off."""
    id: str
    thread_id: str
    why: Literal["usage", "brake", "restart"]
    prompt: str                   # empty when they are not a person's own words
    asked_at: float
    until: float | None = None    # when it goes, where that is known
    asks: bool = False            # not before the owner said when, on its card


@dataclass(frozen=True, slots=True)
class Message:
    """One that waits until the thread is free: what a person said, a button they
    pressed, or something of the bot's own."""
    id: str
    thread_id: str
    since: float
    revision: int
    words: str                    # their own, never what the bot put around them
    button: str | None            # the action behind it
    attachments: tuple[dict, ...]  # name, size and kind
    client_id: str | None         # when it came from the app
    post_id: str | None           # its message in Discord, as the log names it
    by: str | None                # the name of somebody else than the owner
    changing: bool
    sent_now: bool                # it goes as soon as what runs has stopped
    can_change: bool              # its words can be taken out of the prompt


@dataclass(frozen=True, slots=True)
class Wait:
    """A session that goes on by itself: its one wake, or the job it watches."""
    id: str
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


# --- What waits for the owner next to the sessions. All of it is somebody's words,
# --- so whoever shows it redacts it first.

@dataclass(frozen=True, slots=True)
class KeyRequest:
    name: str
    repo: str
    reason: str


@dataclass(frozen=True, slots=True)
class Deploy:
    """How a project goes out. Every project with a command has one, also when
    nothing of it waits: the owner may deploy whenever they want."""
    waits: bool                   # merged work is not out yet
    ref: str                      # what waits, or empty
    command: str                  # exactly what runs, or "self" for a restart of the bot
    folder: str                   # where it runs
    elsewhere: bool               # which is not the project's own folder
    approved: bool
    changes: tuple[str, ...]
    error: str                    # of the last try
    own: bool                     # the bot itself
    label: str

    @property
    def shown(self) -> tuple[str, str]:
        """What somebody says yes to, as ``deploy.what_runs`` has it."""
        return self.command, self.folder


@dataclass(frozen=True, slots=True)
class Update:
    sha: str
    subjects: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class Question:
    """Another machine of the owner wants a session here to look something up."""
    repo: str
    text: str


@dataclass(frozen=True, slots=True)
class Outcome:
    """How something the owner started in the app ended, when nothing else shows it."""
    key: str                      # of the ``WaitingItem`` it was
    repo: str | None
    title: str
    text: str
    ok: bool
    at: float


@dataclass(frozen=True, slots=True)
class Desk:
    """What the Discord layer knows and nothing else does. It hands this in,
    because this package never imports it."""
    deploying: frozenset[str] = frozenset()   # repos
    busy: frozenset[str] = frozenset()        # keys of items that are being done
    outcomes: tuple[Outcome, ...] = ()
    deployed: Mapping[str, LastRun] = field(default_factory=dict)   # by repo
    # The owner's schedules that can be run now, and whether each does already.
    schedules: Mapping[str, bool] = field(default_factory=dict)
    discord_away_since: float | None = None   # once it takes a minute


@dataclass(frozen=True, slots=True)
class Full:
    """A conversation that is nearly full, or one with a summary to start fresh with."""
    ready: bool = False           # the next message starts a new one
    why_not: str | None = None    # why it can't be left behind now


@dataclass
class Capture:
    now: float
    threads: ThreadIndex = field(default_factory=ThreadIndex)
    live: list[live_state.LiveEntry] = field(default_factory=list)
    tracked: frozenset[str] = frozenset()
    held: list[Held] = field(default_factory=list)
    waits: list[Wait] = field(default_factory=list)
    messages: list[Message] = field(default_factory=list)    # as they go, the next one first
    # Threads that are taken by a turn, and whether that may be interrupted.
    interrupts: dict[str, Interrupt] = field(default_factory=dict)
    brake: Brake = Brake()
    runs: list[Run] = field(default_factory=list)     # newest first
    recaps: dict[str, dict] = field(default_factory=dict)
    suggested: dict[str, dict] = field(default_factory=dict)    # the reply an answer suggests, by thread
    full: dict[str, Full] = field(default_factory=dict)         # by thread
    marks: dict[str, Marks] = field(default_factory=dict)       # what the owner decided, by thread
    chained: frozenset[str] = frozenset()         # sessions with a stored chain
    pending_merges: frozenset[str] = frozenset()  # runs whose merge failed
    in_flight: frozenset[tuple[str, str]] = frozenset()  # (repo, branch) being merged or discarded
    # Sessions whose chain stopped and can go on. With the run it stands still at,
    # when that one hit a usage limit.
    paused: dict[str, str | None] = field(default_factory=dict)
    next_step: dict[str, str] = field(default_factory=dict)     # of those with a stored chain
    missed: dict[str, Miss] = field(default_factory=dict)       # by run
    key_requests: dict[str, KeyRequest] = field(default_factory=dict)   # by token
    deploys: dict[str, Deploy] = field(default_factory=dict)            # by repo
    update: Update | None = None
    questions: dict[str, Question] = field(default_factory=dict)        # by id
    desk: Desk = Desk()
    notices: dict[str, notices.Notice] = field(default_factory=dict)    # by the key of its item
    repos: dict[str, str] = field(default_factory=dict)
    descriptions: dict[str, str] = field(default_factory=dict)
    by_hand: frozenset[str] = frozenset()      # the owner wrote their description
    hidden: frozenset[str] = frozenset()
    own: frozenset[str] = frozenset()          # the project the bot runs from
    log_on: bool = False
    mode: str = ""                # what a thread without its own follows
    effort: str = ""
    models: tuple[str, ...] = ()  # those the bot can name, not a closed list


@dataclass(frozen=True, slots=True)
class Miss:
    """The owner's "this got past everything" on a run."""
    id: str
    kind: str | None              # None until they said what kind


def _run(inst: Any, paused: Container[str]) -> Run:
    return Run(
        id=inst.id, session_id=inst.session_id, status=inst.status,
        origin=inst.origin or InstanceOrigin.DIRECT, repo_name=inst.repo_name or None,
        repo_path=inst.repo_path or "", branch=inst.branch,
        original_branch=inst.original_branch, worktree_path=inst.worktree_path,
        created_at=_epoch(inst.created_at), finished_at=_epoch(inst.finished_at),
        summary=inst.summary or "", children=tuple(map(str, inst.spawn_dispatched_thread_ids or ())),
        answers=tuple(map(str, inst.jsonl_uuid_by_msg_id or ())),
        nothing_new=inst.nothing_new,
        buttons=button_names(inst, paused_chain=inst.session_id in paused),
        long=bool(inst.result_collapsed and inst.result_file),
        held=bool(inst.needs_input and (
            inst.origin == InstanceOrigin.VERIFY_RELEASE or inst.needs_manual_verification)),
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
            # "Carry on" is the bot's text, whoever sent what it carries on.
            prompt=str(e.get("prompt") or "")
            if e.get("source") in HUMAN_SOURCES and not e.get("continues") else "",
            asked_at=_epoch(e.get("created_at")) or now, until=until,
            asks=e.get("status") == "awaiting_choice")

    return [held(e) for e in entries]


def _parked(store: Any, instances: list[Any], now: float, brake: Brake) -> list[Held]:
    """Runs that hit the usage limit and start again by themselves later."""
    def held(i: Any) -> Held:
        why, until = "usage", _epoch(i.cooldown_retry_at)
        # As the retry loop decides it: only a turn nobody waited for, and never
        # one in the middle of a chain.
        if brake.holding and (until or 0) <= now and i.unattended and not store.chain_waiting_for(i.id):
            why, until = "brake", brake.lifts_at
        return Held(id=i.id, thread_id=str(i.cooldown_channel_id), why=why, prompt="",
                    asked_at=_epoch(i.finished_at) or _epoch(i.created_at) or now, until=until)

    return [held(i) for i in instances if i.cooldown_retry_at and i.cooldown_channel_id]


def _cut_off(instances: list[Any], now: float) -> list[Held]:
    """Runs a restart cut off that go on by themselves. A chain's step has no entry
    in the queue. The others do, and a thread shows one of the two: they say the same."""
    return [
        Held(id=i.id, thread_id=str(i.channel_id), why="restart", prompt="",
             asked_at=_epoch(i.created_at) or now)
        for i in instances if i.cut_off == "waiting" and i.channel_id]


def _chains_for_restart(store: Any, runner: Any, threads: ThreadIndex, now: float) -> list[Held]:
    """Chains between two steps that go on after the restart of the bot."""
    return [
        Held(id=f"chain:{sid}", thread_id=ref.thread_id, why="restart", prompt="",
             asked_at=ref.last_turn_at or now)
        for sid, meta in store.list_autopilot_chain_meta().items()
        if meta.get("status") == "running" and (ref := threads.by_session.get(sid))
        and store.get_autopilot_chain(sid) and still_to_come.waits_for_restart(runner, sid)]


def _messages() -> list[Message]:
    def message(e: pending.PendingPrompt) -> Message:
        own = e.own
        return Message(
            id=e.id, thread_id=e.channel_id, since=e.created_at, revision=e.revision,
            words=own.words if own else "", button=e.callback_action,
            attachments=tuple(map(dict, own.attachments)) if own else (),
            client_id=own.client_id if own else None,
            post_id=own.post_ids[0] if own and own.post_ids else None,
            by=None if e.is_owner else e.user_name or "Somebody else",
            changing=e.state == pending.HELD, sent_now=e.steered,
            can_change=steering.can_change(e))

    # As the lock has it (``TurnLock.poke``): sent now before the others.
    return [message(e) for e in sorted(pending.everything(), key=lambda e: (-e.first, e.created_at))
            if e.state in (pending.WAITING, pending.HELD)]


def _interrupts(store: Any, runner: Any, threads: ThreadIndex) -> dict[str, Interrupt]:
    bot = steering.Bot(store, runner, None)
    return {tid: steering.may_interrupt(bot, tid, threads.threads[tid].session_id)
            for tid, lock in list(_channel_locks.items()) if lock.locked() and tid in threads.threads}


def _full(store: Any, runner: Any, threads: ThreadIndex) -> dict[str, Full]:
    sessions, found = fresh_start.nearly_full(store), {}
    for tid, ref in threads.threads.items():
        if fresh_start.waiting(store, tid, ref.session_id):
            found[tid] = Full(ready=True)
        elif ref.session_id in sessions:
            found[tid] = Full(why_not=fresh_start.why_not_now(store, runner, tid, ref.session_id, threads))
    return found


def _waits(store: Any) -> list[Wait]:
    """The watch of a thread goes before its wake: when it fires, it is one."""
    def job(watch: Any) -> str:
        how_far = "already ended" if watch.pid_dead_at_arm else watch.progress
        return label_of(watch) + (f", {how_far}" if how_far else "")

    return [
        *(Wait(id=w.id, thread_id=w.channel_id, why="watch", what=job(w), since=_epoch(w.armed_at),
               until=_epoch(w.timeout_at), asks_owner=w.asks_owner) for w in store.list_watches()),
        *(Wait(id=s.id, thread_id=s.channel_id, why="wake", what=s.reason, since=None,
               until=_epoch(s.next_run_at), asks_owner=s.asks_owner, owner_started=s.owner_started)
          for s in store.one_shot_wakes()),
    ]


def _deploys(store: Any, repos: Mapping[str, str]) -> dict[str, Deploy]:
    found = {}
    for repo, path in repos.items():
        config, state = store.get_deploy_config(repo), store.get_deploy_state(repo)
        if not config:
            continue
        waits = state is not None and bool(state.needs_reboot and state.pending_changes)
        command, folder = what_runs(config, path)
        found[repo] = Deploy(
            waits=waits, ref=str(state.current_ref) if waits else "", command=command, folder=folder,
            elsewhere=bool(config.get("cwd")), approved=bool(config.get("approved")),
            changes=tuple(map(str, state.pending_changes)) if waits else (),
            error=str(state.last_deploy_error or "") if state is not None else "",
            own=config.get("method") == "self", label=str(config.get("label") or ""))
    return found


def _key_requests() -> dict[str, KeyRequest]:
    return {token: KeyRequest(*(str(r.get(k) or "") for k in ("name", "repo", "reason")))
            for token, r in vault.pending_requests().items()}


def _questions(store: Any) -> dict[str, Question]:
    return {str(r.get("id")): Question(str(r.get("repo") or ""), str(r.get("text") or ""))
            for r in store.peer_received_all() if r.get("status") == peer_questions.CARDED}


def take(*, store: Any, runner: Any, forum_projects: Any, now: float,
         desk: Desk = Desk()) -> Capture:
    """Call it on the event loop."""
    repos = dict(store.list_repos())
    instances = fresh_start.runs(store)
    brake = _brake(store)
    carded = auto_update.carded_sha(store)
    threads = thread_index(forum_projects)
    # One that waits for a usage limit goes on by itself: nothing to tap.
    paused = {sid: meta.get("stopped_run") for sid, meta in store.list_autopilot_chain_meta().items()
              if meta.get("status") == "paused" and not store.waits_for_limit(sid)}
    chains = store.get_all_autopilot_chains()
    return Capture(
        now=now,
        threads=threads,
        live=live_state.snapshot(runner),
        tracked=frozenset(runner.tracked_ids),
        held=[*_held(now, brake), *_parked(store, instances, now, brake), *_cut_off(instances, now),
              *_chains_for_restart(store, runner, threads, now)],
        waits=_waits(store),
        messages=_messages(),
        interrupts=_interrupts(store, runner, threads),
        brake=brake,
        runs=[_run(i, paused) for i in instances],
        recaps={str(k): dict(v) for k, v in store.list_recaps().items() if isinstance(v, dict)},
        suggested=suggest.offered(store, now=now),
        full=_full(store, runner, threads),
        marks=owner_marks.read(store),
        chained=frozenset(chains),
        next_step={sid: steps[0] for sid, steps in chains.items() if steps},
        missed={run: Miss(e.id, None if e.kind == missed.KIND_UNSPECIFIED else e.kind)
                for run, e in missed.noted().items()},
        pending_merges=frozenset(store.list_pending_merges()),
        in_flight=branches_in_flight(),
        paused=paused,
        key_requests=_key_requests(), deploys=_deploys(store, repos), questions=_questions(store),
        update=Update(carded, tuple(auto_update.carded_subjects(store))) if carded else None,
        desk=desk,
        notices=notices.read(store, now),
        repos=repos,
        descriptions={name: str((store.get_repo_description_entry(name) or {}).get("text") or "")
                      for name in repos},
        by_hand=frozenset(name for name in repos
                          if (store.get_repo_description_entry(name) or {}).get("source") == "repo.json"),
        hidden=frozenset(name for name in repos if store.is_repo_dormant(name)),
        own=frozenset(name for name in repos if projects.is_own(store, name)),
        log_on=event_log.active(),
        mode=store.mode, effort=store.effort, models=tuple(model_suggestions(store)),
    )
