"""A check that found nothing new changes nothing in any list.

A wake that ends with ``[NOTHING_NEW]`` leaves the session where it was: the same
answer, question, choice, failure or close, at the same moment, in Discord and in the
own app. In doubt it is news. Real wakes, real runner, real chain of command on the
small bot of scripts/_cut_off_world.py, read back with the app server's own model:
only the CLI and Discord are stand-ins.

    python scripts/test_nothing_new.py            # all
    python scripts/test_nothing_new.py closed     # those with "closed" in the name

What must hold is written down in docs/design/watches.md ("Nothing new is not news").
"""

from __future__ import annotations

import _bootstrap  # noqa: F401  -- relaunches under .venv if deps are missing

import asyncio
import sqlite3
import sys
import time
from datetime import datetime, timedelta, timezone
from functools import partial, update_wrapper
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from _cut_off_world import Bot, World, check, run_cases  # noqa: E402

from bot import config  # noqa: E402
from bot.app_server import capture, source  # noqa: E402
from bot.app_server.events import Page  # noqa: E402
from bot.claude.types import Instance, InstanceOrigin, InstanceStatus, InstanceType, RunResult  # noqa: E402
from bot.discord.bot import ClaudeBot  # noqa: E402
from bot.engine import nothing_new, owner_marks, recap, waiting  # noqa: E402
from bot.platform.formatting import collapse_bot_directives, strip_verify_blocks  # noqa: E402
from bot.platform.recording import RecordingMessenger  # noqa: E402
from bot.store import event_log  # noqa: E402

T = "100"
MARK = config.NOTHING_NEW_SENTINEL
DONE = config.TURN_COMPLETE_SENTINEL
QUIET = [["say", f"Build 7 is still going.\n{MARK}"]]
NEWS = [["say", f"Build 7 is done.\n{DONE}"]]
AGAIN = "[BOT_CMD: /wake delay=60]\n~~~wake\nLook again.\n~~~"
CASES: list = []


def case(fn):
    CASES.append(fn)
    return fn


def many(fn, *rows) -> None:
    for name, *row in rows:
        one = update_wrapper(partial(fn, *row), fn)
        one.__name__ = f"{fn.__name__.strip('_')}_{name}"
        CASES.append(one)


# --- The bot, with what a finished turn owes its thread -----------------------

class _Bot(Bot):
    _after_turn = ClaudeBot._after_turn
    _after_quiet_turn = ClaudeBot._after_quiet_turn

    async def _try_apply_tags_after_run(self, channel_id: str) -> None:
        runs = [i for i in self._store.list_instances(all_=True) if i.channel_id == channel_id]
        if last := nothing_new.newest_with_news(runs):
            self.tag = last.status.value

    def _schedule_sleep(self, channel_id: str) -> None:
        self.slept = getattr(self, "slept", 0) + 1


async def wake(w: World, *runs: list, prompt: str = "Look at the build.", early: bool = False) -> Instance:
    """A timer goes off in the thread. Returns the run it made."""
    w.cli(*runs)
    w.go(w.bot._replay_to_thread(T, prompt + config.UNATTENDED_TURN_PROTOCOL, source="wake",
                                 owner_started=early), "wake")
    await w.idle()
    return w.runs()[-1]


async def start(w: World, *said: list, text: str = "Start the build.") -> Instance:
    """The world with the real end of a turn and the event log, after one turn."""
    w.bot.__class__ = _Bot
    w.bot.messenger = RecordingMessenger(w.messenger)
    written(w)
    w.cli(list(said) or [["say", "It is started."]])
    w.say(T, text)
    await w.idle()
    return w.runs()[-1]


def written(w: World) -> None:
    """All that was logged is in the file."""
    event_log.stop()
    event_log.start(w.dir / "events.db")


async def no_usage() -> list:
    return []


def model(w: World):
    written(w)
    w.bot._forums.save_forum_map()
    src = source.Source(
        capture=lambda: None, store=w.store, history_file=w.dir / "history.jsonl",
        events_file=w.dir / "events.db", pictures=None, files=None, usage=no_usage)
    try:
        return src._build(capture.take(store=w.store, runner=w.runner, now=time.time(),
                                       forum_projects=w.bot._forums._forum_projects), [])
    finally:
        src.stop()


def lists(w: World) -> dict:
    """Everything a list shows of the thread, and what can still be tapped there."""
    m = model(w)
    items = waiting.collect(w.store, w.bot._forums._forum_projects)
    page = m.thread(T, Page([], 0, False, False, 0))
    return {
        "row": page["thread"],
        "items": [(i.kind, i.since, i.title) for i in items if i.thread_id == T],
        "next": page["item"], "actions": page["actions"],
        "home": {k: v for k, v in m.home().items()
                 if k in ("waiting", "resting", "snoozed", "outcomes", "families")},
        "asks": T in m._asking,
        "turn": w.bot.info(T).last_turn_at,
        "tag": getattr(w.bot, "tag", None),
        "offer": w.store.get_choice_offer(T),
        "closed": owner_marks.of(w.store, T),
    }


def same(before: dict, after: dict, name: str) -> None:
    for key, was in before.items():
        check(f"{name}: {key} is as it was", after[key] == was, f"\n    {was}\n    {after[key]}")


# --- What stood there stays ---------------------------------------------------

STANDING = {
    "an_answer": [["say", "It is started."]],
    "a_question": [["say", "Which port, 80 or 81?"]],
    "a_choice": [["say", "Keep it or not?\n\n[BOT_CMD: /choices]\n~~~choices\nKeep\nDrop\n~~~"]],
    "a_failure": [["fail", "boom"]],
}


async def _leaves(said: list, w: World) -> None:
    first = await start(w, *said)
    before = lists(w)
    buttons = {mid: rows for mid, rows in w.messenger.buttons.items() if rows}
    for n, run in enumerate((QUIET, [["say", f"{MARK}\n{AGAIN}"]], [["say", DONE]])):
        got = await wake(w, run)
        check("the run is quiet", got.nothing_new and got.id != first.id, got.to_dict())
        timers = w.store.one_shot_wakes(T)
        check("only the one with a new timer has it", len(timers) == (n == 1), timers)
        for timer in timers:  # a wait is a fact of its own, and it is looked at elsewhere
            w.store.delete_schedule(timer.id)
        same(before, lists(w), f"check {n + 1}")
    check("nobody lost a button", {m: w.messenger.buttons[m] for m in buttons} == buttons)
    shown = [w.messenger.shown.get(m, "") for m in w.messenger.order]
    check("its words are there in small print", any(
        t.startswith("-# Checked, nothing new\n-# Build 7 is still going.") for t in shown), shown[-6:])
    check("and no mark is", not any(MARK in t or DONE in t for t in shown), shown)

    got = await wake(w, NEWS)
    after = lists(w)
    check("one with news is news", not got.nothing_new and after["turn"] > before["turn"], after["turn"])
    check("it moves the session", after["row"] != before["row"], after["row"])
    check("and ends the choice", after["offer"] is None, after["offer"])


many(_leaves, *((name, said) for name, said in STANDING.items()))


@case
async def a_closed_session_stays_closed(w: World) -> None:
    run = await start(w)
    await recap.on_close_tap(w.bot.ctx(T, source="callback"), run.id, None)
    before = lists(w)
    check("it is closed", before["row"]["state"] == "closed" and w.messenger.closed == [T], before["row"])
    await wake(w, QUIET)
    same(before, lists(w), "closed")
    check("the thread is put away again", w.messenger.closed == [T, T], w.messenger.closed)
    await wake(w, NEWS)
    after = lists(w)
    check("news brings it back", after["row"]["state"] == "your_turn" and after["items"], after["row"])
    check("and leaves the thread open", w.messenger.closed == [T, T], w.messenger.closed)


@case
async def a_word_of_the_owner_during_a_check(w: World) -> None:
    run = await start(w)
    await recap.on_close_tap(w.bot.ctx(T, source="callback"), run.id, None)
    before = lists(w)
    w.cli([["gate"], ["say", MARK]], [["say", "Here I am."]])
    w.go(w.bot._replay_to_thread(T, "Look.", source="wake"), "wake")
    await w.hanging()
    w.bot.info(T).last_human_at = time.time()
    event_log.record("inbound", T, body="Are you there?", source="user_message", data={"user": "1"})
    w.open_gate()
    await w.idle()
    after = lists(w)
    check("the check was quiet", w.runs()[-1].nothing_new)
    check("what the owner said counts", after["row"] != before["row"]
          and after["row"]["last_activity_at"] > before["row"]["last_activity_at"], after["row"])
    check("and keeps the thread open", w.messenger.closed == [T], w.messenger.closed)


@case
async def a_check_through_a_usage_limit(w: World) -> None:
    """The limit ends the first try. Together with the retry it is one check."""
    await start(w)
    before = lists(w)
    first = await wake(w, [["limit"]])
    check("the first try waits for its retry", bool(first.cooldown_retry_at), first.to_dict())
    w.limit_over()
    first = w.store.get_instance(first.id)
    first.cooldown_retry_at = (datetime.now(timezone.utc) - timedelta(minutes=1)).isoformat()
    w.store.update_instance(first)
    w.cli(QUIET)
    await w.retry_pass()
    last = w.runs()[-1]
    check("the retry is quiet", last.id != first.id and last.nothing_new, last.to_dict())
    check("and so is the try before it", w.store.get_instance(first.id).nothing_new)
    same(before, lists(w), "after the retry")


@case
async def every_event_of_a_check_is_left_out(w: World) -> None:
    await start(w)
    written(w)
    with sqlite3.connect(w.dir / "events.db") as db:
        last = db.execute("select max(id) from events").fetchone()[0]
    run = await wake(w, [["say", f"Nothing yet.\n{MARK}\n{AGAIN}"]])
    written(w)
    with sqlite3.connect(w.dir / "events.db") as db:
        rows = db.execute("select kind, instance_id, source from events where id > ? order by id", (last,)).fetchall()
    loose = [r for r in rows if r[1] != run.id and r[0] != "inbound"]
    check("each carries the run", not loose, rows)
    check("one is the verdict", [r[0] for r in rows].count(nothing_new.EVENT) == 1, rows)


@case
async def discord_that_refuses_the_line_ends_no_timer(w: World) -> None:
    await start(w)
    before, real = lists(w), w.messenger.send_text

    async def refuses(channel_id, text, *a, **kw):
        if "Checked, nothing new" in str(text):
            raise RuntimeError("Discord is down")
        return await real(channel_id, text, *a, **kw)

    w.messenger.send_text = refuses
    got = await wake(w, [["say", f"Nothing yet.\n{MARK}\n{AGAIN}"]])
    timers = w.store.one_shot_wakes(T)
    check("the run is quiet all the same", got.nothing_new, got.to_dict())
    check("and the next look is planned", len(timers) == 1, timers)
    for timer in timers:
        w.store.delete_schedule(timer.id)
    same(before, lists(w), "after it")


# --- The verdict --------------------------------------------------------------

def _verdict(text: str, *, result: dict | None = None, **run) -> bool:
    inst = Instance(id="q-1", name=None, instance_type=InstanceType.QUERY, prompt="p", repo_name="proj",
                    repo_path="/nowhere", status=InstanceStatus.COMPLETED)
    inst.woken = inst.unattended = True
    for key, value in run.items():
        setattr(inst, key, value)
    got = RunResult(result_text=text)
    for key, value in (result or {}).items():
        setattr(got, key, value)
    return nothing_new.verdict(inst, got)


@case
async def what_counts(_w: World) -> None:
    watch = "[BOT_CMD: /watch pid=5]\n~~~watch\nRead it.\n~~~"
    for text in (f"Nothing yet.\n{MARK}", MARK, f"  {MARK}  ", f"x\n{MARK}\n{AGAIN}", f"x\n{MARK}\n\n{watch}\n",
                 f"{AGAIN}\n{MARK}", DONE, f"See https://example.com/?a=1\n{MARK}",
                 f"x\n{MARK}\n[BOT_CMD: /wake delay=60]\n~~~wake\nIs it done? [BOT_CMD: /chain]\n~~~"):
        check(f"quiet: {text!r}", _verdict(text))
    for text in ("", "Nothing new.", f"Nothing yet. {MARK}", f"{MARK}\nBut look at this.", f"`{MARK}`",
                 f"```\n{MARK}\n```", f"Shall I go on?\n{MARK}", f"All good.\n{DONE}",
                 f"~~~wake\n{MARK}\n~~~", f"[BOT_CMD: /image a.png]\n{MARK}",
                 f"{MARK}\n[BOT_CMD: /choices]\n~~~choices\na\nb\n~~~", f"{MARK}\n[BOT_CMD: /chain]\n~~~plan\nx\n~~~",
                 f"{MARK}\n[BOT_CMD: /spawn repo=proj title=\"x\"]\n~~~spawn\nx\n~~~",
                 f"[BOT_CMD: /reply thread=1]\n~~~reply\nx\n~~~\n{MARK}",
                 f"[BOT_CMD: /secret request A reason=\"b\"]\n{MARK}",
                 f"{MARK}\n[BOT_CMD: /watch pid=5 needs=you]\n~~~watch\nx\n~~~"):
        check(f"news: {text!r}", not _verdict(text))
    for name, run in {
        "a message of the owner": {"woken": False}, "started by the owner": {"unattended": False},
        "a failed one": {"status": InstanceStatus.FAILED}, "a stopped one": {"status": InstanceStatus.KILLED},
        "one with an error": {"error": "x"}, "one that asks": {"needs_input": True},
        "one that decided something": {"decided_away": "x"}, "a cut-off one": {"cut_off": "waiting"},
        "a step of a chain": {"origin": InstanceOrigin.BUILD},
    }.items():
        check(f"news: {name}", not _verdict(MARK, **run))
    for name, result in {"an error": {"is_error": True}, "an interruption": {"interrupted": True},
                         "a question": {"needs_input": True},
                         "a lost conversation": {"session_recovery_exhausted": True}}.items():
        check(f"news: {name}", not _verdict(MARK, result=result))
    check("the mark is never shown", collapse_bot_directives(strip_verify_blocks(f"x\n{MARK}")).strip() == "x")


@case
async def started_early_is_news(w: World) -> None:
    await start(w)
    before = lists(w)
    run = await wake(w, QUIET, early=True)
    check("the owner asked for this one", not run.nothing_new and lists(w)["turn"] > before["turn"], run.to_dict())


@case
async def a_message_of_the_owner_is_news(w: World) -> None:
    await start(w)
    run = await start(w, ["say", f"Nothing yet.\n{MARK}"], text="And now?")
    check("whatever it ends with", not run.nothing_new)
    check("and the mark is not shown", not w.messenger.says(MARK))


@case
async def a_failed_check_is_news(w: World) -> None:
    await start(w, *STANDING["a_choice"])
    before = lists(w)
    check("a choice stands", before["offer"] is not None)
    run = await wake(w, [["fail", "boom"]])
    after = lists(w)
    check("it is", run.status == InstanceStatus.FAILED and after["turn"] > before["turn"], after["turn"])
    check("and ends the choice", after["offer"] is None, after["offer"])


@case
async def checks_go_first_when_room_is_made(w: World) -> None:
    now = datetime.now(timezone.utc)
    w.store._max_retained = 5
    for n in range(12):
        run = Instance(id=f"q-{900 + n}", name=None, instance_type=InstanceType.QUERY, prompt="p",
                       repo_name="proj", repo_path="/nowhere", status=InstanceStatus.COMPLETED)
        run.created_at = (now - timedelta(days=3, minutes=-n)).isoformat()
        run.nothing_new = n > 1
        w.store.update_instance(run)
    w.store.archive_old()
    left = {i.id for i in w.runs()}
    check("the two with news are still there", {"q-900", "q-901"} <= left and len(left) == 5, left)


if __name__ == "__main__":
    try:
        sys.exit(run_cases(CASES, sys.argv[1:]))
    finally:
        event_log.stop()
