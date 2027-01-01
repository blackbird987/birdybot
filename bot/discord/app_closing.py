"""Closing sessions from the own app, one or several, with an Undo.

A request is one tap with one id, whether it is about one session or forty:

1. Every session in it is checked on the loop by what offered its Close
   (``offers.for_thread``). One that works, waits, or has a branch that is not
   merged stays, with the reason. Nothing is awaited from there until the tap,
   the owner's marks and the record of the request are stored, in one save.
2. From then on the sessions are closed in every list (``owner_marks``). Discord
   is not touched yet, and that is the Undo: it puts the marks back.
3. ``tick`` carries it out when the time for Undo is over, by pressing Discord's
   own Close with the moment of the tap. So the record holds through a restart,
   and the first tick after one goes on with it.

At that moment each session is looked at once more. Something newer (a word of a
person, a turn with news) means it is not closed any more and nothing is pressed.
A run that is still going on may turn out to be a check without news, so that one
is asked again at the next tick.
"""

from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import Sequence
from functools import partial
from typing import TYPE_CHECKING

from bot.app_server import offers, resting
from bot.app_server.inbox import SENT, Action, Closed, NotSent, State, Stayed, ToClose
from bot.app_server.model import INBOX_FOR
from bot.discord import thread_names
from bot.discord.app_actions import _ANY_BRANCH, _STALE
from bot.discord.app_later import GONE, MANY_MAX, TAKEN
from bot.discord.app_marks import AppMarks
from bot.engine import owner_marks, quiet, recap, waiting
from bot.engine.cmd_state import _get_channel_lock
from bot.engine.snooze import UNDO_SECS

if TYPE_CHECKING:
    from bot.discord.bot import ClaudeBot

log = logging.getLogger(__name__)

# How long the answer to a request is kept for a phone that lost it.
_KEPT_SECS = 24 * 3600
# A close that Discord did not take is pressed again at the next minutes, this often.
_CLOSE_TRIES = 5
_WAITING, _DOING, _DONE, _UNDONE = "waiting", "doing", "done", "undone"
_BRANCH_OPEN = "Its branch is not merged yet"
_TOO_LATE = "It is too late to undo that. Write to the session to open it again."


class AppClosing(AppMarks):
    """Close with Undo, on top of the other taps."""

    def __init__(self, bot: ClaudeBot) -> None:
        super().__init__(bot)
        self._each_minute: dict[str, asyncio.Task] = {}
        self._refused: dict[tuple[str, str], int] = {}

    async def act(self, thread_id: str, client_id: str, action: Action, target: str,
                  message_id: str | None = None) -> tuple[State, str]:
        """``close`` from a page of before the Undo. That one asked already."""
        if action != "close":
            return await super().act(thread_id, client_id, action, target, message_id)
        self._check(thread_id)
        if (earlier := self._earlier(thread_id, client_id)) is not None:
            return earlier, thread_id
        done = await self.close(client_id, [ToClose(thread_id, target, confirmed=True)])
        if not done.closed:
            raise NotSent("stale", f"{done.stayed[0].why}. Nothing was done.")
        return SENT, thread_id

    async def close(self, client_id: str, asked: Sequence[ToClose]) -> Closed:
        self._check_ready()
        asked = list({one.thread_id: one for one in asked}.values())
        if not 0 < len(asked) <= MANY_MAX:
            raise NotSent("bad_request", f"That closes at most {MANY_MAX} sessions at once.")
        if (known := self._answer_to(client_id, asked)) is not None:
            return known
        commits = await self._count_commits(asked)
        # From here to the store without an await. The same tap can have come twice.
        if (known := self._answer_to(client_id, asked)) is not None:
            return known
        store = self._bot._store
        quiet.note_owner_seen(store)
        now = round(time.time(), 3)
        stayed = self._stay_open(asked, commits, now)
        closed = [one.thread_id for one in asked if one.thread_id not in stayed]
        if not closed:
            return Closed((), tuple(stayed.values()))
        before = {tid: owner_marks.of(store, tid).closed_at for tid in closed}
        for tid in closed:
            owner_marks.put(store, tid, persist=False, closed_at=now)
        owner_marks.put_closing(store, client_id, {
            "at": now, "due": now + UNDO_SECS, "threads": before, "left": closed, "state": _WAITING,
            "stayed": [{"thread": s.thread_id, "title": s.title, "why": s.why} for s in stayed.values()],
        }, persist=False)
        try:
            # The one save, of all of the above.
            store.put_app_send(client_id, closed[0] if len(asked) == 1 else f"close:{len(asked)}", [])
        except BaseException:
            for tid, was in before.items():
                owner_marks.put(store, tid, persist=False, closed_at=was)
            owner_marks.put_closing(store, client_id, None, persist=False)
            store.drop_app_send(client_id)
            raise
        log.info("App: %d sessions closed, %d stay", len(closed), len(stayed))
        waiting.notify_changed()
        return Closed(tuple(closed), tuple(stayed.values()), now + UNDO_SECS)

    async def undo_close(self, client_id: str) -> tuple[str, ...]:
        self._check_ready()
        store = self._bot._store
        record = owner_marks.closings(store).get(client_id)
        if record is None or record["state"] in (_DOING, _DONE):
            raise NotSent("stale", _TOO_LATE)
        if record["state"] == _UNDONE:
            return tuple(record["back"])
        quiet.note_owner_seen(store)
        # One that was closed again meanwhile, in Discord, is not this close's any more.
        mine = [tid for tid in record["threads"] if self._is_of(tid, record)]
        if not mine:
            raise NotSent("stale", _TOO_LATE)
        for tid in mine:
            owner_marks.put(store, tid, persist=False, closed_at=record["threads"][tid])
        owner_marks.put_closing(store, client_id, record | {"state": _UNDONE, "left": [], "back": mine}, persist=False)
        store.save(wait=True)
        waiting.notify_changed()
        return tuple(mine)

    def tick(self) -> None:
        """Once a minute, from the loop that saves. Never waited for, and never two
        at a time: Discord can take as long as it likes."""
        if self._stopping:
            return
        # Until the forums are looked through every thread looks as if it were gone.
        there = self._bot._ready_event.is_set() and self._discord_there()
        for name, work, allowed in (
            ("closing sessions", self._carry_out, there),
            ("bringing one back", self._bring_back, there or self._has_sessions()),
            ("names in Discord", partial(thread_names.settle, self._bot), there),
        ):
            if not allowed:
                continue
            if name not in self._each_minute:
                task = self._each_minute[name] = asyncio.create_task(work(), name=name)
                task.add_done_callback(self._minute_over)

    def _minute_over(self, task: asyncio.Task) -> None:
        self._each_minute.pop(task.get_name(), None)
        if not task.cancelled() and (exc := task.exception()):
            log.error("App: %s broke off (%s)", task.get_name(), type(exc).__name__, exc_info=exc)

    async def _carry_out(self) -> None:
        store = self._bot._store
        now = time.time()
        for client_id in owner_marks.closings(store):
            # As it is now: closing the ones before it may have taken a while.
            if (record := owner_marks.closings(store).get(client_id)) is None:
                continue
            if record["state"] in (_DONE, _UNDONE):
                if now - record["at"] > _KEPT_SECS:
                    owner_marks.put_closing(store, client_id, None)
                continue
            if now < record["due"]:
                continue
            for tid in list(record["left"]):
                if self._stopping:
                    return
                if record["state"] != _DOING:
                    # Before the first await: from here an Undo is too late.
                    record["state"] = _DOING
                    owner_marks.put_closing(store, client_id, dict(record))
                try:
                    if (target := self._what_now(tid, record)) == "":
                        continue
                    if target:
                        card = (store.get_recap(tid) or {}).get("msg_id")
                        done = await self._press(tid, "close", recap.CLOSE_ACTION, target, card, at=record["at"])
                        if done is False and not self._enough((client_id, tid)):
                            continue   # Discord did not take it, so the next tick presses it again
                except Exception as exc:
                    log.warning("App: a close went wrong (%s)", type(exc).__name__)
                    if not self._discord_there():
                        continue
                # Only now, so a restart in between closes it once more and not never.
                self._refused.pop((client_id, tid), None)
                record["left"] = [other for other in record["left"] if other != tid]
                owner_marks.put_closing(store, client_id, dict(record))
            if not record["left"]:
                owner_marks.put_closing(store, client_id, record | {"state": _DONE})

    def _enough(self, close: tuple[str, str]) -> bool:
        """A close that Discord refuses again and again is left at that, for instance of
        a thread that was deleted there. An outage does not count."""
        if not self._discord_there():
            return False
        self._refused[close] = tries = self._refused.get(close, 0) + 1
        return tries >= _CLOSE_TRIES

    # --- the parts ---

    def _answer_to(self, client_id: str, asked: Sequence[ToClose]) -> Closed | None:
        """What this id got before, if anything."""
        store = self._bot._store
        sent = store.get_app_send(client_id)
        if sent is None:
            if client_id in self._open:
                raise NotSent("bad_request", TAKEN)
            return None
        tids = {one.thread_id for one in asked}
        record = owner_marks.closings(store).get(client_id)
        if record is None:   # long ago, or not a close at all
            if sent["thread_id"] not in ({asked[0].thread_id} if len(asked) == 1 else {f"close:{len(asked)}"}):
                raise NotSent("bad_request", TAKEN)
            return Closed(tuple(tids))
        stayed = tuple(Stayed(s["thread"], s["title"], s["why"]) for s in record.get("stayed") or ())
        if tids != {*record["threads"], *(s.thread_id for s in stayed)}:
            raise NotSent("bad_request", TAKEN)
        return Closed(tuple(record["threads"]), stayed, record["due"] if record["state"] == _WAITING else None)

    async def _count_commits(self, asked: Sequence[ToClose]) -> dict[tuple[str, str, str], int]:
        """Of the branches that would keep a session open. Git runs in a worker, like
        for the page that showed them, and what it can't say counts as none there too."""
        wanted: set[tuple[str, str, str]] = set()

        def note(*branch: str) -> int:
            wanted.add(branch)
            return 1

        for one in asked:
            if not one.confirmed:
                self._branch_offer(one.thread_id, note)
        if not wanted:
            return {}
        git = waiting.GitReader()
        return await asyncio.to_thread(lambda: {b: git.ahead(*b) or 0 for b in wanted})

    def _stay_open(self, asked: Sequence[ToClose], commits: dict[tuple[str, str, str], int],
                   now: float) -> dict[str, Stayed]:
        """Those that can't be closed now. One look at the bot for all of them."""
        cap = self._look(now)
        rests = resting.sort_out(cap)
        items = {item.thread_id: item for item in waiting.collect(
            self._bot._store, cap.threads, now=now, git=_ANY_BRANCH, also=rests.asks, inbox_for=INBOX_FOR)}
        stay: dict[str, Stayed] = {}
        for one in asked:
            tid = one.thread_id
            try:
                self._check(tid)
            except NotSent:
                stay[tid] = Stayed(tid, "", GONE)
                continue
            why = offers.why_open(
                offers.for_thread(cap, rests, tid, items.get(tid)), target=one.target,
                busy=offers.is_busy(cap, tid) or self._is_starting(tid))
            if why is None and not one.confirmed and self._branch_offer(
                    tid, lambda *branch: commits.get(branch, 1)):
                why = _BRANCH_OPEN
            if why:
                self._log_tap(tid, f"{recap.CLOSE_ACTION}:{one.target}", stale=True)
                stay[tid] = Stayed(tid, self._title(tid), why)
        return stay

    def _is_starting(self, tid: str) -> bool:
        # The lock is held from the first moment of a turn, before it shows as one.
        return tid in self._starting or _get_channel_lock(tid).locked()

    def _is_of(self, tid: str, record: dict) -> bool:
        return owner_marks.of(self._bot._store, tid).closed_at == record["at"]

    def _what_now(self, tid: str, record: dict) -> str | None:
        """What to press Close for. Empty when what goes on there decides that first,
        and None when this is not a close any more."""
        lookup = self._bot._forums.thread_to_project(tid)
        if lookup is None or not self._is_of(tid, record):
            return None
        if not owner_marks.is_closed(record["at"], lookup[1].last_turn_at, lookup[1].last_human_at):
            return None
        cap, offered = self._offered(tid)
        if self._is_starting(tid) or offers.is_busy(cap, tid):
            return ""
        if "close" in offered.can:
            return offered.can["close"]
        # Something new is planned in it, or its branch is on the way in.
        return None if offers.goes_on(offered) else ""
