"""What the owner decides about a session from the own app that says nothing in
it: keeping it at hand, and what it is called.

A pin is a mark of the owner's (bot/engine/owner_marks.py) and is only in the
app. It never touches the one pin slot a Discord forum has: the control room
owns that. Nothing is posted, no turn starts, and it does not count as a word of
the owner in the thread, which would end a snooze or a close.

A name is one too, and wins from every title the bot thinks of. The app shows it
at once. Discord follows on the minute (bot/discord/thread_names.py), because it
takes only two name edits per thread in ten minutes and nothing should wait for that.
"""

from __future__ import annotations

import time

from bot import secret_detect
from bot.app_server.inbox import SENT, NotSent, State
from bot.app_server.text import plain_line
from bot.discord.app_later import TAKEN, AppLater
from bot.engine import owner_marks, quiet, waiting

NAME_CHARS = 80
NO_NAME = f"A name is one line of 1 to {NAME_CHARS} characters."
A_KEY = "That looks like a key or a password, so it was not used as a name and nothing was kept of it."


class AppMarks(AppLater):
    """Pins and names, on top of the other taps."""

    async def pin(self, thread_id: str, client_id: str, pinned: bool) -> State:
        self._check(thread_id)
        if (earlier := self._earlier(thread_id, client_id)) is not None:
            return earlier
        at = owner_marks.of(self._bot._store, thread_id).pinned_at if pinned else None
        # One that is pinned already keeps its place.
        self._mark(thread_id, client_id, pinned_at=(at or time.time()) if pinned else None)
        return SENT

    async def rename(self, thread_id: str, client_id: str, name: str) -> State:
        self._check(thread_id)
        if (earlier := self._earlier(thread_id, client_id)) is not None:
            return earlier
        # Before anything is kept, and the refusal does not repeat it.
        if secret_detect.scan(name):
            raise NotSent("bad_request", A_KEY)
        # As the lists would show it, so that Discord gets the same.
        shown = plain_line(name, NAME_CHARS + 1)
        if not shown or len(shown) > NAME_CHARS:
            raise NotSent("bad_request", NO_NAME)
        forums = self._bot._forums
        _, info = forums.thread_to_project(thread_id)
        before = info.topic, info._title_generated
        info.topic, info._title_generated = shown, True
        try:
            forums.save_forum_map(persist=False)
            self._mark(thread_id, client_id, name=shown, name_due=time.time())
        except BaseException:
            info.topic, info._title_generated = before
            forums.save_forum_map(persist=False)
            raise
        waiting.notify_changed()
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
