"""What the owner decides about a session from the own app that says nothing in
it: keeping it at hand.

A pin is a mark of the owner's (bot/engine/owner_marks.py) and is only in the
app. It never touches the one pin slot a Discord forum has: the control room
owns that. Nothing is posted, no turn starts, and it does not count as a word of
the owner in the thread, which would end a snooze or a close.
"""

from __future__ import annotations

import time

from bot.app_server.inbox import SENT, NotSent, State
from bot.discord.app_later import TAKEN, AppLater
from bot.engine import owner_marks, quiet


class AppMarks(AppLater):
    """Pins, on top of the other taps."""

    async def pin(self, thread_id: str, client_id: str, pinned: bool) -> State:
        self._check(thread_id)
        if (earlier := self._earlier(thread_id, client_id)) is not None:
            return earlier
        at = owner_marks.of(self._bot._store, thread_id).pinned_at if pinned else None
        # One that is pinned already keeps its place.
        self._mark(thread_id, client_id, pinned_at=(at or time.time()) if pinned else None)
        return SENT

    def _mark(self, thread_id: str, client_id: str, **marks: float | str | None) -> None:
        """Store them and the tap in one save. Nothing is awaited in here."""
        if client_id in self._open:
            raise NotSent("bad_request", TAKEN)
        store = self._bot._store
        quiet.note_owner_seen(store)
        now = owner_marks.of(store, thread_id)
        before = {name: getattr(now, name) for name in marks}
        owner_marks.put(store, thread_id, persist=False, **marks)
        try:
            store.put_app_send(client_id, thread_id, [])
        except BaseException:
            owner_marks.put(store, thread_id, persist=False, **before)
            store.drop_app_send(client_id)
            raise
