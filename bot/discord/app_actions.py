"""What the owner taps in the own app, done by the bot.

Three kinds of taps, and the rules are the same for all of them:

- what belongs to a session (``act``): its branch, its run, its next step, a wait;
- a second session out of a conversation (``act`` with ``branch``);
- what waits for the owner without being a session (``item``): a key, a deploy,
  an update, another machine's question.

Close is one of a session's too, and has a file of its own (app_closing.py).

1. The app sends back the name of what it was shown (a run, a wake, an entry of
   the queue, the command of a deploy). What can be done is worked out again here,
   on the loop, by the same function that offered it (``bot/app_server/offers.py``).
   When that is not the same any more the answer is ``stale`` and nothing is done.
2. The id is stored first and nothing is awaited from there until the tap is taken.
   So of a tap here and one in Discord only one can win, the same id never does it
   twice, and with a full disk nothing is taken out of a list and then lost.
3. What a tap does is never written here. It is in ``taps.py``, ``deploy_flow.py``,
   ``watches.py`` and ``inbound.py``, which the buttons in Discord call too.
4. The card in Discord is settled as a tap there would do. When that fails, what
   was asked for is done all the same.
5. Logged are actions and ids. Never what somebody wrote, what a command printed,
   or a value.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import time
from collections.abc import Awaitable, Callable, Coroutine, Iterator, Sequence
from dataclasses import dataclass, field
from datetime import datetime
from functools import partial
from typing import TYPE_CHECKING, Any, get_args

from bot.app_server import capture, offers, resting
from bot.app_server.inbox import ACTIONS, HELD, SENT, Action, NotSent, Picture, Remarks, State
from bot.app_server.model import INBOX_FOR
from bot.app_server.offers import ItemAction
from bot.discord import copies, deploy_flow, inbound, peer_turns, reach, taps
from bot.discord.access import AccessResult
from bot.discord.app_files import AppFile
from bot.engine import (
    fresh_start, live_state, missed, notices, peer_questions, pending, quiet, recap, schedules, steering, waiting,
    watches,
)
from bot.engine.branch_actions import announce_branch_action, branches_in_flight
from bot.engine.chain_git import BranchOffer, branch_offer
from bot.engine.cmd_state import _get_channel_lock
from bot.platform.recording import person
from bot.store import event_log

if TYPE_CHECKING:
    from bot.discord.bot import ClaudeBot

log = logging.getLogger(__name__)

OWNER = AccessResult(allowed=True, is_owner=True)

# How long the app is told how something ended that nothing else shows.
OUTCOME_SECS = 15 * 60
AWAY_SECS = 60     # a shorter outage is nothing to tell in the app
# A restart is asked for and comes within seconds. When it does not come, the
# button is back after this.
_RESTART_SECS = 5 * 60

# What each one is called on a button in Discord.
_ON_BRANCH: dict[Action, str] = {"merge": "merge", "discard": "discard", "stop": "kill"}
_STARTS: dict[Action, str] = {"retry": "retry", "continue": "continue_autopilot", "resolve": "resolve_merge",
                             "build_and_ship": "build_and_ship", "tldr": "tldr", "where": "where",
                             "fresh_start": "fresh_start",
                             "continue_anyway": "continue_anyway"}
_HELD: dict[Action, str] = {"start_now": "usage_run", "queue": "usage_queue", "stop_waiting": "usage_cancel"}
_ON_MESSAGE: tuple[Action, ...] = ("send_now", "cancel_waiting")
_ON_ANSWER: tuple[Action, ...] = get_args(offers.OnAnswer)
_STALE_BRANCH = "This branch can't be merged or discarded right now. Nothing was done."
_STALE_RUN = "That run is already over. Nothing was stopped."
_STALE = "That changed in the meantime. Nothing was done."
NO_SCHEDULE = "That schedule is not there any more."
_STARTS_NOTHING = "The bot is about to restart, so nothing starts now. Try again in a moment."
_NOT_BY_THIS_ONE = ("This is about this device itself, so another one has to say that it is fine. Or look at "
                    "`/app devices` in Discord, and it is gone.")


# What is left to do once a tap is taken, and how to keep others off it meanwhile.
_Work = Coroutine[Any, Any, None]
_Claim = Callable[[], Callable[[], None]]


class _AnyBranch(waiting.GitReader):
    """Git may not run on the loop. A branch that might ask counts as asking."""

    def branch_exists(self, *_: str) -> bool:
        return True

    def is_ancestor(self, *_: str) -> bool:
        return False

    def ahead(self, *_: str) -> int:
        return 1


_ANY_BRANCH = _AnyBranch()


@dataclass
class _Send:
    """One id between its first request and the store."""

    thread_id: str   # empty while the thread of a new session is being made
    repo: str | None = None   # only for a new session
    note: str = ""
    interrupt: bool = False   # stop what runs, once the door let it through
    # Here and not on disk: a message on hold that is dropped takes them along.
    pictures: Sequence[Picture] = field(default=(), repr=False)
    files: Sequence[AppFile] = field(default=(), repr=False)
    task: asyncio.Task | None = None
    held: bool = False
    # The owner answered the hold, maybe before ``say`` heard it was opened.
    resumed: bool = False
    source: str | None = None   # only for a branch: the session it comes from
    suggested: str | None = None   # the suggested reply the owner began from
    # The pieces of an answer stay here while the door reads what they said about them.
    remarks: Remarks | None = field(default=None, repr=False)


def _away_since() -> str:
    """"Discord can't be reached since 14:05", on the owner's clock."""
    if (began := reach.since()) is None:
        return "Discord can't be reached"
    at, now = (datetime.fromtimestamp(t, quiet.owner_tz()) for t in (began, time.time()))
    day = "" if at.date() == now.date() else f"{at:%A} " if (now.date() - at.date()).days < 7 else f"{at:%d %B} "
    return f"Discord can't be reached since {day}{at:%H:%M}"


class AppActions:
    """Lives on the bot's event loop, like everything it touches."""

    def __init__(self, bot: ClaudeBot) -> None:
        self._bot = bot
        self._open: dict[str, _Send] = {}
        self._turns: dict[asyncio.Task, float] = {}
        self._starting: set[str] = set()       # threads in which a tap here starts a run
        self._busy: dict[str, float] = {}      # item -> until when it counts as being done
        self._outcomes: dict[str, capture.Outcome] = {}
        self._stopping = False

    # --- what belongs to a session ---

    async def act(self, thread_id: str, client_id: str, action: Action, target: str,
                  message_id: str | None = None) -> tuple[State, str]:
        """No await until it is taken, except for a branch, which has its own way."""
        self._check(thread_id)
        if action not in ACTIONS:
            raise NotSent("bad_request", "That is not something this session takes.")
        if action == "branch":
            return await self._branch(thread_id, client_id, target, message_id)
        if (earlier := self._earlier(thread_id, client_id)) is not None:
            return earlier, thread_id
        if client_id in self._open:
            raise NotSent("bad_request", "That id is taken.")
        store = self._bot._store
        quiet.note_owner_seen(store)
        claim = None
        with self._stored(client_id, thread_id):
            if action in _ON_BRANCH:
                work, claim = self._on_branch(thread_id, action, target)
            elif action in _ON_MESSAGE:
                work = self._on_message(thread_id, action, target)
            elif action in _ON_ANSWER:
                work = self._on_answer(thread_id, action, target)
            else:
                work = self._on_offer(thread_id, action, target)
                if action in _STARTS:
                    claim = partial(self._claim_start, thread_id)
        task = self._start_turn(work)
        if claim:
            # Only now: a claim with no task to end it would hold until a restart.
            over = claim()
            task.add_done_callback(lambda _: over())
        waiting.notify_changed()
        return SENT, thread_id

    @contextlib.contextmanager
    def _stored(self, client_id: str, about: str) -> Iterator[None]:
        """The id is known before anything is taken, and free again when nothing was."""
        store = self._bot._store
        store.put_app_send(client_id, about, [])
        try:
            yield
        except BaseException:
            store.drop_app_send(client_id)
            raise

    def _on_branch(self, thread_id: str, action: Action, target: str) -> tuple[_Work, _Claim | None]:
        """Merge, discard and stop. Also gives how to keep others off the branch."""
        inst = message_id = None
        if action == "stop":
            fits = self._runs_here(thread_id, target)
        else:
            offer = self._branch_offer(thread_id)
            fits = offer is not None and not offer.busy and offer.inst.id == target
            if fits:
                inst = offer.inst
                message_id = self._card_of(thread_id, inst)
        if not fits:
            self._stale(thread_id, f"{_ON_BRANCH[action]}:{target}",
                        _STALE_RUN if action == "stop" else _STALE_BRANCH)
        return (self._press(thread_id, action, _ON_BRANCH[action], target, message_id),
                partial(announce_branch_action, inst) if inst else None)

    def _on_message(self, thread_id: str, action: Action, target: str) -> _Work:
        """Send a waiting message now, or cancel it."""
        self._message(thread_id, action, target)
        if action == "send_now":
            answer = steering.put_first(self._steer(), target)
        else:
            answer = steering.take_back(target)
        entry = self._steered(thread_id, action, target, answer)
        self._log_tap(thread_id, f"{action}:{target}")
        return self._settle_message(answer) if action == "send_now" else self._cancelled(entry)

    def _message(self, thread_id: str, what: offers.OnMessage, target: str) -> None:
        """Is this offered for a message that waits here?"""
        cap = self._look(time.time())
        found = next((m for m in cap.messages if m.id == target and m.thread_id == thread_id), None)
        if found is None:
            became = pending.how_it_ended(target) or "gone"
            self._stale(thread_id, f"{what}:{target}", steering.too_late(steering.Answer(False, became)))
        if what not in offers.for_message(cap, found):
            refused = cap.interrupts.get(thread_id) if what == "send_now" and not found.changing else None
            if refused and not refused.allowed:
                raise NotSent("unavailable", refused.why)
            self._stale(thread_id, f"{what}:{target}")

    def _steer(self) -> steering.Bot:
        return steering.Bot(self._bot._store, self._bot._runner, self._bot.messenger)

    def _steered(self, thread_id: str, what: str, target: str, answer: steering.Answer) -> pending.PendingPrompt:
        if not answer.done or answer.entry is None:
            if answer.state == "refused":
                raise NotSent("unavailable", answer.why)
            self._stale(thread_id, f"{what}:{target}", steering.too_late(answer))
        return answer.entry

    async def _settle_message(self, answer: steering.Answer) -> None:
        if answer.stopping is not None:
            await asyncio.shield(answer.stopping)

    async def _cancelled(self, entry: pending.PendingPrompt) -> None:
        await steering.drop_card(self._bot.messenger, entry)
        await copies.cancelled(self._bot, entry)

    def _on_answer(self, thread_id: str, action: Action, target: str) -> _Work:
        """Mark an answer as missed, or say what kind of miss it was. Starts nothing,
        so it does not matter what the thread is doing."""
        noted = self._offered(thread_id)[1].missed
        if action == "missed":
            inst = self._bot._store.get_instance(target)
            if inst is None or target not in noted or noted[target]:
                self._stale(thread_id, f"missed:{target}")
            self._log_tap(thread_id, f"missed:{target}")
            return self._noted(thread_id, missed.note, inst, thread_id)
        kind = offers.KINDS[action]
        if not any(mark and mark.id == target and mark.kind is None for mark in noted.values()):
            self._stale(thread_id, f"missed_kind:{target}|{kind}")
        self._log_tap(thread_id, f"missed_kind:{target}|{kind}")
        return self._noted(thread_id, missed.amend_kind, target, kind)

    async def _noted(self, thread_id: str, write: Callable[..., Any], *about: Any) -> None:
        try:
            await asyncio.to_thread(write, *about)
        except Exception:
            await self._tell(thread_id, "That could not be noted, so it does not count yet.")
            raise
        waiting.notify_changed()

    def _on_offer(self, thread_id: str, action: Action, target: str) -> _Work:
        """Everything ``offers.for_thread`` has. Takes it, and gives what is left to do."""
        cap, offered = self._offered(thread_id)
        # The lock is held from the first moment of a turn, before it shows as one.
        if (offered.can.get(action) != target or thread_id in self._starting
                or _get_channel_lock(thread_id).locked()):
            self._stale(thread_id, f"{action}:{target}")
        if action in _STARTS:
            inst = self._bot._store.get_instance(target)
            card = self._card_of(thread_id, inst) if inst else None
            return self._press(thread_id, action, _STARTS[action], target, card, starts=True)
        if action == "resume":
            tap = self._claimed(thread_id, action, taps.resume_parent(self._bot, target, thread_id))
            card = tap.entry.get("msg_id")
            return self._finish(thread_id, action, tap, self._bot.messenger.strip_button_rows(
                thread_id, card, "orch_resume:") if card else None)
        if action == "fresh_back":
            if not fresh_start.drop(self._bot._store, thread_id):
                self._stale(thread_id, f"{action}:{target}")
            self._log_tap(thread_id, f"{action}:{target}")
            return self._bot.messenger.send_text(
                thread_id, "Back in the old conversation. Your next message goes on in it.")
        if any(h.id == target for h in cap.held):
            return self._on_held(thread_id, action, target)
        ended = (watches.start_now if action == "start_now" else watches.stop_waiting)(self._bot._store, thread_id)
        if ended is None:
            self._stale(thread_id, f"{action}:{target}")
        self._log_tap(thread_id, f"{action}:{target}")
        return watches.tell_ended(self._bot.messenger, thread_id, ended)

    def _on_held(self, thread_id: str, action: Action, target: str) -> _Work:
        """A start that waits: an entry of the queue, or a run until its limit resets."""
        bot = self._bot
        if bot._store.get_instance(target):
            tap = self._claimed(thread_id, action, taps.parked_run(bot, target, start=action == "start_now"))
            return self._finish(thread_id, action, tap)
        tap = self._claimed(thread_id, action, taps.held_start(bot, _HELD[action], target))
        return self._finish(thread_id, action, tap, bot._retire_gate_message(tap.entry, content=tap.text))

    async def _press(self, thread_id: str, action: Action, button: str, target: str,
                     message_id: str | None, *, starts: bool = False, at: float | None = None) -> bool | None:
        """What the button of that name in Discord does. ``at`` is when it was tapped,
        when that is not now. False when it was a close that did not get through."""
        channel = await self._woken(thread_id)
        self._log_tap(thread_id, f"{button}:{target}", message_id=message_id)
        pressed = inbound.Pressed(
            channel_id=thread_id, user_id=self._bot._discord_user_id,
            user_name=self._owner_name(channel), access=OWNER, action=button,
            instance_id=target, source_msg_id=message_id, at=at,
        )
        try:
            if starts:
                await inbound.run_starting_action(self._bot, pressed, channel)
                return None
            else:
                return await inbound.run_action(self._bot, pressed)
        except Exception:
            # The app was told it is on its way. Say here that it went wrong.
            await self._tell(thread_id, f"Something went wrong with that {action} from the app. "
                             "Look at the session before you try it again.")
            raise

    def _claim_start(self, thread_id: str) -> Callable[[], None]:
        self._starting.add(thread_id)
        return partial(self._starting.discard, thread_id)

    def _claimed(self, thread_id: str, action: Action, tap: taps.Tap) -> taps.Tap:
        if tap.state == "refused":
            raise NotSent("unavailable", tap.text)
        if not tap.done:
            self._stale(thread_id, action, tap.text)
        self._log_tap(thread_id, action)
        return tap

    async def _finish(self, thread_id: str, action: Action, tap: taps.Tap,
                      settle: Awaitable[Any] | None = None) -> None:
        if settle is not None:
            await _settled(settle)
        if tap.after is None:
            return
        try:
            await tap.after()
        except Exception:
            await self._tell(thread_id, f"Something went wrong with that {action.replace('_', ' ')} from "
                             "the app. Look at the session before you try it again.")
            raise

    # --- a second session out of a conversation ---

    async def _branch(self, thread_id: str, client_id: str, target: str,
                      message_id: str | None) -> tuple[State, str]:
        bot = self._bot
        if record := bot._store.get_app_send(client_id):
            made = bot._forums.thread_to_project(record["thread_id"])
            if made is None or made[1].branched_from != thread_id:
                raise NotSent("bad_request", "That id is taken.")
            return SENT, record["thread_id"]
        if send := self._open.get(client_id):
            if send.source != thread_id:
                raise NotSent("bad_request", "That id is taken.")
            return await asyncio.shield(send.task), send.thread_id
        self._needs_discord("A new session")
        quiet.note_owner_seen(bot._store)
        _, offered = self._offered(thread_id)
        if (offered.answers.get(message_id) if message_id else offered.can.get("branch")) != target:
            self._stale(thread_id, f"branch:{target}")
        send = self._open[client_id] = _Send("", source=thread_id)
        send.task = asyncio.create_task(self._freeing(
            client_id, self._fork(send, client_id, target, message_id)))
        send.task.add_done_callback(_seen)
        return await asyncio.shield(send.task), send.thread_id

    async def _fork(self, send: _Send, client_id: str, target: str, message_id: str | None) -> State:
        bot = self._bot
        self._log_tap(send.source, f"branch:{target}", message_id=message_id)
        made = await taps.branch_session(
            bot, target, at_message=message_id, from_channel=send.source, access=OWNER,
            user_id=bot._discord_user_id,
            user_name=self._owner_name(bot.get_channel(int(send.source))))
        if isinstance(made, str):
            raise NotSent("unavailable", made)
        send.thread_id = made.thread_id
        bot._store.put_app_send(client_id, made.thread_id, [])
        self._start_turn(made.after())
        return SENT

    # --- what waits for the owner next to the sessions ---

    async def item(self, client_id: str, key: str, action: ItemAction, stamp: str | None = None,
                   device: str = "") -> State:
        """No await until it is taken. ``key`` is the one of its ``WaitingItem``."""
        self._check_ready()
        store = self._bot._store
        if record := store.get_app_send(client_id):
            if record["thread_id"] != key:
                raise NotSent("bad_request", "That id is taken.")
            return SENT
        if client_id in self._open:
            raise NotSent("bad_request", "That id is taken.")
        quiet.note_owner_seen(store)
        cap = self._look(time.time())
        offer = offers.for_item(cap, key)
        # With a stamp comes a command that the owner has read. What runs has to
        # be that one.
        if offer is None or action not in offer.actions or (offer.stamp and stamp != offer.stamp):
            raise NotSent("stale", _STALE)
        kind, _, about = key.partition(":")
        if kind == "notice" and device in cap.notices[key].not_by:
            raise NotSent("stale", _NOT_BY_THIS_ONE)
        if kind not in ("secret", "deploy", "update", "peer", "notice"):
            raise NotSent("stale", _STALE)
        with self._stored(client_id, key):
            if kind == "secret":
                work = self._on_key(about, action)
            elif kind == "deploy":
                work = self._on_deploy(key, about.rpartition(":")[0], action, cap)
            elif kind == "update":
                work = self._on_update(key, about, action)
            elif action == "run_again":
                work = self._run_schedule(cap.notices[key].subject)
            elif kind == "notice":
                work = notices.got_it(store, key)
            else:
                work = self._on_question(key, about, action)
        log.info("App: %s on an item (%s)", action, kind)
        if work is not None:
            self._start_turn(work)
        waiting.notify_changed()
        return SENT

    def desk(self) -> capture.Desk:
        """What of this the app is shown."""
        now = time.time()
        self._busy = {key: until for key, until in self._busy.items() if now < until}
        self._outcomes = {key: o for key, o in self._outcomes.items() if now - o.at < OUTCOME_SECS}
        return capture.Desk(deploying=deploy_flow.deploying(), busy=frozenset(self._busy),
                            outcomes=tuple(sorted(self._outcomes.values(), key=lambda o: -o.at)),
                            deployed=deploy_flow.last_runs(), schedules=self._schedules_to_run(),
                            discord_away_since=reach.since() if reach.away_secs() >= AWAY_SECS else None)

    def _schedules_to_run(self) -> dict[str, bool]:
        """By id, and whether it runs already."""
        scheduler = self._bot._scheduler
        if scheduler is None:
            return {}
        runs = scheduler.running()
        return {row.id: row.id in runs for row in self._bot._store.all_schedules() if schedules.is_own(row)}

    def _run_schedule(self, sid: str) -> None:
        """Start it, whatever its time. One that runs already goes on as it is."""
        runs = self._schedules_to_run().get(sid)
        if runs is None:
            raise NotSent("stale", NO_SCHEDULE)
        if not runs and not self._bot._scheduler.run_now(sid):
            raise NotSent("unavailable", _STARTS_NOTHING)

    def _on_key(self, token: str, action: ItemAction) -> _Work:
        bot = self._bot
        tap = _done(taps.key_request(
            bot, token, allow=action == "allow", user_id=bot._discord_user_id,
            user_name=self._owner_name(None)))

        async def finish() -> None:
            if card := tap.entry.get("msg_id"):
                await _settled(bot.messenger.edit_text(tap.entry["channel_id"], card, tap.text))
            if tap.after:
                await tap.after()

        return finish()

    def _on_deploy(self, key: str, repo: str, action: ItemAction, cap: capture.Capture) -> _Work:
        bot = self._bot
        if action == "approve":
            return self._approve(key, repo, cap.deploys[repo].shown)
        project = bot._forums.forum_projects.get(repo)
        channel_id = (project.control_thread_id if project else None) or bot._lobby_channel_id
        if not channel_id:
            raise NotSent("unavailable", "The bot has no place to report a deploy yet.")
        tap = _done(deploy_flow.start_deploy(
            bot, repo, bot.get_partial_messageable(int(channel_id)), str(channel_id),
            shown=cap.deploys[repo].shown))
        # One for a project: also what became of one that went out for other work.
        self._outcomes = {k: o for k, o in self._outcomes.items() if not (o.repo == repo and k.startswith("deploy:"))}
        return self._deploy(key, repo, tap)

    async def _approve(self, key: str, repo: str, shown: tuple[str, str]) -> None:
        tap = await deploy_flow.approve_deploy(self._bot, repo, shown=shown)
        if not tap.done:
            self._ended(key, repo, "Not approved", tap.text, ok=False)
        waiting.notify_changed()

    async def _deploy(self, key: str, repo: str, tap: taps.Tap) -> None:
        try:
            result = await tap.after()
        except Exception:
            self._ended(key, repo, "The deploy broke off", "The bot's log has the details.", ok=False)
            raise
        if result is None:   # the bot restarts, and what comes up answers for itself
            self._busy[key] = time.time() + _RESTART_SECS
        else:
            ok, error = result
            self._ended(key, repo, "Deployed" if ok else "The deploy failed", "" if ok else error, ok=ok)
        waiting.notify_changed()

    def _on_update(self, key: str, sha: str, action: ItemAction) -> _Work | None:
        if action == "later":
            _done(taps.leave_update(self._bot, sha))
            return None
        self._busy[key] = time.time() + _RESTART_SECS
        return self._apply(key, sha)

    async def _apply(self, key: str, sha: str) -> None:
        outcome = await taps.apply_update(self._bot, sha)
        self._ended(key, None, "Updated" if outcome.applied else "Not updated", outcome.message, ok=outcome.applied)
        if outcome.applied:
            await taps.finish_update(self._bot, outcome)
        else:
            self._busy.pop(key, None)
        waiting.notify_changed()

    def _on_question(self, key: str, qid: str, action: ItemAction) -> _Work:
        store = self._bot._store
        record = store.peer_received(qid) or {}
        tap = _done(peer_turns.tap(
            self._bot, peer_questions.RUN_ACTION if action == "run" else peer_questions.DECLINE_ACTION,
            qid, str(record.get("card_thread_id") or "")))
        if action == "run":
            self._ended(key, record.get("repo"), "Question from another machine", tap.text, ok=True)
        transport = peer_questions.get_transport()
        return _settled(transport.edit_card(str(record.get("card_message_id") or ""), tap.text))

    def _ended(self, key: str, repo: str | None, title: str, text: str, *, ok: bool) -> None:
        self._outcomes[key] = capture.Outcome(key, repo, title, text, ok, time.time())

    # --- what every request needs ---

    def _check_ready(self) -> None:
        # No owner id means the bot cannot tell whose words these would be.
        if self._stopping or self._bot._discord_user_id is None or not self._has_sessions():
            raise NotSent("unavailable")

    def _has_sessions(self) -> bool:
        """The map of the sessions is read before the app can ask anything, and what
        is done here goes on without Discord. Only a bot that nobody watches the road
        of (``reach.install``) has nothing but discord.py's own word."""
        return reach.current() is not None or self._bot.is_ready()

    def _discord_there(self) -> bool:
        return reach.there() if reach.current() is not None else self._bot.is_ready()

    def _needs_discord(self, what: str, kept: str = "") -> None:
        """Say no, in words for the owner, to the few things that can't be done while
        Discord is away. Nothing of it is done later by itself."""
        if reach.there():
            return
        raise NotSent("unavailable", f"{what} needs Discord, and {_away_since()}.{kept and ' ' + kept}")

    def _check(self, thread_id: str) -> None:
        self._check_ready()
        bot = self._bot
        forums = bot._forums
        lookup = forums.thread_to_project(thread_id)
        # Only a thread with a session behind it. A known one, so a number.
        if (
            lookup is None
            or thread_id in lookup[0].post_ids
            or thread_id in forums.user_control_thread_ids
            or int(thread_id) in forums.archive_channel_ids
            or int(thread_id) == bot._lobby_channel_id
        ):
            raise NotSent("not_found")

    def _earlier(self, thread_id: str, client_id: str) -> State | None:
        """The answer this id already got, if it got one."""
        record = self._bot._store.get_app_send(client_id)
        send = self._open.get(client_id)
        theirs = record["thread_id"] if record else send.thread_id if send else thread_id
        if theirs != thread_id:
            raise NotSent("bad_request", "That id belongs to another session.")
        if record:
            return SENT
        return HELD if send and send.held else None

    async def _freeing(self, client_id: str, work: Awaitable[State]) -> State:
        """Do ``work`` and let go of the id, unless it is now on hold. Whatever
        went wrong becomes a ``NotSent``."""
        state: State | None = None
        try:
            state = await work
            return state
        except NotSent:
            raise
        except Exception as exc:
            # The type and not the traceback: that could quote the message.
            log.warning("App: something could not be sent (%s)", type(exc).__name__)
            raise NotSent("unavailable") from None
        finally:
            if state != HELD:
                self._open.pop(client_id, None)

    # --- what the app is shown, as it is this moment ---

    def _look(self, now: float) -> capture.Capture:
        bot = self._bot
        return capture.take(store=bot._store, runner=bot._runner,
                            forum_projects=bot._forums.forum_projects, now=now, desk=self.desk())

    def _asking(self, cap: capture.Capture, rests: resting.Rests, thread_id: str, now: float,
                ) -> waiting.WaitingItem | None:
        return next((item for item in waiting.collect(
            self._bot._store, cap.threads, now=now, git=_ANY_BRANCH, also=rests.asks, inbox_for=INBOX_FOR,
        ) if item.thread_id == thread_id), None)

    def _offered(self, thread_id: str) -> tuple[capture.Capture, offers.ThreadOffers]:
        now = time.time()
        cap = self._look(now)
        rests = resting.sort_out(cap)
        return cap, offers.for_thread(cap, rests, thread_id, self._asking(cap, rests, thread_id, now))

    def _branch_offer(self, thread_id: str, ahead: Callable[[str, str, str], int] = lambda *_: 1,
                      ) -> BranchOffer | None:
        """What the server offers for this thread, asked of the bot itself. Only
        the commits are not counted again: that is a git process, and a merge
        of a branch without any does nothing."""
        store = self._bot._store
        lookup = self._bot._forums.thread_to_project(thread_id)
        return branch_offer(
            lookup[1].session_id if lookup else None,
            instances=fresh_start.runs(store),
            chained=store.get_all_autopilot_chains().keys(),
            running=self._bot._runner.tracked_ids,
            pending=store.list_pending_merges().keys(),
            card_instance=recap.card_instance_id(store.get_recap(thread_id)),
            in_flight=branches_in_flight(), ahead=ahead,
        )

    def _runs_here(self, thread_id: str, instance_id: str) -> bool:
        """Whether this run goes on, in this thread. By thread first: the merge
        resolver works here in a session of its own."""
        runner = self._bot._runner
        if instance_id not in runner.tracked_ids:
            return False
        for entry in live_state.snapshot(runner):
            if entry.instance_id == instance_id:
                return entry.thread_id == thread_id
        inst = self._bot._store.get_instance(instance_id)
        lookup = self._bot._forums.thread_to_project(thread_id)
        return bool(inst and lookup and inst.session_id
                    and fresh_start.current(self._bot._store)(inst.session_id) == lookup[1].session_id)

    # --- the thread in Discord ---

    def _card_of(self, thread_id: str, inst: Any) -> str | None:
        """The message whose buttons a tap in Discord would have used up."""
        return recap.branch_message_id(self._bot._store, thread_id, inst, self._bot.messenger.platform_name)

    async def _channel(self, thread_id: str) -> Any:
        found = self._bot.get_channel(int(thread_id))
        if found is None and not self._discord_there():
            return self._bot.get_partial_messageable(int(thread_id))
        return found or await self._bot.fetch_channel(int(thread_id))

    async def _woken(self, thread_id: str) -> Any:
        """The thread of a tap, open. The tap is already claimed, so from here it
        goes on whatever Discord says."""
        channel: Any = self._bot.get_partial_messageable(int(thread_id))
        try:
            channel = await self._channel(thread_id)
            # An archived thread refuses every edit, the button row's included.
            if getattr(channel, "archived", False):
                await channel.edit(archived=False)
        except Exception as exc:
            log.warning("App: a tapped thread could not be opened (%s)", type(exc).__name__)
        return channel

    async def _tell(self, thread_id: str, text: str) -> None:
        """The app has its answer already, so this one is told in the thread."""
        try:
            await self._bot.messenger.send_text(thread_id, text)
        except Exception as exc:
            log.warning("App: could not report a failure (%s)", type(exc).__name__)

    def _log_tap(self, thread_id: str, button: str, *, label: str | None = None,
                 message_id: str | None = None, stale: bool = False) -> None:
        data: dict = {"callback": button}
        if label:
            data["label"] = label
        if stale:
            data["stale"] = True
        event_log.record("tap", thread_id, actor=person(True), message_id=message_id, data=data)

    def _stale(self, thread_id: str, button: str, text: str = _STALE) -> None:
        self._log_tap(thread_id, button, stale=True)
        raise NotSent("stale", text)

    def _owner_name(self, channel: Any) -> str:
        user_id = self._bot._discord_user_id
        guild = getattr(channel, "guild", None)
        user = (guild.get_member(user_id) if guild else None) or self._bot.get_user(user_id)
        return user.display_name if user else "Owner"

    # --- what goes on after the answer ---

    def _start_turn(self, coro) -> asyncio.Task:
        """Apart from the request: a turn takes as long as it takes."""
        task = asyncio.create_task(coro)
        self._turns[task] = asyncio.get_running_loop().time()
        task.add_done_callback(self._turn_ended)
        return task

    def _turn_ended(self, task: asyncio.Task) -> None:
        self._turns.pop(task, None)
        if not task.cancelled() and (exc := task.exception()):
            log.error("App: a turn started from the app failed (%s)", type(exc).__name__)


def _done(tap: taps.Tap) -> taps.Tap:
    if tap.done:
        return tap
    raise NotSent("unavailable" if tap.state == "refused" else "stale", tap.text)


async def _settled(card: Awaitable[Any]) -> None:
    """The card in Discord. Only for the eye, so it never stops what was asked."""
    try:
        await card
    except Exception as exc:
        log.info("App: a card in Discord was not settled (%s)", type(exc).__name__)


def _seen(task: asyncio.Task) -> None:
    """Read a failure nobody waited for: the phone hung up."""
    if not task.cancelled():
        task.exception()
