"""Putting sessions off from the own app, one or several, until a time or until
the owner's list is short.

The records and what they mean are in bot/engine/snooze.py. Nothing is posted,
and it does not count as a word of the owner in the thread, which would end the
snooze it sets.

``_bring_back`` is for those that wait until the list is short. It runs from the
tick in app_closing.py, and asks the server's own model how long the inbox is:
the same list the app shows, counted once more in ``World._inbox``. Without a
server nothing comes back this way, and the latest moment on the record counts.
"""

from __future__ import annotations

import time
from collections.abc import Sequence
from typing import TYPE_CHECKING

from bot.app_server import offers, resting
from bot.app_server.inbox import SENT, NotSent, PutOff, State, Stayed
from bot.app_server.model import INBOX_FOR, TITLE_CHARS
from bot.app_server.text import plain_line
from bot.discord.app_actions import _ANY_BRANCH, AppActions
from bot.engine import quiet, snooze, waiting

if TYPE_CHECKING:
    from bot.app_server.source import Source

# In one request, to close or to put off. More than a family has ever been.
MANY_MAX = 400
TAKEN = "That id is taken."
GONE = "It is not there any more"


class AppLater(AppActions):
    """Later, on top of the other taps."""

    # What the app's pages are made from. Set once there is a server.
    source: Source | None = None

    async def snooze(self, thread_id: str, client_id: str, until: float | None) -> State:
        """One session, from a page of before there could be several."""
        self._check(thread_id)
        if (earlier := self._earlier(thread_id, client_id)) is not None:
            return earlier
        done = await self.put_off(client_id, [thread_id], until, seen=True)
        if not done.put:
            raise NotSent("stale", f"{done.stayed[0].why}, so there is nothing to put off.")
        return SENT

    async def put_off(self, client_id: str, thread_ids: Sequence[str], until: float | None, *,
                      when_short: bool = False, seen: bool = False) -> PutOff:
        """``seen``: the page it was tapped on only offers this for what asks."""
        self._check_ready()
        tids = list(dict.fromkeys(thread_ids))
        if not 0 < len(tids) <= MANY_MAX:
            raise NotSent("bad_request", f"That puts off at most {MANY_MAX} sessions at once.")
        store, about = self._bot._store, tids[0] if len(tids) == 1 else f"later:{len(tids)}"
        if (sent := store.get_app_send(client_id)) is not None:
            if sent["thread_id"] != about:
                raise NotSent("bad_request", TAKEN)
            return self._as_it_is(tids, until)
        if client_id in self._open:
            raise NotSent("bad_request", TAKEN)
        now = time.time()
        if until is not None and when_short:
            until = snooze.latest(now)
        if until is not None and not now < until <= snooze.latest(now):
            raise NotSent("bad_request", f"Pick a time that is still to come, at most {snooze.MAX_DAYS} days away.")
        # Nothing is awaited from here to the store.
        stayed = self._not_now(tids, now, back=until is None, seen=seen)
        put = [tid for tid in tids if tid not in stayed]
        if not put:
            return PutOff((), tuple(stayed.values()))
        quiet.note_owner_seen(store)
        before = {tid: store.get_snooze(tid) for tid in put}
        for tid in put:
            if until is None:
                snooze.take_back(store, tid, now=now, persist=False)
            else:
                snooze.put_off(store, tid, until, now=now, short=when_short, persist=False)
        try:
            # The one save, of all of the above.
            store.put_app_send(client_id, about, [])
        except BaseException:
            for tid, was in before.items():
                store.put_snooze(tid, was, now=now, persist=False)
            store.drop_app_send(client_id)
            raise
        waiting.notify_changed()
        return PutOff(tuple(put), tuple(stayed.values()), until)

    # --- the parts ---

    def _as_it_is(self, tids: Sequence[str], until: float | None) -> PutOff:
        """For an app that lost the answer. Why one stayed is not kept."""
        now = time.time()
        held = {tid: record["until"] for tid in tids
                if (record := self._bot._store.get_snooze(tid)) and record["until"] > now}
        if until is None or len(tids) == 1:
            return PutOff(tuple(tids), until=held.get(tids[0]))
        return PutOff(tuple(held), tuple(Stayed(tid, self._title(tid), "It was not put off")
                                         for tid in tids if tid not in held),
                      max(held.values(), default=None))

    def _not_now(self, tids: Sequence[str], now: float, *, back: bool, seen: bool) -> dict[str, Stayed]:
        """Those that can't be put off, or not be had back. One look at the bot for all."""
        stay: dict[str, Stayed] = {}
        for tid in tids:
            try:
                self._check(tid)
            except NotSent:
                if len(tids) == 1:
                    raise
                stay[tid] = Stayed(tid, "", GONE)
        if back:
            return stay
        cap = self._look(now)
        rests = resting.sort_out(cap)
        # One that is put off already asks as well: this gives it another time.
        off: list[waiting.WaitingItem] = []
        asks = {item.thread_id for item in waiting.collect(
            self._bot._store, cap.threads, now=now, git=_ANY_BRANCH, also=rests.asks, inbox_for=INBOX_FOR,
            snoozed=off)}
        asks |= {item.thread_id for item in off}
        for tid in tids:
            why = None
            if tid in stay:
                continue
            if any(self._runs_here(tid, i) for i in self._bot._runner.tracked_ids):
                why = offers.WORKING
            elif tid in rests.starts or (tid in rests.waits and tid not in asks):
                why = offers.BY_ITSELF
            elif not seen and tid not in asks:
                why = "Nothing in it waits for you"
            if why:
                stay[tid] = Stayed(tid, self._title(tid), why)
        return stay

    def _title(self, tid: str) -> str:
        lookup = self._bot._forums.thread_to_project(tid)
        return plain_line(lookup[1].topic, TITLE_CHARS) if lookup else ""

    async def _bring_back(self) -> None:
        """When the list is short: the one that was away longest, and only once the
        one before it is dealt with."""
        store = self._bot._store
        if self.source is None or not snooze.waits_for_short(store, now=time.time()):
            return
        ready = await self.source.ask(lambda world: world.back_when_short())
        # As they are now, because that took a moment.
        since = snooze.waits_for_short(store, now=time.time())
        if found := [tid for tid in ready if tid in since]:
            snooze.come_back(store, min(found, key=since.__getitem__), now=time.time())
            self.source.drop()
            waiting.notify_changed()
