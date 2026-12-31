"""What can be done right now about a session, or about something that waits for
the owner without being one.

One rule for the own app, asked twice: by its server to show a button and by its
inbox when one is tapped. Every offer names what it is about (a run, a wake, an
entry of the queue), and a tap sends that name back. So what was replaced since
the app looked is ``stale``, and never done to something nobody was shown.

Pure, over a ``Capture``. Merge, discard and stop are not here: those come from
``chain_git.branch_offer`` and the live runs.
"""

from __future__ import annotations

import hashlib
from collections.abc import Iterable
from dataclasses import dataclass, field, replace
from typing import Literal, get_args

from bot.app_server.capture import Capture, Message, Miss, Run
from bot.app_server.resting import Rests
from bot.claude.auth_health import account_id
from bot.claude.types import InstanceOrigin, InstanceStatus
from bot.engine import missed
from bot.engine.notices import Notice
from bot.engine.waiting import _NOT_A_TURN, WaitingItem
from bot.platform.redact import redact_secrets

More = Literal["start_now", "stop_waiting", "queue", "retry", "continue", "resume", "resolve", "close", "branch",
               "build_and_ship", "tldr", "where", "fresh_start", "fresh_back", "continue_anyway"]
# About one answer: it got past everything, and then what kind of miss it was.
OnAnswer = Literal["missed", "missed_meaning", "missed_narrow", "missed_bug"]
KINDS: dict[OnAnswer, str] = {
    "missed_meaning": missed.KIND_NOT_WHAT_I_MEANT, "missed_narrow": missed.KIND_TOO_NARROW,
    "missed_bug": missed.KIND_BUG,
}
# What can be done about a message that waits for the thread to be free.
OnMessage = Literal["send_now", "cancel_waiting", "change"]
ItemAction = Literal["allow", "deny", "approve", "deploy", "apply", "later", "run", "decline", "got_it", "run_again"]
ITEM_ACTIONS: tuple[ItemAction, ...] = get_args(ItemAction)
Opens = tuple[Literal["thread", "repo", "devices", "accounts"], str]
About = Literal["key", "project", "reason", "command", "folder", "changes", "last_try", "commits", "question"]

# As much of a waiting message as the app gets. A longer one cannot be changed there,
# because the rest of it would be lost.
MESSAGE_CHARS = 16_000

_FAILED = (InstanceStatus.FAILED, InstanceStatus.KILLED)


@dataclass(frozen=True, slots=True)
class ThreadOffers:
    can: dict[More, str] = field(default_factory=dict)   # what each one is about
    open: tuple[str, ...] = ()                           # what closing would leave undone
    # From which answers a new session can start: its message in Discord -> the run.
    answers: dict[str, str] = field(default_factory=dict)
    # The runs that can be marked as missed, or are.
    missed: dict[str, Miss | None] = field(default_factory=dict)


@dataclass(frozen=True, slots=True)
class ItemOffer:
    actions: tuple[ItemAction, ...] = ()
    # In the words of whoever wrote it. Redact before it leaves the bot.
    about: tuple[tuple[About, tuple[str, ...]], ...] = ()
    stamp: str | None = None      # of the command that is shown, and its folder. A tap sends it back.
    busy: bool = False            # it is being done
    opens: Opens | None = None    # where it belongs, for one without a thread of its own
    count: int = 1                # how often it happened


def is_busy(cap: Capture, tid: str) -> bool:
    """A turn runs here, or a chain is between two of its steps."""
    running = {one.removeprefix("chain:") for one in cap.tracked}
    return (any(str(e.thread_id) == tid for e in cap.live)
            or any(r.id in running for r in _runs(cap, tid)))


def _runs(cap: Capture, tid: str) -> Iterable[Run]:
    """Those of the thread's session, newest first."""
    ref = cap.threads.threads.get(tid)
    return [r for r in cap.runs if r.session_id == ref.session_id] if ref and ref.session_id else []


def for_thread(cap: Capture, rests: Rests, tid: str, item: WaitingItem | None) -> ThreadOffers:
    """``item`` is what the thread waits for the owner with, snoozed or not."""
    runs = _runs(cap, tid)
    on_answers = {
        "answers": {msg: r.id for r in reversed(runs) for msg in r.answers},
        "missed": {r.id: cap.missed.get(r.id) for r in runs if "missed" in r.buttons and not r.nothing_new},
    }
    can: dict[More, str] = {}
    if forks := [r.id for r in runs if r.answers]:
        can["branch"] = forks[0]
    if is_busy(cap, tid):
        return ThreadOffers(can, **on_answers)

    # A start that waits is all there is to decide: it changes the rest.
    if asked := next((h for h in cap.held if h.thread_id == tid and h.asks), None):
        return ThreadOffers(can | {"start_now": asked.id, "queue": asked.id, "stop_waiting": asked.id}, **on_answers)
    if start := rests.starts.get(tid):
        return ThreadOffers(can | dict.fromkeys(start.can, start.id), **on_answers)
    if wait := rests.offers.get(tid):
        can |= dict.fromkeys(wait.can, wait.id)
    in_flight = any((r.repo_name or "", r.branch) in cap.in_flight for r in runs)
    if item and item.kind == "resume_parent":
        can["resume"] = item.key.partition(":")[2]
    if not in_flight:
        can |= _next_step(cap, runs)
        if "where" in can and (full := cap.full.get(tid)):
            # About the session as well, so up to the same last turn.
            if full.ready:
                can["fresh_back"] = can["where"]
            elif not full.why_not:
                can["fresh_start"] = can["where"]
        if not wait:
            can["close"] = close_target(runs, tid)
    left = (cap.recaps.get(tid) or {}).get("open_items") or ()
    return ThreadOffers(can, tuple(str(x) for x in left if str(x).strip()), **on_answers)


def for_message(cap: Capture, message: Message) -> tuple[OnMessage, ...]:
    """``send_now`` only while there is something to interrupt that may be. And
    ``change`` only when the app shows the words as they are: what it does not
    show would be gone from them after a change."""
    if message.changing:
        return ("cancel_waiting",)
    now = cap.interrupts.get(message.thread_id)
    found: list[OnMessage] = []
    if now and now.allowed and not message.sent_now:
        found.append("send_now")
    if (message.can_change and len(message.words) <= MESSAGE_CHARS
            and redact_secrets(message.words) == message.words):
        found.append("change")
    return (*found, "cancel_waiting")


def close_target(runs: Iterable[Run], tid: str) -> str:
    """What a Close is about: the last answer that somebody could read. ``runs``
    are those of the thread's session, newest first. A check without news leaves
    what is on the screen, so also this."""
    return next((r.id for r in runs if not r.nothing_new), tid)


# Why a session stays as it is, in words for the owner.
WORKING = "It is working"
BY_ITSELF = "It goes on by itself"


def goes_on(offered: ThreadOffers) -> bool:
    """A start or a wait of its own is still to come, so there is no Close."""
    return "stop_waiting" in offered.can or "start_now" in offered.can


def why_open(offered: ThreadOffers, *, busy: bool, target: str) -> str | None:
    """Why a session is not closed now, for whoever asked. None: it can be."""
    if busy:
        return WORKING
    if "close" not in offered.can:
        # A start or a wait that is still to come, or its branch on the way in.
        return BY_ITSELF if goes_on(offered) else "Its branch is being merged or discarded"
    return None if offered.can["close"] == target else "Something changed in it in the meantime"


def _next_step(cap: Capture, runs: Iterable[Run]) -> dict[More, str]:
    found: dict[More, str] = {}
    if merge := next((r.id for r in runs if r.id in cap.pending_merges), None):
        found["resolve"] = merge
    last = next((r for r in runs if r.origin not in _NOT_A_TURN and not r.nothing_new), None)
    if last is None:
        return found
    # A step that hit a usage limit failed as well, but what goes on is its chain,
    # and the thread says "Continue".
    stands_here = cap.paused.get(last.session_id or "") == last.id
    if last.status in _FAILED and not stands_here:
        found["retry"] = last.id
    elif last.session_id in cap.paused:
        # One of the two: they both have the chain go on.
        if check := _held_at(cap, runs, last):
            found["continue_anyway"] = check.id
        else:
            found["continue"] = last.id
    # About the last answer, as the buttons on its card.
    if "build_and_ship" in last.buttons:
        found["build_and_ship"] = last.id
    if last.long and "tldr" in last.buttons:
        found["tldr"] = last.id
    # About the session, which can be asked however its last turn ended.
    found["where"] = last.id
    return found


def _held_at(cap: Capture, runs: Iterable[Run], last: Run) -> Run | None:
    """The check that stopped the chain, when the owner's word is what it waits for."""
    if cap.next_step.get(last.session_id or "") == "verify_release":
        # Not always the last turn: the notes can be written again after it.
        last = next((r for r in runs if r.origin == InstanceOrigin.VERIFY_RELEASE), last)
    return last if last.held else None


# --- What waits for the owner next to the sessions ---

def stamp(shown: tuple[str, str]) -> str:
    """Of a command and the folder it runs in."""
    return hashlib.sha256("\0".join(shown).encode()).hexdigest()[:16]


def for_item(cap: Capture, key: str) -> ItemOffer | None:
    """None when it is gone, or when it is about a session and has its actions there."""
    kind, _, rest = key.partition(":")
    repo, _, ref = rest.rpartition(":")
    offer = None
    if kind == "secret" and (asked := cap.key_requests.get(rest)):
        offer = ItemOffer(("allow", "deny"), _about(key=asked.name, project=asked.repo, reason=asked.reason))
    elif kind == "deploy" and (deploy := cap.deploys.get(repo)) and ref == deploy.ref:
        # The bot itself only restarts for work that waits: its restart does not
        # wait for what runs, so it is not something to offer on every page.
        if deploy.own and not deploy.waits:
            return None
        offer = ItemOffer(
            ("deploy",) if deploy.approved else ("approve",),
            _about(command=deploy.command, folder=deploy.folder if deploy.elsewhere else "",
                   changes="\n".join(deploy.changes), last_try=deploy.error),
            stamp(deploy.shown))
        if repo in cap.desk.deploying:
            return ItemOffer((), offer.about, offer.stamp, busy=True)
    elif kind == "update" and cap.update and cap.update.sha == rest:
        offer = ItemOffer(("apply", "later"), _about(commits="\n".join(cap.update.subjects)))
    elif kind == "notice" and (notice := cap.notices.get(key)):
        offer = ItemOffer(("got_it",), (), notice.stamp, opens=_opens(cap, notice), count=notice.count)
        if notice.kind.name == "schedule_failed" and (runs := cap.desk.schedules.get(notice.subject)) is not None:
            # It goes by itself once a run went well.
            offer = replace(offer, actions=() if runs else ("run_again", "got_it"), busy=runs)
    elif kind in ("account", "login"):
        # On a page of its own: signing in takes more than a tap.
        offer = ItemOffer(opens=("accounts", account_id(rest if kind == "account" else rest.split(":", 1)[0])))
    elif kind == "peer" and (question := cap.questions.get(rest)):
        offer = ItemOffer(("run", "decline"), _about(project=question.repo, question=question.text))
    if offer and key in cap.desk.busy:
        return ItemOffer((), offer.about, offer.stamp, busy=True)
    return offer


def _opens(cap: Capture, notice: Notice) -> Opens | None:
    """Where a tap on it goes. Only to what the app has."""
    if notice.thread_id in cap.threads.threads:
        return "thread", notice.thread_id
    if notice.kind.name in ("code", "device"):
        return "devices", ""
    if notice.kind.name == "login_not_held":
        return "accounts", notice.subject
    return ("repo", notice.repo) if notice.repo in cap.repos else None


def _about(**facts: str) -> tuple[tuple[About, tuple[str, ...]], ...]:
    """Line by line, because a command is only exact with its line ends."""
    lines = ((name, tuple(s for s in text.splitlines() if s.strip())) for name, text in facts.items())
    return tuple((name, said) for name, said in lines if said)
