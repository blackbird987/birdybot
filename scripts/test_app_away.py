"""What the own app still does while Discord can't be reached (docs/design/discord-away.md).

The same scenarios as with Discord there, by the same tests: what a tap does
(``test_app_actions.py``), a choice, a merge, a wait, the settings and a hold
(``test_app_inbox.py``), closing, later, pins and names, schedules. Here every send
fails after it was asked for and every edit says no, as the adapter does while
Discord is away. So each check that passes says the bot's own half is done anyway.
Not one expectation is another one than with Discord there, apart from the few
things in ``NEEDS_DISCORD`` that are refused, in words for the owner.

Run: python scripts/test_app_away.py [name...]
Exit 0 = all pass, exit 1 = failures.
"""

from __future__ import annotations

import _bootstrap  # noqa: F401

import asyncio
import importlib
import inspect
import sys
import time
import traceback
from types import SimpleNamespace

import test_app_inbox as base
from test_app_inbox import T, TMP, check, new_bot, new_id, patched, ran, running, settle

from bot.app_server.inbox import NewProject, NotSent, OldPlace
from bot.discord import reach
from bot.discord.app_inbox import AppInbox
from bot.discord.reach import DiscordAway
from bot.engine import owner_marks
from bot.platform.recording import owed_text

WENT = time.time() - 300
There = base.Messenger


class AwayMessenger(base.Messenger):
    """Keeps what was asked for, and then it did not arrive."""

    async def send_text(self, *args: object, **kw: object) -> str:
        await super().send_text(*args, **kw)
        return owed_text("")    # written down for later, and without an id

    async def edit_text(self, *args: object, **kw: object) -> bool:
        await super().edit_text(*args, **kw)
        return False

    async def close_conversation(self, channel_id: str, **kw: object) -> bool:
        await super().close_conversation(channel_id, **kw)
        return False

    async def strip_button_rows(self, channel_id: str, msg_id: str, prefix: str) -> bool:
        self.stripped.append((channel_id, msg_id, prefix))
        return False


class AwayThread(base.Thread):
    async def send(self, content: str = "", **kw: object) -> None:
        await super().send(content, **kw)
        raise DiscordAway

    async def fetch_message(self, id_: int) -> None:
        raise DiscordAway

    async def edit(self, **kw: object) -> None:
        await super().edit(**kw)
        raise DiscordAway


def away(since: float = WENT) -> SimpleNamespace:
    return SimpleNamespace(there=False, _since=since, _listeners=[], away_secs=lambda: time.time() - since)


# By module, what of it is about sessions and not about Discord itself.
SAME = {
    "test_app_actions": ("held_start", "waits", "next_step", "close", "key", "deploy", "update", "question"),
    "test_app_inbox": ("choice", "action", "snooze", "settings", "discard"),
    "test_app_later": None, "test_app_marks": None, "test_app_schedules": None, "test_app_settings": None,
}


async def refusal(work) -> NotSent | None:  # noqa: ANN001
    try:
        await work
    except NotSent as exc:
        return exc
    return None


async def needs_discord() -> None:
    print("\nWhat needs Discord is refused, and nothing of it stays behind")
    async with running():
        bot = new_bot()
        inbox, inst = AppInbox(bot), ran(bot, branch=None)

        async def never():  # noqa: ANN202
            raise AssertionError("asked for the words")

        before = dict(bot._store._app_sends) if hasattr(bot._store, "_app_sends") else None
        clock = reach.current()._since
        from bot.discord.app_actions import _away_since
        said = _away_since()
        check(said.startswith("Discord can't be reached since ") and said[-3] == ":", "since when", said)
        for what, work in {
            "A new session": inbox.start("harbor", new_id(), never),
            "A new session ": inbox.act(T, new_id(), "branch", inst.id),
            "Adding a project": inbox.add_project(new_id(), NewProject("lantern", root="r")),
            "Reading this far back": inbox.older(T, 10**18),
            "Reading this far back ": inbox.older_at(T, OldPlace(10**18, after=False), None),
        }.items():
            no = await refusal(work)
            check(no is not None and no.code == "unavailable" and no.message.startswith(f"{what.strip()} needs Discord, and {said}."),
                  f"{what.strip()} is refused in words", no and no.message)
        await settle()
        check(not bot._forums.made and not inbox._open and "lantern" not in bot._store.list_repos(), "nothing was made")
        check(before is None or bot._store._app_sends == before, "and no id is used up")
        reach.current()._since = clock - 3 * 86400
        check(len(_away_since().split("since ")[1].split()) == 2, "with the day, when it is longer ago", _away_since())
        reach.current()._since = clock


async def tells_the_app() -> None:
    print("\nThe app is told since when, once it takes a minute")
    async with running():
        inbox = AppInbox(new_bot())
        for secs, told in ((59, False), (61, True)):
            since = time.time() - secs
            reach._now = away(since)
            check(inbox.desk().discord_away_since == (since if told else None), f"after {secs} seconds: {told}", inbox.desk())
        reach._now = None
        check(inbox.desk().discord_away_since is None, "and not when it can be reached")


async def a_close_waits_for_discord() -> None:
    print("\nA close is carried out when Discord is there, and not ticked off before")
    async with running():
        bot = new_bot()
        inst = ran(bot, branch=None)
        bot._ready_event = asyncio.Event()
        bot._ready_event.set()
        bot._store.put_recap(T, {"msg_id": "90", "posted_at": time.time(), "open_items": [], "instance_id": inst.id})
        inbox, one = AppInbox(bot), new_id()
        from bot.app_server.inbox import ToClose
        done = await inbox.close(one, [ToClose(T, inst.id, confirmed=True)])
        check(done.closed == (T,) and owner_marks.of(bot._store, T).closed_at, "closed in the app at once", done)

        def record() -> dict:
            return owner_marks.closings(bot._store)[one]

        with patched(time, time=lambda now=time.time() + 61: now):
            inbox.tick()
            await settle()
            check(record()["left"] == [T] and not bot.posts.closed, "a tick while it is away does nothing in Discord")
            await inbox._carry_out()    # it went away in the middle of the tick
            check(record()["left"] == [T] and bot.posts.closed == [T], "one that did not get through stays on the list", record())
            reach.current().there = True
            bot.posts.close_conversation = There.close_conversation.__get__(bot.posts)
            inbox.tick()
            await settle()
            check(record()["left"] == [] and record()["state"] == "done" and bot.posts.closed == [T, T], "and is closed when it is back", record())
            again = new_id()
            owner_marks.put_closing(bot._store, again, record() | {"left": [T], "state": "doing"})
            bot.posts.close_conversation = AwayMessenger.close_conversation.__get__(bot.posts)
            for _ in range(8):
                await inbox._carry_out()
            check(owner_marks.closings(bot._store)[again]["left"] == [] and len(bot.posts.closed) < 9,
                  "one that Discord refuses again and again is left at that", len(bot.posts.closed))
        reach.current().there = False


async def a_branch_goes_in() -> None:
    """``test_app_inbox.action_for_real`` looks for the outcome in the message with the
    progress. Without Discord there is none, so here it is the next thing said."""
    print("\nA merge and a discard on a real branch of a throwaway repo")
    from bot.claude.runner import ClaudeRunner
    from bot.store import history
    with patched(history, HISTORY_FILE=TMP / "history.jsonl"):
        for action, text in (("merge", "two\n"), ("discard", "one\n")):
            async with running():
                bot = new_bot()
                repo = base.built(bot)
                bot._runner = ClaudeRunner()
                inst = base.held(bot)
                check((await AppInbox(bot).act(T, new_id(), action, inst.id))[1] == T, f"{action}: taken")
                await settle()
                check((repo / "a.txt").read_text() == text and not inst.branch, "done in the repo")
                check(action[1:-1] in bot.posts.sent[-1][1] and not bot.posts.edited, "its outcome is told", (bot.posts.sent, bot.posts.edited))


async def main() -> None:
    import logging
    handler = logging.Handler(logging.DEBUG)
    handler.emit = lambda r: base.SEEN.append(logging.Formatter().format(r))  # type: ignore[method-assign]
    logging.getLogger("bot").addHandler(handler)
    logging.getLogger("bot").setLevel(logging.DEBUG)
    wanted = set(sys.argv[1:])
    own = [tells_the_app, needs_discord, a_close_waits_for_discord, a_branch_goes_in]
    base.Messenger, base.Thread = AwayMessenger, AwayThread
    todo = [(f.__name__, f) for f in own]
    for module, names in SAME.items():
        loaded = importlib.import_module(module)
        every = {n.removeprefix("test_"): f for n, f in vars(loaded).items()
                 if n.startswith("test_") and inspect.iscoroutinefunction(f) and f.__module__ == module}
        todo += [(f"{module}.{n}", every[n]) for n in (names or every)]
    for name, test in todo:
        if wanted and not any(w in name for w in wanted):
            continue
        reach._now = away()
        print(f"\n=== {name}")
        try:
            await test()
        except Exception:
            traceback.print_exc()
            check(False, f"{name} ran to its end")
    fails = {id(f): f for f in (base.FAILS, *(getattr(importlib.import_module(m), "FAILS", []) for m in SAME))}
    count = sum(len(f) for f in fails.values())
    print("\n" + (f"FAILED: {count}" if count else "All checks passed."))
    for f in fails.values():
        for line in f:
            print("  -", line)
    import shutil
    shutil.rmtree(TMP, ignore_errors=True)
    sys.exit(bool(count))


if __name__ == "__main__":
    asyncio.run(main())
