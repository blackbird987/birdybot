"""A stop, a kill or a crash of the bot in the middle of somebody's turn.

Plays whole lives of a bot (scripts/_cut_off_world.py): a turn at work, the end of
the process, what is left on disk, the next start and what runs then. Chains have
their own file, scripts/test_cut_off_chains.py.

    python scripts/test_cut_off.py            # all
    python scripts/test_cut_off.py guest      # those with "guest" in the name

What must hold is written down in docs/design/drain-queue.md.
"""

from __future__ import annotations

import _bootstrap  # noqa: F401  -- relaunches under .venv if deps are missing

import asyncio
import os
import signal
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from _cut_off_world import World, check, git, run_cases  # noqa: E402

from bot import config, replay_queue  # noqa: E402
from bot.app_server import capture  # noqa: E402
from bot.claude import cgroups  # noqa: E402
from bot.claude.runner import accounts, core as runner_core  # noqa: E402
from bot.claude.types import (  # noqa: E402
    CUT_OFF_TWICE_MESSAGE, INTERRUPTED_MESSAGE, InstanceOrigin, InstanceStatus,
)
from bot.discord import taps  # noqa: E402
from bot.engine import cut_off  # noqa: E402

D = InstanceOrigin.DIRECT
FAILED, COMPLETED = InstanceStatus.FAILED, InstanceStatus.COMPLETED

CASES: list = []


def case(fn):
    CASES.append(fn)
    return fn


WORK = [["text", "I look at it."], ["write", "half.txt", "half done\n"], ["hang"]]
DONE = [["say", "Finished."]]


def carried_on(w: World, first: int = 0) -> tuple[dict, dict]:
    """The CLI run that was cut off and the one after it."""
    rows = w.journal()
    return rows[first], rows[first + 1]


# --- A direct turn ----------------------------------------------------------

@case
async def direct_turn_ended_by_the_bot_itself(w: World) -> None:
    """The bot waits, then ends what is left with kill_all."""
    w.cli(WORK, DONE)
    w.say("100", "do the thing")
    await w.hanging()
    await w.stop()
    [run] = w.runs()
    check("it is written down as cut off", run.cut_off == "waiting" and run.status == FAILED,
          (run.cut_off, run.status))
    check("with the reason", run.error == INTERRUPTED_MESSAGE, run.error)
    check("the card says that it goes on", w.messenger.says(cut_off.GOES_ON_TEXT), w.messenger.shown)
    check("and nothing in the thread calls it a failure",
          not w.messenger.says("❌") and not w.messenger.says("Exit code"), w.messenger.shown)
    check("the dying bot starts nothing", len(w.journal()) == 1)

    w.boot()
    check("its new thread now has its session", w.bot.info("100").session_id == run.session_id)
    [entry] = w.queue()
    check("one entry for its own thread", (entry["channel_id"], entry["continues"], entry["lane"]) == (
        "100", run.id, "drain"), entry)
    check("a message and not a button", entry["type"] == "text")

    await w.release_all()
    old, new = carried_on(w)
    check("the same session goes on", new["resume"] == run.session_id, new["resume"])
    check("it is told to carry on", "Carry on where it stopped" in new["prompt"], new["prompt"])
    check("and to look at its last command first",
          "Look at what your last command did before you run it again" in new["prompt"])
    check("the message itself is not sent twice", "do the thing" not in new["prompt"], new["prompt"])
    check("its file is still there", (w.repo / "half.txt").read_text() == "half done\n")
    runs = w.runs()
    check("two runs in all", [r.cut_off for r in runs] == ["went_on", ""], [r.cut_off for r in runs])
    check("the second one is finished", runs[1].status == COMPLETED and runs[1].continues == run.id)
    check("the answer is in the thread", w.messenger.says("Finished."))
    w.boot()
    check("the next start has nothing left to do", not w.queue())


@case
async def direct_turn_ended_before_the_signal(w: World) -> None:
    """systemd ends the session first and tells the bot a moment later."""
    w.cli(WORK, DONE)
    w.say("100", "do the thing")
    await w.hanging()
    w.cli_dies()
    await asyncio.sleep(0.1)
    await w.restart()
    check("cut off all the same", w.runs()[0].cut_off == "waiting", w.runs()[0].error)
    await w.release_all()
    check("and it goes on", carried_on(w)[1]["resume"] == w.runs()[0].session_id)


@case
async def turn_that_dies_by_itself_is_a_failure(w: World) -> None:
    """The same exit code with no stop near it."""
    w.cli(WORK)
    task = w.say("100", "do the thing")
    await w.hanging()
    w.cli_dies()
    await task
    [run] = w.runs()
    check("an ordinary failure", run.cut_off == "" and run.status == FAILED and "143" in run.error,
          (run.cut_off, run.error))
    check("a failed first turn does not bind its session", w.bot.info("100").session_id is None)
    await w.restart()
    check("nothing goes on", not w.queue() and w.runs()[0].cut_off == "")
    check("and still no session on the thread", w.bot.info("100").session_id is None)


@case
async def turn_that_is_finished_before_the_stop(w: World) -> None:
    w.cli(DONE)
    await w.say("100", "do the thing")
    await w.restart()
    check("nothing is saved for a finished turn", not w.queue() and w.runs()[0].status == COMPLETED)


@case
async def cut_off_before_the_first_word(w: World) -> None:
    """No session yet, so there is nothing to carry on: the message itself, again."""
    w.cli([["mute"]], DONE)
    w.say("100", "do the thing")
    await w.hanging()
    await w.restart()
    [entry] = w.queue()
    check("the original message is what waits", entry["prompt"] == "do the thing", entry)
    check("no session is bound", w.bot.info("100").session_id is None)
    await w.release_all()
    old, new = carried_on(w)
    check("it runs as it was sent", new["prompt"].endswith("do the thing") and new["resume"] is None, new)
    check("and is not told that it was cut off", "cut off" not in new["prompt"])


@case
async def waiting_for_a_slot(w: World) -> None:
    """The stop comes while the run has not even started."""
    w.runner._semaphore = asyncio.Semaphore(1)
    w.cli(WORK, DONE, DONE)
    w.say("100", "first")
    await w.hanging()
    w.say("101", "second")
    await asyncio.sleep(0.2)
    check("only one is at work", len(w.journal()) == 1)
    await w.restart()
    check("both are saved", {e["channel_id"]: e["prompt"][:6] for e in w.queue()}["101"] == "second"
          and len(w.queue()) == 2, w.queue())
    await w.release_all()
    prompts = [r["prompt"] for r in w.journal()]
    check("the waiting one gets its message after all", sum(p.endswith("second") for p in prompts) == 1,
          prompts)
    check("and never ran in the dying bot", len(prompts) == 3, len(prompts))


waiting_for_a_slot.threads = {"100": None, "101": None}


@case
async def binding_is_never_replaced(w: World) -> None:
    """The thread went on in another conversation than the run that was cut off."""
    w.cli(WORK, [["say", "ok"]], DONE)
    w.say("100", "do the thing")
    await w.hanging()
    await w.stop()
    other = "11111111-2222-4333-8444-555555555555"
    w.store.get_platform_state("discord")["forum_projects"]["proj"]["threads"]["100"]["session_id"] = other
    w.store.save()
    w.boot()
    check("the thread keeps its own session", w.bot.info("100").session_id == other)
    [entry] = w.queue()
    check("the message goes along, that conversation does not know it",
          entry["prompt"].endswith("do the thing") and "Carry on" in entry["prompt"], entry["prompt"])
    check("no other session in the entry", not entry.get("session_id"))


@case
async def newer_message_goes_with_it(w: World) -> None:
    """Sent while the bot was already on its way out."""
    w.cli(WORK, DONE)
    w.say("100", "do the thing")
    await w.hanging()
    w.runner.hold_new_work()
    ctx = w.bot.ctx("100")
    w.runner.queue_for_replay({
        "type": "text", "platform": "discord", "channel_id": "100", "prompt": "and also this",
        "repo_name": "proj", "user_id": ctx.user_id, "user_name": ctx.user_name, "is_owner": True,
        "source": "user_message"})
    await w.restart()
    [entry] = w.queue()
    check("one entry for both", "and also this" in entry["prompt"] and "Carry on" in entry["prompt"], entry)
    await w.release_all()
    check("one turn for both", len(w.journal()) == 2 and "and also this" in w.journal()[1]["prompt"])
    check("in the same session", w.journal()[1]["resume"] == w.journal()[0]["session"])


@case
async def newer_message_runs_alone_when_retry_came_first(w: World) -> None:
    w.cli(WORK, DONE, DONE)
    w.say("100", "do the thing")
    await w.hanging()
    w.runner.queue_for_replay({
        "type": "text", "platform": "discord", "channel_id": "100", "prompt": "and also this",
        "repo_name": "proj", "user_id": "u1", "user_name": "someone", "is_owner": True,
        "source": "user_message"})
    await w.restart()
    await w.tap("100", "retry", w.runs()[0].id)
    await w.release_all()
    last = w.journal()[-1]["prompt"]
    check("the message still runs", len(w.journal()) == 3 and "and also this" in last, last)
    check("and is not told to carry on again",
          "Carry on where it stopped" not in last and config.CUT_OFF_NEW_MESSAGE not in last, last)


@case
async def message_of_somebody_else_stays_apart(w: World) -> None:
    w.cli(WORK, DONE, DONE)
    w.say("100", "do the thing")
    await w.hanging()
    w.runner.queue_for_replay({
        "type": "text", "platform": "discord", "channel_id": "100", "prompt": "a guest asks",
        "repo_name": "proj", "user_id": "u2", "user_name": "guest", "is_owner": False,
        "source": "user_message"})
    await w.restart()
    check("two entries, each with its own rights",
          sorted((e["is_owner"], "a guest asks" in e["prompt"]) for e in w.queue())
          == [(False, True), (True, False)], w.queue())


@case
async def second_cut_ends_it(w: World) -> None:
    """A session that takes the bot down must not be able to do that for ever."""
    w.cli(WORK, WORK, DONE)
    w.say("100", "do the thing")
    await w.hanging()
    await w.restart()
    await w.release_one()
    await w.hanging(2)
    await w.stop()
    second = w.runs()[-1]
    check("the second time it stays failed", second.cut_off == "stopped" and second.continues == w.runs()[0].id,
          (second.cut_off, second.continues))
    check("with the reason", second.error == CUT_OFF_TWICE_MESSAGE, second.error)
    check("which the thread shows", w.messenger.says(CUT_OFF_TWICE_MESSAGE), w.messenger.shown)
    w.boot()
    check("nothing waits any more", not w.queue(), w.queue())
    w.cli()
    await w.say("100", "go on then")
    check("but a person can go on in the same session", w.journal()[-1]["resume"] == w.runs()[0].session_id)


@case
async def second_cut_before_it_began(w: World) -> None:
    """The run that carries on is cut off before it says a word. Still the second time."""
    w.cli(WORK, [["mute"]])
    w.say("100", "do the thing")
    await w.hanging()
    await w.restart()
    await w.release_one()
    await w.hanging(2)
    await w.restart()
    check("it ends there", not w.queue() and w.runs()[-1].cut_off == "stopped", w.queue())


@case
async def new_work_after_a_cut_starts_fresh(w: World) -> None:
    """At most once in a row, not once in a thread's life."""
    w.cli(WORK, DONE, WORK, DONE)
    w.say("100", "one")
    await w.hanging()
    await w.restart()
    await w.release_all()
    w.say("100", "two")
    await w.hanging(2)
    await w.restart()
    check("the next piece of work goes on too", len(w.queue()) == 1 and w.runs()[-1].cut_off == "waiting")


@case
async def crash(w: World) -> None:
    """No signal, no goodbye. mark_orphans finds what was at work."""
    w.cli(WORK, DONE)
    w.say("100", "do the thing")
    await w.hanging()
    w.store.save()  # the 60 second save
    await w.crash()
    orphans = w.boot()
    check("found at the start", [o.cut_off for o in orphans] == ["waiting"], orphans)
    check("with its session", orphans[0].session_id == w.journal()[0]["session"])
    check("which its new thread gets", w.bot.info("100").session_id == orphans[0].session_id)
    await w.release_all()
    check("and it goes on", carried_on(w)[1]["resume"] == orphans[0].session_id)


@case
async def crash_right_after_the_start(w: World) -> None:
    """The plan was made and the bot dies before anything ran."""
    w.cli(WORK, DONE)
    w.say("100", "do the thing")
    await w.hanging()
    await w.restart()
    before = w.queue()
    await w.crash()
    w.boot()
    check("the entry is there once", w.queue() == before and len(before) == 1, w.queue())
    await w.release_all()
    check("and runs once", len(w.journal()) == 2)


@case
async def crash_between_the_queue_and_the_store(w: World) -> None:
    """The entry was written and the store was not."""
    w.cli(WORK, DONE)
    w.say("100", "do the thing")
    await w.hanging()
    await w.stop()
    state = (w.dir / "state.json").read_bytes()
    w.boot()
    (w.dir / "state.json").write_bytes(state)
    w.boot()
    check("the entry is there once", len(w.queue()) == 1, w.queue())
    await w.release_all()
    check("in its own session, which the entry names too", len(w.journal()) == 2
          and w.journal()[1]["resume"] == w.journal()[0]["session"])


@case
async def typed_first_after_the_start(w: World) -> None:
    """Somebody presses Retry before the turn of the entry comes."""
    w.cli(WORK, DONE, DONE)
    w.say("100", "do the thing")
    await w.hanging()
    await w.restart()
    await w.tap("100", "retry", w.runs()[0].id)
    check("the retry took it over", w.runs()[0].cut_off == "went_on", w.runs()[0].cut_off)
    await w.release_all()
    check("so it does not run a second time", len(w.journal()) == 2, len(w.journal()))


@case
async def cancelled_while_it_waits(w: World) -> None:
    """The weekly brake holds it and the owner taps Cancel."""
    w.cli(WORK)
    w.say("100", "do the thing")
    await w.hanging()
    await w.restart()
    [entry] = w.queue()
    tap = taps.held_start(w.bot, "usage_cancel", entry["qid"])
    [run] = w.runs()
    check("the tap is taken", tap.done and not w.queue(), tap)
    check("the run waits for nothing any more", run.cut_off == "stopped", run.cut_off)
    check("and says why", run.error == cut_off.CANCELLED_TEXT, run.error)
    await w.restart()
    check("the next start does not bring it back", not w.queue(), w.queue())


@case
async def error_on_the_way_to_the_start(w: World) -> None:
    w.cli(WORK)
    w.say("100", "do the thing")
    await w.hanging()
    await w.restart()

    async def broken(*_a, **_kw):
        raise RuntimeError("stand-in")
    w.bot._replay_to_thread = broken
    await w.release_all()
    check("nothing carries it on, so it is a failure to look at",
          w.runs()[0].cut_off == "stopped" and not w.queue(), w.runs()[0].cut_off)


@case
async def too_long_ago(w: World) -> None:
    w.cli(WORK)
    w.say("100", "do the thing")
    await w.hanging()
    await w.stop()
    old = w.runs()[0]
    old.created_at = (datetime.now(timezone.utc) - timedelta(hours=49)).isoformat()
    w.store.update_instance(old, critical=True)
    w.boot()
    check("after two days it does not start by itself", not w.queue())
    check("and says so", [i.id for i in w.ended] == [old.id] and w.runs()[0].cut_off == "stopped")


@case
async def thread_is_gone(w: World) -> None:
    w.cli(WORK)
    w.say("100", "do the thing")
    await w.hanging()
    await w.stop()
    w.store.get_platform_state("discord")["forum_projects"]["proj"]["threads"].clear()
    w.store.save()
    w.boot()
    check("nothing to go on in", not w.queue() and w.runs()[0].cut_off == "stopped")


# --- Other endings in the same moment ---------------------------------------

@case
async def kill_and_stop_together(w: World) -> None:
    """A Kill by the owner stays a Kill, before and after the signal."""
    w.cli(WORK, WORK)
    w.say("100", "one")
    w.say("101", "two")
    await w.hanging(2)
    first, second = (next(r for r in w.runs() if r.channel_id == t) for t in ("100", "101"))
    asyncio.create_task(w.runner.kill_and_wait(first.id, reason="kill"))
    await asyncio.sleep(0)
    w.runner.hold_new_work()
    await w.runner.kill_and_wait(second.id, reason="kill")
    await w.restart()
    states = {r.channel_id: (r.status, r.cut_off) for r in w.runs()}
    check("both are killed and nothing else", all(s == (InstanceStatus.KILLED, "") for s in states.values()),
          states)
    check("neither goes on", not w.queue())


kill_and_stop_together.threads = {"100": None, "101": None}


@case
async def steer_and_stop_together(w: World) -> None:
    w.cli(WORK)
    w.say("100", "one")
    await w.hanging()
    asyncio.create_task(w.runner.kill_and_wait(w.runs()[0].id, reason="steer"))
    await asyncio.sleep(0)
    await w.restart()
    check("a steered turn does not carry on by itself", w.runs()[0].cut_off == "" and not w.queue(),
          w.runs()[0].cut_off)


@case
async def kill_while_it_waits_for_the_signal(w: World) -> None:
    """The run died, nobody knows why yet, and the owner taps Kill."""
    runner_core.STOP_SIGNAL_GRACE_SECS = 3
    w.cli(WORK, DONE)
    w.say("100", "one")
    await w.hanging()
    run = w.runs()[0]
    w.cli_dies()
    for _ in range(200):
        if run.id in w.runner._awaiting_stop:
            break
        await asyncio.sleep(0.01)
    check("it waits a moment for a stop", run.id in w.runner._awaiting_stop)
    await w.runner.kill_and_wait(run.id, reason="kill")
    await w._tasks_end()
    check("the Kill is honoured", w.runs()[0].status == InstanceStatus.KILLED, w.runs()[0].status)
    check("and nothing was started again", len(w.journal()) == 1)


async def _killed_for_memory(w: World) -> None:
    """The system ends the run for memory, and the bot stops right after."""
    async def scoped() -> bool:
        return True

    async def evidence(_unit):
        return "oom-kill"

    async def no_adopt(*_a, **_kw):
        return None
    real = (cgroups.wrap_command, cgroups.oom_kill_evidence, cgroups.ensure_scope_support)
    cgroups.wrap_command = lambda cmd, *a, **kw: ["env", *cmd]  # not the same, so "scoped"
    cgroups.oom_kill_evidence = evidence
    cgroups.ensure_scope_support = scoped
    w.runner._adopt_session_scope = no_adopt
    try:
        w.cli(WORK, DONE)
        w.say("100", "one")
        await w.hanging()
        w.cli_dies(signal.SIGKILL)
        await w.stop()
    finally:
        cgroups.wrap_command, cgroups.oom_kill_evidence, cgroups.ensure_scope_support = real
    check("nothing is started in the dying bot", len(w.journal()) == 1, len(w.journal()))


@case
async def out_of_memory_wins(w: World) -> None:
    """A memory kill keeps its own wording, also in a bot that is stopping."""
    real = config.OOM_KILL_RESUME_RETRIES
    config.OOM_KILL_RESUME_RETRIES = 0
    try:
        await _killed_for_memory(w)
    finally:
        config.OOM_KILL_RESUME_RETRIES = real
    [run] = w.runs()
    check("no interruption", "out-of-memory protection" in (run.error or "") and run.cut_off == "",
          (run.error, run.cut_off))


@case
async def out_of_memory_retry_waits_for_the_start(w: World) -> None:
    """A memory kill is tried once more. That try is what the stop cuts off."""
    await _killed_for_memory(w)
    await w.restart()
    check("it is saved to go on", len(w.queue()) == 1, w.runs()[0].error)
    await w.release_all()
    check("and does so once", len(w.journal()) == 2 and w.runs()[-1].status == COMPLETED)


@case
async def two_accounts_no_second_spawn(w: World) -> None:
    """No turns and only an exit code is what a broken account looks like."""
    w.cli([["mute"]], DONE, DONE)
    w.say("100", "do the thing")
    await w.hanging()
    w.cli_dies()
    await w.stop()
    check("no second try on the other account", len(w.journal()) == 1, [r["account"] for r in w.journal()])
    check("cut off", w.runs()[0].cut_off == "waiting", w.runs()[0].error)
    check("no account is set aside", not w.runner._account_cooldowns and not w.runner._auth_cooldowns)
    check("and none is marked as broken", all(accounts.unusable_reason(a) is None for a in w.accounts))


two_accounts_no_second_spawn.accounts = 2


@case
async def no_attempt_starts_once_the_stop_is_certain(w: World) -> None:
    """A run that sleeps 30 seconds before its next try does not make that try."""
    w.cli([["fail", "API Error: 529 overloaded_error"]], DONE)
    asleep = asyncio.Event()
    real = w.runner.sleep_unless_stopping

    async def sleep(secs):
        asleep.set()
        await real(secs)
    w.runner.sleep_unless_stopping = sleep
    w.say("100", "do the thing")
    await asyncio.wait_for(asleep.wait(), 10)
    began = asyncio.get_running_loop().time()
    await w.stop(wait=5)
    check("the sleep ends with the stop", asyncio.get_running_loop().time() - began < 3)
    check("no second try", len(w.journal()) == 1, len(w.journal()))
    check("it is saved to go on", w.runs()[0].cut_off == "waiting", w.runs()[0].error)


# --- A reboot that waits is no stop -----------------------------------------

@case
async def drain_that_waits(w: World) -> None:
    """Running work finishes in it, and what dies in it is handled as always."""
    w.cli([["text", "one"], ["hang"]], [["text", "two"], ["hang"]])
    one, two = w.say("100", "one"), w.say("101", "two")
    await w.hanging(2)
    w.runner._draining = True  # what request_reboot does to a busy bot
    check("draining is not stopping", w.runner.is_draining and not w.runner.is_stopping)
    first = next(r for r in w.runs() if r.channel_id == "100")
    os.kill(w.runner._processes[first.id].pid, signal.SIGTERM)
    await one
    check("a run that dies in it is a plain failure", w.runs()[0].cut_off == ""
          and "143" in w.runs()[0].error, w.runs()[0].error)
    w.runner.clear_reboots()
    check("a cancelled reboot leaves nothing behind", not w.runner.is_draining and not w.runner.is_stopping)
    check("the other one still works", not two.done())


drain_that_waits.threads = {"100": None, "101": None}


# --- A reboot that waits, and the end of that wait ---------------------------

@case
async def typed_while_a_reboot_waits(w: World) -> None:
    """The owner gets an answer, and the reboot does not come any later for it."""
    w.cli(WORK, DONE, WORK, DONE, DONE)
    w.say("100", "a long job")
    await w.hanging()
    began = asyncio.get_running_loop().time()
    over = w.reboot_waits(1.5)
    await w.say("101", "and this?")
    check("a typed message is answered", w.runs()[-1].status == COMPLETED
          and w.messenger.says("Finished."), (w.runs()[-1].error, w.messenger.shown))
    check("nothing is queued for it", not w.queue(), w.queue())
    w.say("101", "and one more")
    await w.hanging(2)
    held = len(w.runs())
    await w.say("102", "look again", source="wake")
    check("a wake is held", len(w.journal()) == 3 and len(w.runs()) == held, len(w.journal()))
    check("nothing is stopped yet", not over.is_set() and not w.runner.is_stopping)
    await asyncio.wait_for(over.wait(), 15)
    took = asyncio.get_running_loop().time() - began
    check("the limit did not move", took < 1.5 + 5, took)
    await w.stop()
    cut = {r.channel_id: r.cut_off for r in w.runs() if r.cut_off}
    check("both runs were cut off, not failed", cut == {"100": "waiting", "101": "waiting"}, cut)
    check("nobody is told that something failed", not w.messenger.says("Exit code"), w.messenger.shown)
    w.boot()
    await w.release_all()
    check("and both go on without a word from the owner",
          sorted(r.channel_id for r in w.runs() if r.continues and r.status == COMPLETED)
          == ["100", "101"], [(r.channel_id, r.status, r.error) for r in w.runs()])


typed_while_a_reboot_waits.threads = {"100": None, "101": None, "102": None}


async def _planned_reboot(w: World) -> None:
    """The wait runs out, app.py stops and the next bot starts."""
    await asyncio.wait_for(w.reboot_waits(0.1).wait(), 15)
    await w.stop()
    w.boot()


@case
async def planned_reboots_do_not_use_it_up(w: World) -> None:
    """At most once in a row is for a bot that goes down, not for its own restarts."""
    w.cli(WORK, WORK, WORK, DONE)
    w.say("100", "do the thing")
    await w.hanging()
    for count in (2, 3):
        await _planned_reboot(w)
        check(f"it waits to go on, time {count - 1}", len(w.queue()) == 1
              and w.runs()[-1].cut_off == "waiting", (w.queue(), w.runs()[-1].error))
        await w.release_one()
        await w.hanging(count)
    await _planned_reboot(w)
    await w.release_all()
    check("and it gets to its end", w.runs()[-1].status == COMPLETED, w.runs()[-1].error)
    check("in one conversation", len({j["session"] for j in w.journal()}) == 1)


@case
async def crash_then_planned_then_crash(w: World) -> None:
    """A planned restart in between does not wipe out what the crashes counted."""
    w.cli(WORK, WORK, WORK)
    w.say("100", "do the thing")
    await w.hanging()
    w.store.save()
    await w.crash()
    w.boot()
    await w.release_one()
    await w.hanging(2)
    await _planned_reboot(w)
    check("after a crash a planned restart does not end it", len(w.queue()) == 1, w.runs()[-1].error)
    await w.release_one()
    await w.hanging(3)
    w.store.save()
    await w.crash()
    w.boot()
    check("the second crash does", not w.queue() and w.runs()[-1].cut_off == "stopped",
          (w.queue(), w.runs()[-1].cut_off))


@case
async def run_in_a_drain_may_still_recover(w: World) -> None:
    """The session file is gone: the runner starts a fresh one, drain or not."""
    lost = "11111111-2222-4333-8444-555555555555"
    w.bot.info("100").session_id = lost
    w.cli(DONE, DONE, DONE)
    real = w.runner._spawn_and_stream

    async def spawn(*a, **kw):
        w.runner._draining = True
        return await real(*a, **kw)
    w.runner._spawn_and_stream = spawn
    await w.say("100", "do the thing")
    check("it was tried again", len(w.journal()) >= 2, len(w.journal()))
    check("and finished", w.runs()[-1].status == COMPLETED, w.runs()[-1].error)


# --- Who it was for ---------------------------------------------------------

@case
async def guest_turn(w: World) -> None:
    """A guest's turn goes on with a guest's rights and in their sandbox."""
    w.cli(WORK, DONE)
    seen = []

    def spy(runner) -> None:
        real = runner.run

        async def run(instance, *a, **kw):
            seen.append((instance.is_owner_session, instance.guest_confined, instance.mode,
                         instance.vault_eligible, instance.bash_policy))
            return await real(instance, *a, **kw)
        runner.run = run
        # The stand-in CLI is no guest: what counts is that it is asked for.

        async def no_sandbox(*_a, **_kw):
            return None
        runner._sandbox_prepare = no_sandbox
    spy(w.runner)
    w.say("100", "a guest asks", owner=False, user="guest")
    await w.hanging()
    await w.restart()
    [entry] = w.queue()
    check("the entry says it was a guest", entry["is_owner"] is False and entry["user_id"] == "guest", entry)
    spy(w.bot._runner)
    await w.release_all()
    check("it goes on", len(w.journal()) == 2 and w.runs()[-1].status == COMPLETED, w.runs()[-1].error)
    check("no owner, confined, no keys, the same mode", len(seen) == 2 and seen[0] == seen[1]
          and seen[1][:2] == (False, True) and not seen[1][3], seen)


@case
async def unattended_turn_keeps_its_source(w: World) -> None:
    """Nobody waits for a wake. The weekly brake must still see that."""
    w.cli(WORK, DONE)
    w.say("100", "[wake] look again", source="wake")
    await w.hanging()
    await w.restart()
    [entry] = w.queue()
    check("the entry runs as a wake", replay_queue.replay_source(entry) == "wake", entry)
    await w.release_all()
    check("and so does the run", w.runs()[-1].unattended, w.runs()[-1].unattended)


@case
async def typed_turn_is_not_unattended(w: World) -> None:
    w.cli(WORK, DONE)
    w.say("100", "do it")
    await w.hanging()
    await w.restart()
    check("typed, so it goes as a replay", replay_queue.replay_source(w.queue()[0]) == "replay", w.queue())
    await w.release_all()
    check("the brake does not hold it", not w.runs()[-1].unattended)


@case
async def spawned_child(w: World) -> None:
    """The first turn of a child, and what its parent is told in the meantime."""
    from bot.discord import orchestrator
    info = w.bot.info("101")
    info.parent_thread_id, info.spawn_depth = "100", 1
    w.bot._forums.save_forum_map()
    w.cli(WORK, DONE)
    w.say("101", "the brief", source="spawn_dispatch")
    await w.hanging()
    await w.stop()
    [run] = w.runs()
    w.boot()
    child = orchestrator._recorded_child_state(w.bot, "101")
    check("its parent sees it as at work", child.state == "running", child)
    check("and not as missing", orchestrator._child_is_live(w.bot, child))
    check("its session is on its thread", w.bot.info("101").session_id == run.session_id)
    check("still as a dispatched child", replay_queue.replay_source(w.queue()[0]) == "spawn_dispatch")
    await w.release_all()
    check("it goes on in its own session", w.journal()[1]["resume"] == run.session_id)


spawned_child.threads = {"100": None, "101": None}


@case
async def spawned_child_that_had_not_begun(w: World) -> None:
    w.cli([["mute"]], DONE)
    w.say("101", "the brief", source="spawn_dispatch")
    await w.hanging()
    await w.restart()
    await w.release_all()
    check("it gets its brief again", w.journal()[1]["prompt"].endswith("the brief"), w.journal()[1]["prompt"][-80:])


spawned_child_that_had_not_begun.threads = {"100": None, "101": None}


@case
async def helper_runs_do_not_go_on(w: World) -> None:
    """A summary nobody waits for any more is no work to pick up."""
    w.cli(DONE, WORK)
    await w.say("100", "do it")
    w.tap("100", "tldr", w.runs()[0].id)
    await w.hanging()
    await w.restart()
    [tldr] = w.runs(InstanceOrigin.TLDR)
    check("a cut-off TL;DR ends there", tldr.cut_off == "stopped" and not w.queue(), (tldr.cut_off, w.queue()))
    check("and does not say that it goes on", not w.messenger.says(cut_off.GOES_ON_TEXT))
    for origin in (InstanceOrigin.RECAP, InstanceOrigin.JUDGE, InstanceOrigin.PEER_ANSWER,
                   InstanceOrigin.PEER_DELIVERY, InstanceOrigin.STEPBACK, InstanceOrigin.PROMPT_REVIEW):
        inst = SimpleNamespace(origin=origin, continues=None, instance_type=None, cut_off="",
                               crash_cut=False)
        type(tldr).mark_cut_off(inst)
        check(f"nor does {origin.value}", inst.cut_off == "stopped", inst.cut_off)


# --- A step outside a chain -------------------------------------------------

async def _build_cut_off(w: World, *, more: list | None = None) -> str:
    """A Build tap that is cut off with a commit and an uncommitted file. Its worktree."""
    w.cli(DONE, more or [["text", "I build."], ["write", "done.txt", "a\n"], ["commit", "first half"],
                         ["write", "half.txt", "b\n"], ["hang"]])
    await w.say("100", "make a plan")
    w.tap("100", "build", w.runs()[0].id)
    await w.hanging()
    return w.journal()[-1]["cwd"]


@case
async def build_button(w: World) -> None:
    where = await _build_cut_off(w)
    await w.restart()
    [entry] = w.queue()
    check("a step and not a message", entry["type"] == "step" and "prompt" not in entry, entry)
    w.cli([["write", "rest.txt", "c\n"], ["commit", "second half"], ["say", "Built."]])
    await w.release_all()
    first, second = w.journal()[1:3]
    check("in the same worktree", second["cwd"] == where != str(w.repo), (where, second["cwd"]))
    check("on the same branch", second["branch"] == first["branch"] and second["branch"], second["branch"])
    check("with its uncommitted file still there", "half.txt" in second["dirty"], second["dirty"])
    check("told to carry on", "Carry on where it stopped" in second["prompt"])
    builds = w.runs(InstanceOrigin.BUILD)
    check("one branch in all", len({b.branch for b in builds}) == 1 and len(builds) == 2, builds)
    check("which holds both halves", {"done.txt", "half.txt", "rest.txt"} <= set(
        git(where, "ls-tree", "--name-only", "HEAD").split()))
    check("the main checkout is untouched", not git(w.repo, "status", "--porcelain", "--", ":!.worktrees"))
    check("nothing more waits", not w.queue() and builds[0].cut_off == "went_on")


@case
async def build_button_after_a_crash(w: World) -> None:
    where = await _build_cut_off(w)
    await w.crash()
    w.boot()
    w.cli([["commit", "second half"], ["say", "Built."]])
    await w.release_all()
    check("also after a crash it is the same worktree", w.journal()[-1]["cwd"] == where, w.journal()[-1]["cwd"])


@case
async def build_whose_worktree_is_gone(w: World) -> None:
    where = await _build_cut_off(w)
    await w.stop()
    git(w.repo, "worktree", "remove", "--force", where)
    git(w.repo, "branch", "-D", w.runs()[-1].branch)
    w.boot()
    w.cli([["write", "x.txt", "x\n"], ["commit", "all"], ["say", "Built."]])
    await w.release_all()
    last = w.journal()[-1]
    check("a fresh build then", last["cwd"] != where and len(w.journal()) == 3, last["cwd"])
    check("and the thread is told", w.messenger.says("no longer there") or w.messenger.says("is gone"),
          list(w.messenger.shown.values()))


@case
async def reboot_before_the_fresh_build(w: World) -> None:
    """The old build is given up, and a reboot begins before the new one is there."""
    where = await _build_cut_off(w)
    await w.stop()
    git(w.repo, "worktree", "remove", "--force", where)
    git(w.repo, "branch", "-D", w.runs()[-1].branch)
    w.boot()
    send = w.messenger.send_text

    async def then_reboot(channel_id, text, *a, **kw):
        if "is gone" in text:
            w.runner.hold_new_work()
        return await send(channel_id, text, *a, **kw)
    w.messenger.send_text = then_reboot
    await w.release_one()
    await w.idle()
    w.messenger.send_text = send
    check("the thread is promised that it goes on", w.messenger.says("will auto-resume after restart"),
          list(w.messenger.shown.values())[-3:])
    await w.restart()
    w.cli([["write", "x.txt", "x\n"], ["commit", "all"], ["say", "Built."]])
    await w.release_all()
    check("and it does", len(w.journal()) == 3 and w.messenger.says("Built."), len(w.journal()))


@case
async def release_command_that_was_finished(w: World) -> None:
    """The tag is there, and the run that made it was cut off a moment later."""
    from bot.engine.instance_cmds import on_release
    w.cli([["write", "CHANGELOG.md", "# Changelog\n\n## [Unreleased]\n\n## v0.2.0: A\n"],
           ["commit", "v0.2.0: A"], ["git", "tag", "v0.2.0"], ["hang"]])
    w.go(on_release(w.bot.ctx("100"), ""))
    await w.hanging()
    await w.restart()
    await w.release_all()
    [run] = w.runs()
    check("it does not run again", len(w.journal()) == 1, len(w.journal()))
    check("the thread hears that it was done", w.messenger.says("finished before the restart"),
          list(w.messenger.shown.values())[-2:])
    check("the run is finished, not busy for good",
          (run.status, run.cut_off, run.error) == (COMPLETED, "", None), (run.status, run.cut_off, run.error))


@case
async def second_cut_of_a_build(w: World) -> None:
    where = await _build_cut_off(w)
    await w.restart()
    w.cli([["text", "again"], ["hang"]])
    await w.release_one()
    await w.hanging(2)
    await w.restart()
    check("it ends there", not w.queue() and w.runs()[-1].cut_off == "stopped", w.queue())
    check("its work is kept", (Path(where) / "half.txt").exists())


@case
async def review_button(w: World) -> None:
    """A review reads the build's worktree, and does so again after the cut."""
    w.cli(DONE, [["write", "a.txt", "a\n"], ["commit", "built"], ["say", "Built."]])
    await w.say("100", "make a plan")
    await w.tap("100", "build", w.runs()[0].id)
    build = w.runs(InstanceOrigin.BUILD)[0]
    w.cli([["text", "I read."], ["hang"]], [["say", "Looks right."]])
    w.tap("100", "review_code", build.id)
    await w.hanging()
    await w.restart()
    check("a step waits", [e["type"] for e in w.queue()] == ["step"], w.queue())
    await w.release_all()
    first, second = w.journal()[2:4]
    check("in the build's worktree again", first["cwd"] == second["cwd"] == build.worktree_path,
          (first["cwd"], second["cwd"]))
    check("the review came back", w.messenger.says("Looks right."), list(w.messenger.shown.values())[-3:])


@case
async def person_builds_first(w: World) -> None:
    """The owner taps Build again before the entry's turn: the same work goes on, once."""
    where = await _build_cut_off(w)
    await w.restart()
    w.cli([["commit", "second half"], ["say", "Built."]], DONE)
    await w.tap("100", "build", w.runs()[0].id)
    check("the tap goes on in the same worktree", w.journal()[-1]["cwd"] == where, w.journal()[-1]["cwd"])
    await w.release_all()
    check("and the entry has nothing left to do", len(w.journal()) == 3, len(w.journal()))


# --- What the owner sees ----------------------------------------------------

@case
async def views(w: World) -> None:
    """Until it goes on, nothing calls it a failure or asks the owner for anything."""
    from bot.engine import waiting
    from bot.platform import formatting
    w.cli(WORK, DONE)
    w.say("100", "do the thing")
    await w.hanging()
    await w.restart()
    run = w.runs()[0]
    held = capture._cut_off(w.store.list_instances(all_=True), datetime.now(timezone.utc))
    check("the own app shows it as resting", len(held) == 1 and "restart" in str(held), held)
    check("the list has its own sign", "🔄" in formatting.format_instance_list_md([run]),
          formatting.format_instance_list_md([run]))
    items = waiting.collect(w.store)
    check("nothing asks for the owner", not [i for i in items if i.kind == "failed_run"], items)
    check("not one of today's failures", w.store.failure_count_today() == 0)
    await w.release_all()
    check("resting ends when it goes on", not capture._cut_off(
        w.store.list_instances(all_=True), datetime.now(timezone.utc)))


if __name__ == "__main__":
    sys.exit(run_cases(CASES, sys.argv[1:]))
