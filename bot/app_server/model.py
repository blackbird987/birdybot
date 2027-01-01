"""What the app shows, worked out from copies of the bot's state.

A ``World`` is made in a worker, from one ``Capture`` and what the history file
and the event log said at that moment. It is shared by every request of the next
few seconds and never changes, apart from what it remembers of its own answers.

The shapes are those of app/contract/api.ts, and the app sorts sessions into
groups by itself (app/src/lib/sessions.ts). So the rules here have to agree with
the ones there, and ``scripts/test_app_server.py`` writes answers that the
tests of the app read. The rules, and why they are what they are:
``docs/design/app-server.md``.

Text goes out redacted first and cut after, always.
"""

from __future__ import annotations

import re
from collections import defaultdict
from collections.abc import Callable, Iterable, Iterator, Mapping
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from bot.app_server import offers
from bot.app_server.branches import Git
from bot.app_server.capture import Capture, Message, Outcome, Run
from bot.app_server.events import LogIndex, Page
from bot.app_server.history import History
from bot.app_server.resting import Rest, Rests
from bot.app_server.text import exact_lines, plain_line
from bot.claude.types import InstanceStatus
from bot.engine import fresh_start, notices, owner_marks, quiet, recap, waiting
from bot.engine.chain_git import BranchOffer, branch_offer
from bot.engine.snooze import SHORT_LIST
from bot.engine.usage_forecast import forecast
from bot.engine.waiting import ThreadRef, WaitingItem, one_line
from bot.platform.formatting import short_model_label
from bot.platform.modes import EFFORT_DISPLAY, MODE_DISPLAY
from bot.platform.redact import redact_secrets

TITLE_CHARS = 140
LINE_CHARS = 200
HEADLINE_CHARS = 100
LABEL_CHARS = 24
SHOWN_SECS = 24 * 3600   # how long a project's page says how its last deploy went
ABOUT_CHARS = 2000    # a line of what is shown before a tap, which is best not cut
ARCHIVE_PAGE = 20
FAMILY_PAGE = 30
LATEST = 5
# Helpers that were started within this time of each other are one round.
ROUND_GAP_SECS = 60.0
# A close is written just before or after the end of the turn that did it.
CLOSE_SLACK_SECS = 60.0
DISCORD_EPOCH_MS = 1_420_070_400_000

DONE = frozenset({"completed", "closed", "killed", "unknown"})
_BUSY = (InstanceStatus.RUNNING, InstanceStatus.QUEUED)

# How long something of a session stays in the inbox, from when it asked or
# answered. After that it is in the archive of its project, with its mark.
INBOX_FOR = 2 * waiting.DAY
# What waits for the owner without being a session. It never gets too old.
NOTICES = frozenset({"deploy", "update_ready", "account", "peer_run_once", *waiting.NOTICE_OF.values()})
# Those that ask nothing.
_ONLY_TELLS = frozenset({"notice_wrong", "notice_news"})
# A wait the owner has to look at. It goes before what rests for another reason.
_WAITS = frozenset({"late_wait", "owner_wait"})
# There is an answer, and nothing that needs one.
YOUR_TURN = _WAITS | {"open_items", "decided_away", "your_turn"}
# What the session said last says more than what the list has about it.
_SAID = frozenset({"your_turn", "question", "choice_pick", "decided_away"})


# As a number, in ``<#id>`` or in an address of Discord: the digits are the same.
_THREAD_ID = re.compile(r"(?<!\d)\d{17,20}(?!\d)")


class BadCursor(ValueError):
    """Not a cursor this server gave out."""


@dataclass(frozen=True, slots=True)
class _Record:
    """The last finished turn of a thread, from its instance or the history."""
    at: float
    status: str
    summary: str


@dataclass(frozen=True, slots=True)
class News:
    """The newest that a place has, and since when. No moment means that nobody
    knows, so it is new only when the place itself is."""
    item: WaitingItem
    at: float | None


@dataclass(frozen=True, slots=True)
class Place:
    """One session, or one notice, that stands in the inbox now. ``at`` in its news
    is what tells a new answer from the one before it: the key of an item does
    not, because every turn of a session has the same."""
    id: str                       # its thread, or the key of a notice
    root: str                     # its family. A notice is one by itself.
    thread_id: str | None
    group: str                    # needs_you, your_turn or notice
    newest: News
    asks: News | None             # the same without what only answers
    turn_at: float | None         # the last turn of the session
    # Back from Later by a tap or because the list was short: until here nothing
    # in it is news.
    dealt_until: float | None = None
    urgent: bool = False          # goes out during quiet hours as well


def created_at(thread_id: str) -> float:
    """Discord ids hold the moment they were made."""
    try:
        return ((int(thread_id) >> 22) + DISCORD_EPOCH_MS) / 1000
    except ValueError:
        return 0.0


def _number(thread_id: str) -> int:
    try:
        return int(thread_id)
    except ValueError:
        return 0


def asks_for_owner(item: WaitingItem, tid: str | None, now: float) -> str | None:
    """``waitingGroup`` in app/src/lib/sessions.ts, to the letter. ``tid`` is the
    thread as the app gets it: null for a notice, and for one the bot lost."""
    if tid is None or item.kind in NOTICES:
        return "notice"
    # What was put off starts its age again when it comes back.
    if item.since is not None and now - max(item.since, item.back_at or 0) > INBOX_FOR:
        return None
    return "your_turn" if item.kind in YOUR_TURN else "needs_you"


def public_usage(accounts: Iterable[Any], now: datetime) -> list[dict]:
    """``Usage[]``. Leaves out where an account lives and what went wrong."""
    tz = quiet.owner_tz()

    def at(moment: Any) -> float | None:
        return moment.timestamp() if moment is not None else None

    def one(a: Any) -> dict:
        ahead = forecast(a, now, tz)
        return {
            "label": one_line(a.label, 60), "state": a.state,
            "session_pct": a.session_pct, "session_resets_at": at(a.session_resets_at),
            "week_pct": a.week_pct, "week_resets_at": at(a.week_resets_at),
            "scoped": [{"name": name, "pct": pct, "resets_at": at(resets)} for name, pct, resets in a.scoped],
            "fetched_at": a.fetched_at or None, "stale": bool(a.stale),
            "week_gone": ahead.week_gone, "forecast": ahead.text,
        }

    return [one(a) for a in accounts]


class World:
    def __init__(
        self, cap: Capture, *, history: History, log: LogIndex, items: list[WaitingItem],
        git: Git, bodies: Callable[[list[int]], dict[int, str]], usage: list[dict] | None = None,
        snoozed: list[WaitingItem] | None = None, every: list[WaitingItem] | None = None,
        rests: Rests | None = None,
    ) -> None:
        self.now = cap.now
        self.log_on = cap.log_on
        self._cap = cap
        self._threads = cap.threads.threads
        self._history = history
        self._log = log
        self._git = git
        self._bodies = bodies
        self._usage = usage or []
        self._run_by_id = {r.id: r for r in cap.runs}
        self._runs_of: dict[str, list[Run]] = {}    # newest first, by session
        for run in cap.runs:
            if run.session_id:
                self._runs_of.setdefault(run.session_id, []).append(run)
        self._titles: dict[str, str] = {}
        self._lines: dict[str, str] = {}
        self._families: dict[str, dict] = {}
        self._archives: dict[str, list[str]] = {}
        self._places: list[Place] | None = None

        self._stoppable: dict[str, str] = {}   # thread -> the run in it that can be stopped
        self._records = self._find_records()
        self._live = self._find_live()
        self._items = [(i, None if i.kind in NOTICES else self._known(i.thread_id)) for i in items]
        self._item_of = {tid: item for item, tid in self._items if tid}
        self._every: dict[str, list[WaitingItem]] = defaultdict(list)   # by thread
        for i in every or ():
            if i.kind not in NOTICES and (tid := self._known(i.thread_id)):
                self._every[tid].append(i)
        # Put off by the owner. A thread is in one of the two lists, never in both.
        self._snoozed = {i.thread_id: i for i in snoozed or () if self._known(i.thread_id)}
        self._item_of.update(self._snoozed)
        self._activity = {tid: self._last_activity(ref) for tid, ref in self._threads.items()}
        self._rests = rests or Rests()
        self._others: dict[str, Rest] = {}     # it waits for helpers it started
        self._states: dict[str, str] = {}
        # A helper is always younger than what started it, so it comes first here.
        for tid in sorted(self._threads, key=_number, reverse=True):
            state = self._states[tid] = self._find_state(self._threads[tid])
            parent = self._threads[tid].parent_thread_id
            if state in ("running", "queued", "resting") and self._known(parent) and _number(parent) < _number(tid):
                self._count_helper(parent, tid)
        # A row and its thread must not say two things. The list looks at the
        # last instance alone, the state also at the history and at a close.
        self._items = [(i, tid) for i, tid in self._items
                       if (tid is None or self._fits(i, self._states[tid])) and asks_for_owner(i, tid, self.now)]
        self._snoozed = {tid: i for tid, i in self._snoozed.items() if self._states[tid] == "snoozed"}
        self._resting = {tid: rest for tid, state in self._states.items()
                         if state == "resting" and (rest := self._rest_of(tid))}

        # Kept at hand by the owner, those pinned first on top.
        self._pinned = {tid: marks.pinned_at for tid, marks in sorted(
            cap.marks.items(), key=lambda m: (m[1].pinned_at or 0, _number(m[0])))
            if marks.pinned_at is not None and self._known(tid)}

        self._up: dict[str, str] = {}          # thread -> where it came from
        self._round: dict[str, int] = {}
        self._root: dict[str, str] = {}
        self._members: dict[str, list[str]] = {}
        self._find_families()

        self._by_repo: dict[str, list[str]] = defaultdict(list)
        for tid in sorted(self._threads, key=self._order, reverse=True):
            self._by_repo[self._repo_of(tid)].append(tid)
        # Threads that keep themselves, or their family, out of the archive.
        self._asking = {tid for _, tid in self._items if tid} | {*self._live, *self._snoozed, *self._resting}

    # --- Facts about one thread ---

    def _known(self, thread_id: str | None) -> str | None:
        return thread_id if thread_id in self._threads else None

    def _repo_of(self, tid: str) -> str:
        return self._threads[tid].repo or ""

    def _order(self, tid: str) -> tuple[float, int]:
        return self._activity[tid], _number(tid)

    def _thread_of_run(self, run: Run) -> str | None:
        ref = self._cap.threads.by_session.get(run.session_id or "")
        return ref.thread_id if ref else None

    def _thread_of_id(self, instance_id: str) -> str | None:
        run = self._run_by_id.get(instance_id)
        return (self._thread_of_run(run) if run else None) or self._known(
            self._history.thread_of.get(instance_id))

    def _find_records(self) -> dict[str, _Record]:
        found: dict[str, _Record] = {}
        for run in self._cap.runs:
            tid, at = self._thread_of_run(run), run.finished_at or run.created_at
            if tid is None or at is None or run.status in _BUSY or run.origin in waiting._NOT_A_TURN:
                continue
            if run.nothing_new:
                continue
            if tid not in found or at > found[tid].at:
                found[tid] = _Record(at, run.status.value, run.summary)
        for tid, past in self._history.newest.items():
            if tid in self._threads and (tid not in found or past.finished_at > found[tid].at):
                found[tid] = _Record(past.finished_at, past.status, past.summary)
        return found

    def _find_live(self) -> dict[str, dict]:
        """Thread -> its ``LiveSession``. One for each. A start that is held is
        none: nothing works on it, and it is among what rests."""
        found: dict[str, dict] = {}

        def add(tid: str | None, id_: str, headline: str, activity: str, started: float,
                state: str, context: int | None = None, *, stop: bool = False) -> None:
            if tid is not None and tid not in found:
                if stop:
                    self._stoppable[tid] = id_
                found[tid] = {
                    "instance_id": id_, "thread_id": tid, "repo": self._repo_of(tid),
                    "title": self.title(tid), "headline": headline, "activity": activity,
                    "started_at": started, "context_pct": context, "state": state,
                }

        def rank(entry: Any) -> tuple[bool, float]:
            run = self._run_by_id.get(entry.instance_id)
            return run is not None and run.origin in waiting._NOT_A_TURN, -entry.started_at

        for e in sorted(self._cap.live, key=rank):
            run = self._run_by_id.get(e.instance_id)
            queued = run is not None and run.status == InstanceStatus.QUEUED
            state = "queued" if queued else "stalled" if e.stalled else "running"
            add(self._known(e.thread_id), e.instance_id, one_line(e.headline, HEADLINE_CHARS),
                plain_line(e.activity, HEADLINE_CHARS), e.started_at, state, e.context_pct,
                stop=e.instance_id in self._cap.tracked)

        # What the runner holds without an entry: a chain between two of its
        # steps, and a run that has no thread of its own.
        for tracked in sorted(self._cap.tracked - {e.instance_id for e in self._cap.live}):
            chain = tracked.startswith("chain:")
            id_ = tracked.removeprefix("chain:")
            run, tid = self._run_by_id.get(id_), self._thread_of_id(id_)
            if tid is None or not (chain or (run is not None and run.status in _BUSY)):
                continue
            last = self._records.get(tid)
            started = (last.at if last else None) or (run.created_at if run else None) or self.now
            headline = "Between two steps" if chain else "Working"
            # Between two steps there is no run, and Kill would say so.
            add(tid, id_, headline, "", started, "running", stop=not chain)
        return found

    def _last_activity(self, ref: ThreadRef) -> float:
        tid = ref.thread_id
        record = self._records.get(tid)
        return max(
            created_at(tid), ref.last_turn_at or 0, ref.last_human_at or 0, record.at if record else 0,
            self._history.last_at.get(tid, 0), self._log.last_at.get(tid, 0),
        )

    def _find_state(self, ref: ThreadRef) -> str:
        """``ThreadState``. The order is a decision: docs/design/app-server.md."""
        tid = ref.thread_id
        live, item = self._live.get(tid), self._item_of.get(tid)
        if live:
            return "queued" if live["state"] == "queued" else "running"
        if tid in self._rests.starts:
            return "resting"
        said = self._what_was_said(ref, item)
        if tid in self._snoozed and self._fits(self._snoozed[tid], said):
            return "snoozed"
        if said in ("waiting", "failed", "killed") or (item and item.kind in _WAITS):
            return said
        return "resting" if tid in self._rests.waits or tid in self._others else said

    def _what_was_said(self, ref: ThreadRef, item: WaitingItem | None) -> str:
        """The state by its last turn, without anything that is still to come."""
        record = self._records.get(ref.thread_id)
        if item and self._fits(item, "waiting"):
            return "waiting"
        if not item and self._is_closed(ref, record):
            return "closed"
        if (item and item.kind == "failed_run") or (record and record.status == "failed"):
            return "failed"
        if record and record.status == "killed":
            return "killed"
        if item:
            return "your_turn"
        return "completed" if record else "unknown"

    @staticmethod
    def _fits(item: WaitingItem, state: str) -> bool:
        kind = "your_turn" if item.kind in YOUR_TURN else "failed" if item.kind == "failed_run" else "waiting"
        return state == kind

    def _count_helper(self, parent: str, tid: str) -> None:
        known = self._others.get(parent)
        self._others[parent] = Rest(
            parent, parent, "others", min(created_at(tid), known.since if known else self.now),
            count=1 + (known.count if known else 0))

    def _rest_of(self, tid: str) -> Rest | None:
        """The wait of a thread. Not only of one that rests: the owner can end a
        wait that is late, or that is only there for them."""
        if tid in self._live:
            return None
        return self._rests.starts.get(tid) or self._rests.offers.get(tid) or self._others.get(tid)

    def _is_closed(self, ref: ThreadRef, record: _Record | None) -> bool:
        """By the owner, or by the bot, whose own close may be written a moment
        before the end of the turn that did it. Anything that still asks came
        after the owner's close, so with an item it is not asked at all."""
        news = (ref.last_human_at, ref.last_turn_at, record.at if record else None)
        if owner_marks.is_closed(self._cap.marks.get(ref.thread_id, owner_marks.NONE).closed_at, *news):
            return True
        recap = self._cap.recaps.get(ref.thread_id) or {}
        at = max(waiting._epoch(recap.get("closed_at")) or 0, self._log.closed_at.get(ref.thread_id, 0))
        if not at or (ref.last_human_at or 0) > at:
            return False
        return max(ref.last_turn_at or 0, record.at if record else 0) <= at + CLOSE_SLACK_SECS

    # --- Families ---

    def _find_families(self) -> None:
        spawned: dict[str, list[str]] = defaultdict(list)
        for tid in sorted(self._threads, key=_number):
            ref = self._threads[tid]
            parent = ref.parent_thread_id or ref.branched_from
            # A parent is always older. Anything else is a broken record, and
            # following it could go round in a circle.
            if self._known(parent) and _number(parent) < _number(tid):
                self._up[tid] = parent
                if ref.parent_thread_id:
                    spawned[parent].append(tid)
            root = self._root[tid] = self._root[self._up[tid]] if tid in self._up else tid
            self._members.setdefault(root, []).append(tid)
        self._members = {root: [t for t in all_ if t != root]
                         for root, all_ in self._members.items() if len(all_) > 1}

        turn_of = {child: run.id for run in self._cap.runs for child in run.children}
        for children in spawned.values():
            number, last = 0, None
            for tid in children:      # oldest first
                if last is None or not self._same_round(turn_of, last, tid):
                    number += 1
                self._round[tid], last = number, tid

    @staticmethod
    def _same_round(turn_of: dict[str, str], a: str, b: str) -> bool:
        """The turn that started them says it, for as long as it is on record.
        After that the time between them has to do."""
        if a in turn_of and b in turn_of:
            return turn_of[a] == turn_of[b]
        return created_at(b) - created_at(a) <= ROUND_GAP_SECS

    def _round_in(self, root: str, tid: str) -> int | None:
        """``roundIn`` in app/src/lib/sessions.ts."""
        return self._round.get(tid) if self._up.get(tid) == root else None

    def _family(self, tid: str) -> dict | None:
        """The ``FamilySummary`` a thread is in, as the parent or as a member."""
        root = self._root[tid]
        members = self._members.get(root)
        if not members:
            return None
        if root not in self._families:
            counts = dict.fromkeys(("running", "resting", "needs_you", "your_turn", "failed", "snoozed", "done"), 0)
            active: list[str] = []
            done: dict[tuple[int | None, str], int] = defaultdict(int)
            for member in sorted(members, key=self._order, reverse=True):
                state = self._states[member]
                if state in DONE:
                    counts["done"] += 1
                    done[self._round_in(root, member), self._repo_of(member)] += 1
                    continue
                active.append(member)
                counts[{"queued": "running", "waiting": "needs_you"}.get(state, state)] += 1
            self._families[root] = {
                "parent": self._summary(root), "counts": counts, "active": self._summaries(active),
                "done": [{"round": r, "repo": repo, "count": n} for (r, repo), n in done.items()],
            }
        return self._families[root]

    def _is_active(self, root: str) -> bool:
        """``isFamilyActive`` in app/src/lib/sessions.ts."""
        return root in self._pinned or any(t in self._asking for t in (root, *self._members[root]))

    # --- Text ---

    def title(self, tid: str) -> str:
        if tid not in self._titles:
            # The owner's own name over whatever a title made of it.
            name = self._cap.marks.get(tid, owner_marks.NONE).name
            self._titles[tid] = plain_line(name or self._threads[tid].topic, TITLE_CHARS) or "Untitled session"
        return self._titles[tid]

    def _load_lines(self, ids: Iterable[str]) -> None:
        """The last lines of these threads, in one read of the log."""
        missing = [t for t in ids if t not in self._lines]
        said = {t: self._log.last_said[t] for t in missing if t in self._log.last_said}
        bodies = self._bodies(list(said.values())) if said else {}
        for tid in missing:
            line = plain_line(bodies.get(said.get(tid, 0), ""), LINE_CHARS)
            record = self._records.get(tid)
            if not line and record and record.status == "completed":
                line = plain_line(record.summary, LINE_CHARS)
            self._lines[tid] = line

    def _target(self, tid: str) -> str:
        return offers.close_target(self._runs_of.get(self._threads[tid].session_id or "", ()), tid)

    def _summary(self, tid: str) -> dict:
        self._load_lines([tid])
        up = self._up.get(tid)
        return {
            "id": tid, "title": self.title(tid), "repo": self._repo_of(tid),
            "state": self._states[tid], "last_line": self._lines[tid],
            "last_activity_at": self._activity[tid],
            "pinned": tid in self._pinned, "pinned_at": self._pinned.get(tid), "target": self._target(tid),
            "parent": None if up is None else {
                "thread_id": up, "title": self.title(up), "repo": self._repo_of(up),
                "link": "spawn" if self._threads[tid].parent_thread_id else "branch",
                "round": self._round.get(tid),
            },
        }

    def _summaries(self, ids: list[str]) -> list[dict]:
        self._load_lines(ids)
        return [self._summary(t) for t in ids]

    # --- What is going on ---

    def _public_item(self, item: WaitingItem, tid: str | None) -> dict:
        ref = self._threads.get(tid or "")
        # The list cuts a title for Discord. There is more room here.
        full = ref is not None and item.title == waiting._title(ref)
        return {
            "kind": item.kind, "key": item.key, "repo": self._item_repo(item, tid), "thread_id": tid,
            "title": self.title(tid) if full and tid else plain_line(item.title, TITLE_CHARS),
            "detail": plain_line(item.detail, notices.TEXT_CHARS if item.key in self._cap.notices else LINE_CHARS),
            "since": item.since, "back_at": item.back_at, "hidden": item.hidden,
            "target": self._target(tid) if tid in self._threads else None,
        } | self._item_offer(item.key)

    def _item_offer(self, key: str) -> dict:
        """What can be done about it here, with what the owner has to see first."""
        offer = offers.for_item(self._cap, key) or offers.ItemOffer()
        about = [{"what": what, "lines": exact_lines("\n".join(lines), ABOUT_CHARS)} for what, lines in offer.about]
        if key.startswith("deploy:") and (working := self._working_in(key.split(":")[1])):
            about.append({"what": "working", "lines": working})
        return {
            "actions": list(offer.actions), "stamp": offer.stamp, "busy": offer.busy,
            "opens": {"to": offer.opens[0], "id": offer.opens[1]} if offer.opens else None, "count": offer.count,
            "about": about,
        }

    def _working_in(self, name: str) -> list[str]:
        """What a deploy of this project does not wait for."""
        return [self.title(tid) for tid, live in self._live.items() if live["repo"] == name]

    def _deploy(self, name: str) -> dict | None:
        """The project's own deploy, for whenever the owner wants it. What waits is
        offered by its ``WaitingItem`` and never a second time in here."""
        deploy = self._cap.deploys.get(name)
        if deploy is None:
            return None
        last = self._cap.desk.deployed.get(name)
        if last and self.now - last.at > SHOWN_SECS:
            last = None
        item = None
        if not deploy.waits and not deploy.own:
            item = self._public_item(WaitingItem("deploy", f"deploy:{name}:", name, title="Deploy"), None)
            if last:   # says the same, and more
                item["about"] = [fact for fact in item["about"] if fact["what"] != "last_try"]
        return {
            "item": item,
            "bot": deploy.own, "label": plain_line(deploy.label, LABEL_CHARS) or "Deploy",
            "last": None if last is None else {
                "ok": last.ok, "text": plain_line(last.error, LINE_CHARS),
                "output": exact_lines(last.output, LINE_CHARS), "at": last.at},
        }

    def _is_told(self, outcome: Outcome) -> bool:
        """A deploy that failed is also a notice, and that one stays."""
        return not outcome.ok and outcome.key.startswith("deploy:") and f"notice:deploy_failed:{outcome.repo}" in self._cap.notices

    def _public_rest(self, rest: Rest) -> dict:
        tid = rest.thread_id
        return {
            "id": rest.id, "thread_id": tid, "repo": self._repo_of(tid), "title": self.title(tid), "why": rest.why,
            "what": plain_line(rest.what, LINE_CHARS), "since": rest.since, "until": rest.until,
            "count": rest.count, "can": list(rest.can),
        }

    def _item_repo(self, item: WaitingItem, tid: str | None) -> str | None:
        return self._repo_of(tid) if tid else item.repo

    def _going_on(self, wanted: Callable[[str | None, str | None], bool]) -> dict:
        """``ActiveSessions`` without its families. ``wanted`` gets repo and thread."""
        return {
            "generated_at": self.now, "discord_away_since": self._cap.desk.discord_away_since,
            "waiting": [self._public_item(i, tid) for i, tid in self._items
                        if wanted(self._item_repo(i, tid), tid)],
            "running": [s for tid, s in self._live.items() if wanted(s["repo"], tid)],
            "resting": [self._public_rest(rest) for tid, rest in self._resting.items()
                        if wanted(self._repo_of(tid), tid)],
            "snoozed": [self._public_item(i, tid) | {"back_at": None, "until": i.back_at, "when_short": i.when_short}
                        for tid, i in sorted(self._snoozed.items(), key=lambda s: s[1].back_at)
                        if wanted(self._item_repo(i, tid), tid)],
            "outcomes": [{"key": o.key, "repo": o.repo, "title": plain_line(o.title, TITLE_CHARS),
                          "text": plain_line(o.text, LINE_CHARS), "ok": o.ok, "at": o.at}
                         for o in self._cap.desk.outcomes if wanted(o.repo, None) and not self._is_told(o)],
        }

    def _repo_summary(self, name: str) -> dict:
        own = self._by_repo.get(name, [])
        return {
            "name": name, "description": one_line(self._cap.descriptions.get(name, ""), LINE_CHARS),
            "hidden": name in self._cap.hidden,
            "running": sum(s["repo"] == name for s in self._live.values()),
            "waiting": sum(self._item_repo(i, tid) == name
                           and asks_for_owner(i, tid, self.now) in ("needs_you", "notice")
                           and i.kind not in _ONLY_TELLS
                           for i, tid in self._items),
            "last_activity_at": self._activity[own[0]] if own else None,
        }

    # --- The answers ---

    def home(self) -> dict:
        return {
            **self._going_on(lambda repo, tid: True),
            "families": [self._family(root) for root in self._members if self._is_active(root)],
            "inbox": len(self._inbox()),
            "inbox_places": [place.id for place in self.places()],
            "pinned": self._summaries(list(self._pinned)),
            "usage": self._usage,
            "repos": [self._repo_summary(name) for name in self._cap.repos],
            "settings": self._settings(),
        }

    def places(self) -> list[Place]:
        """Everything that stands in the owner's inbox, session by session, and the
        notices. The one rule for it: the count, the pings and what a page takes
        away come from here. ``inbox``, ``bot`` and ``notices`` out of ``groupSessions`` in
        app/src/lib/sessions.ts hold the same."""
        if self._places is None:
            self._places = self._find_places()
        return self._places

    def _find_places(self) -> list[Place]:
        waits_for_others = {self._up[tid] for tid, state in self._states.items()
                            if state in ("running", "queued", "resting") and self._threads[tid].parent_thread_id
                            and tid in self._up}
        found: dict[str, Place] = {}
        for item, tid in self._items:
            group = asks_for_owner(item, tid, self.now)
            if tid is None:
                # A project has one deploy that waits, whatever was merged since.
                id_ = f"deploy:{item.repo}" if item.kind == "deploy" else item.key
                news = News(item, max(item.since, item.back_at or 0) if item.since is not None else None)
                notice = self._cap.notices.get(item.key)
                # What went wrong is for everybody. What only changed is not for a
                # device that wants to hear of nothing but what asks.
                found.setdefault(id_, Place(
                    id_, id_, None, "notice", news, None if item.kind == "notice_news" else news, None,
                    urgent=notice is not None and notice.kind.urgent))
            elif group == "needs_you" or (
                    group == "your_turn" and tid not in self._live and tid not in waits_for_others):
                found.setdefault(tid, self._place(item, tid, group, tid in waits_for_others))
        return list(found.values())

    def _place(self, item: WaitingItem, tid: str, group: str, waits: bool) -> Place:
        """With what is newest in it. That can be behind ``item``, which is only the
        most urgent."""
        # Its answers are not the owner's yet while it goes on by itself.
        rests = group != "your_turn" and (waits or tid in self._rests.waits or tid in self._others)
        newest, asks = News(item, None), News(item, None) if group == "needs_you" else None
        dealt: float | None = None
        for one in (item, *self._every.get(tid, ())):
            kind = asks_for_owner(one, tid, self.now)
            if kind is None or one.since is None or (rests and kind == "your_turn"):
                continue
            if one.quiet_back:
                dealt = max(dealt or 0, one.back_at or 0)
            news = News(one, max(one.since, 0 if one.quiet_back else one.back_at or 0))
            if newest.at is None or news.at > newest.at:
                newest = news
            if kind == "needs_you" and (asks is None or asks.at is None or news.at > asks.at):
                asks = news
        return Place(tid, self._root[tid], tid, group, newest, asks, self._threads[tid].last_turn_at, dealt)

    def _inbox(self) -> set[str]:
        """What stands in the inbox as the owner counts it: a family once, and no
        notices."""
        return {place.root for place in self.places() if place.thread_id}

    def told(self, news: News) -> tuple[str, str]:
        """What a ping says about it: where it is, and the start of what it asks or
        said. Never the value of a key, because an item holds none."""
        tid = None if news.item.kind in NOTICES else self._known(news.item.thread_id)
        item = self._public_item(news.item, tid)
        title = " \u00b7 ".join(filter(None, (item["repo"], item["title"])))
        if notice := self._cap.notices.get(news.item.key):
            return title, notice.kind.ping      # what happened can hold anybody's words
        said = ""
        if tid and (news.item.kind in _SAID or not item["detail"]):
            self._load_lines([tid])
            said = self._lines[tid]
        header = waiting.KIND_BY_NAME.get(news.item.kind)
        return title, said or item["detail"] or (header.header if header else "It waits for you")

    def back_when_short(self) -> list[str]:
        """The sessions that were put off until the inbox is short, when it is.
        None while one that came back this way still stands in it: one at a time."""
        if len(self._inbox()) > SHORT_LIST or any(
                i.when_short and asks_for_owner(i, tid, self.now) in ("needs_you", "your_turn")
                for i, tid in self._items):
            return []
        return [tid for tid, i in self._snoozed.items() if i.when_short]

    def repo(self, name: str) -> dict | None:
        if not self._has_repo(name):
            return None
        roots = [r for r in self._members if self._repo_of(r) == name]
        in_family = {t for r in roots for t in self._members[r]}
        active = [r for r in roots if self._is_active(r)]
        in_active = {t for r in active for t in self._members[r]}
        archive = self._archive(name)
        return {
            **self._going_on(lambda repo, tid: repo == name or tid in in_family),
            "families": [self._family(r) for r in active],
            "repo": self._repo_summary(name),
            "threads": self._summaries([t for t in self._by_repo.get(name, ())
                                        if (t in self._asking or t in self._pinned) and t not in in_active]),
            "archive": {**self._archive_page(archive, None), "count": len(archive)},
            "branches": self._branches(name),
            "deploy": self._deploy(name),
            # A project the bot no longer has can still have sessions.
            "settings": self._settings() if name in self._cap.repos else None,
            "about": {"by_hand": name in self._cap.by_hand, "can_hide": name not in self._cap.own}
                     if name in self._cap.repos else None,
        }

    def latest(self, name: str) -> dict | None:
        """What an open project on Home shows: the newest ``LATEST`` in it, and
        everything else that is active. Light on purpose, without git and without
        the archive. The pinned ones stand above the projects there. What a session
        in here started is behind that one, until something is going on in it."""
        if not self._has_repo(name):
            return None

        def has_a_row(tid: str) -> bool:
            root = self._root[tid]
            return tid not in self._pinned and (
                tid in self._asking or root == tid or self._repo_of(root) != name)

        rows = [t for t in self._by_repo.get(name, ()) if has_a_row(t)]
        return {"threads": self._summaries(rows[:LATEST] + [t for t in rows[LATEST:] if t in self._asking])}

    def archive(self, name: str, cursor: str | None) -> dict | None:
        return self._archive_page(self._archive(name), cursor) if self._has_repo(name) else None

    def family(self, tid: str, *, any_round: bool, round_: int | None, cursor: str | None) -> dict | None:
        """Done members of the family this thread is the parent of."""
        if tid not in self._members:
            return None
        done = [t for t in self._members[tid] if self._states[t] in DONE
                and (any_round or self._round_in(tid, t) == round_)]
        some, cursor = self._page(sorted(done, key=self._order, reverse=True), cursor, FAMILY_PAGE)
        return {"members": self._summaries(some), "cursor": cursor}

    # --- For the search ---

    def newest(self, project: str | None) -> list[str]:
        """Every session, of one project or of all, hidden ones too. The last one first."""
        return sorted(self._threads if project is None else self._by_repo.get(project, ()), key=self._order, reverse=True)

    def projects(self) -> list[str]:
        return sorted({*self._cap.repos, *(name for name in self._by_repo if name)}, key=str.casefold)

    def state_of(self, tid: str) -> str:
        return self._states[tid]

    def summaries(self, ids: list[str]) -> list[dict]:
        return self._summaries(ids)

    def has_thread(self, tid: str) -> bool:
        return tid in self._threads

    def thread(self, tid: str, page: Page) -> dict:
        begun = self._log.started_at
        rest, item = self._rest_of(tid), self._item_of.get(tid)
        return {
            "thread": self._summary(tid), "events": page.events, "next_after": page.next_after,
            "has_more": page.has_more, "has_earlier": page.has_earlier, "latest_id": page.latest_id,
            "log_started_at": begun if begun is not None and created_at(tid) < begun else None,
            "discord_away_since": self._cap.desk.discord_away_since,
            "live": self._live.get(tid), "resting": self._public_rest(rest) if rest else None,
            "item": self._public_item(item, tid) if item and tid not in self._live else None,
            "family": self._family(tid), "actions": self._actions(tid),
            "settings": self._settings(self._threads[tid]),
            "waiting": [self._message(m) for m in self._cap.messages if m.thread_id == tid],
            "interrupt": self._interrupt(tid), "linked": self._linked(tid, page.events + page.later),
            "suggested": self._suggested(tid), "full": self._full(tid),
        }

    def _full(self, tid: str) -> dict | None:
        """The last lines of a conversation that is nearly full. Not while something
        runs or waits: what comes of that decides."""
        full = self._cap.full.get(tid)
        if (full is None or tid in self._live or offers.is_busy(self._cap, tid)
                or any(m.thread_id == tid for m in self._cap.messages)):
            return None
        why_not = full.why_not
        if not full.ready and not why_not and self._branch_of(tid):
            why_not = fresh_start.NOT_MERGED
        return {"next": "fresh" if full.ready else "old", "why_not": why_not}

    def _suggested(self, tid: str) -> dict | None:
        """Only while the session rests: once something runs or waits here, the reply
        would land after words it was not written for."""
        entry = self._cap.suggested.get(tid)
        if (entry is None or tid in self._live or tid in self._rests.starts or offers.is_busy(self._cap, tid)
                or any(m.thread_id == tid for m in self._cap.messages)):
            return None
        return {"id": entry["id"], "text": redact_secrets(entry["text"])}

    def _linked(self, tid: str, events: list[dict]) -> dict[str, str]:
        """What the other threads are called that these texts name. The app makes a
        link of those and of nothing else, so an id we do not know stays a number."""
        def texts(of: Any) -> Iterator[str]:
            if isinstance(of, str):
                yield of
            elif isinstance(of, (list, tuple)):
                for one in of:
                    yield from texts(one)

        found: dict[str, str] = {}
        for event in events:
            data = event.get("data") or {}
            for text in texts([event.get("body"), data.get("description"), data.get("fields")]):
                for other in _THREAD_ID.findall(text):
                    if other != tid and other in self._threads:
                        found[other] = self.title(other)
        return found

    def _message(self, message: Message) -> dict:
        return {
            "id": message.id, "revision": message.revision, "since": message.since,
            "text": redact_secrets(message.words)[:offers.MESSAGE_CHARS], "button": message.button,
            "attachments": [
                {"name": plain_line(str(a.get("name") or ""), LINE_CHARS), "size": a.get("size"),
                 "kind": a.get("kind") or "file"} for a in message.attachments],
            "by": plain_line(message.by, LINE_CHARS) if message.by else None,
            "client_id": message.client_id, "message_id": message.post_id,
            "state": "changing" if message.changing else "next" if message.sent_now else "waiting",
            "can": list(offers.for_message(self._cap, message)),
        }

    def _interrupt(self, tid: str) -> dict | None:
        """Whether a new message may stop what has this thread. None: nothing has it."""
        found = self._cap.interrupts.get(tid)
        return found and {"allowed": found.allowed, "why": found.why or None, "lost": list(found.lost)}

    def _settings(self, of: ThreadRef | None = None) -> dict:
        """What a session is set to and could be, or a new one without ``of``."""
        cap = self._cap
        model = of.model if of else None
        models: dict[str, str] = {}   # by name: several ids can be one model
        for one in (*cap.models, *([model] if model else [])):
            models.setdefault(short_model_label(one), one)
        if model:
            models[short_model_label(model)] = model

        def setting(own: str | None, default: str | None, names: Mapping[str, str]) -> dict:
            return {"own": own, "default": default,
                    "choices": [{"value": value, "name": name} for value, name in names.items()]}

        return {
            "mode": setting(of.mode if of else None, cap.mode, MODE_DISPLAY),
            "effort": setting(of.effort if of else None, cap.effort, EFFORT_DISPLAY),
            # Which one the default is depends on what the session does.
            "model": setting(model, None, {value: name for name, value in models.items()}),
        }

    def _actions(self, tid: str) -> dict:
        """What can be done in this thread now. From the state of the bot and
        never from the buttons in the log: most old ones are about branches that
        are long gone. The inbox asks the same again when one is tapped."""
        offer = self._branch_of(tid)
        more = self._more(tid)
        return {
            "stop": self._stoppable.get(tid),
            "branch": offer and {
                "instance_id": offer.inst.id, "name": offer.inst.branch,
                "into": offer.inst.original_branch, "busy": offer.busy,
            },
            "later": self._later(tid),
            "started": self._started(tid) if "close" in more["can"] else [],
        } | more

    def _branch_of(self, tid: str) -> BranchOffer | None:
        cap = self._cap
        return branch_offer(
            self._threads[tid].session_id, instances=cap.runs, chained=cap.chained,
            running=cap.tracked, pending=cap.pending_merges,
            card_instance=recap.card_instance_id(cap.recaps.get(tid)), in_flight=cap.in_flight,
            # A git that cannot answer offers nothing.
            ahead=lambda path, base, branch: self._git.ahead(path, base, branch) or 0,
        )

    def _started(self, tid: str) -> list[dict]:
        """What this one started that can be closed along with it: it is finished, and
        nothing in it is left to do. A branch of it is a session of its own."""
        found = []
        for other in reversed(self._members.get(self._root[tid], ())):
            if self._threads[other].parent_thread_id != tid or self._states[other] != "completed":
                continue
            target = offers.for_thread(self._cap, self._rests, other, self._item_of.get(other)).can.get("close")
            if target and self._branch_of(other) is None:
                found.append({"thread": other, "target": target, "title": self.title(other), "repo": self._repo_of(other)})
        return found

    def _more(self, tid: str) -> dict:
        found = offers.for_thread(self._cap, self._rests, tid, self._item_of.get(tid))
        return {
            "can": {what: about for what, about in found.can.items()
                    if what != "close" or self._states[tid] != "closed"},
            "open": [plain_line(line, LINE_CHARS) for line in found.open], "answers": found.answers,
            "missed": {run: mark and {"id": mark.id, "kind": mark.kind} for run, mark in found.missed.items()},
        }

    def _later(self, tid: str) -> dict | None:
        if tid in self._snoozed:
            return {"until": self._snoozed[tid].back_at, "when_short": self._snoozed[tid].when_short}
        item = self._item_of.get(tid)
        return {"until": None, "when_short": False} if item and self._fits(item, self._states[tid]) else None

    def repo_path(self, name: str) -> str | None:
        """Where a registered project is on this machine."""
        return self._cap.repos.get(name)

    def repo_of(self, tid: str) -> str:
        return self._repo_of(tid)

    def _has_repo(self, name: str) -> bool:
        return name in self._cap.repos or (bool(name) and name in self._by_repo)

    def _archive(self, name: str) -> list[str]:
        """What is not active, newest first. A member of a family from this
        project is inside that family, and listed with it."""
        if name not in self._archives:
            def is_listed(tid: str) -> bool:
                root = self._root[tid]
                if root != tid and self._repo_of(root) == name:
                    return False
                return not (tid in self._asking or tid in self._pinned or (tid in self._members and self._is_active(tid)))
            self._archives[name] = [t for t in self._by_repo.get(name, ()) if is_listed(t)]
        return self._archives[name]

    def _archive_page(self, archive: list[str], cursor: str | None) -> dict:
        some, cursor = self._page(archive, cursor, ARCHIVE_PAGE)
        threads = self._summaries(some)
        return {"cursor": cursor, "entries": [
            {"thread": t, "family": self._family(t["id"]) if t["id"] in self._members else None}
            for t in threads]}

    def _page(self, ids: list[str], cursor: str | None, size: int) -> tuple[list[str], str | None]:
        """The next ones after ``cursor``. That is a place in time, not a
        number of rows: a thread that moves up in between shifts nothing."""
        if cursor:
            at, _, tid = cursor.partition("~")
            try:
                place = (float(at), int(tid))
            except ValueError:
                raise BadCursor from None
            ids = [t for t in ids if self._order(t) < place]
        some = ids[:size]
        if len(ids) <= size:
            return some, None
        at, number = self._order(some[-1])
        return some, f"{at!r}~{number}"

    # --- Branches ---

    def _branches(self, name: str) -> list[dict]:
        """Open ones with work in them, and what was merged lately. Without the
        ones whose thread is not known: there is nothing to say about those."""
        path = self._cap.repos.get(name)
        if not path:
            return []
        runs = {r.branch: r for r in reversed(self._cap.runs) if r.branch and r.repo_name == name}
        found: dict[str, dict] = {}

        def add(branch: str, tid: str | None, state: str, at: float) -> None:
            if tid is not None and branch not in found:
                found[branch] = {"name": branch, "title": self.title(tid), "state": state,
                                 "thread_id": tid, "at": at}

        for branch, at in self._git.heads(path).items():
            run = runs.get(branch)
            tid = (self._thread_of_id(run.id) if run else None) or self._known(
                self._history.branches.get((name, branch)))
            if tid and (self._git.ahead(path, (run.original_branch if run else None) or "HEAD", branch) or 0) > 0:
                add(branch, tid, "open", at)
        for branch, by, at in self._git.merges(path):
            add(branch, self._thread_of_id(by) or self._thread_of_id(branch.rpartition("/")[2]), "merged", at)
        return sorted(found.values(), key=lambda b: b["at"], reverse=True)
