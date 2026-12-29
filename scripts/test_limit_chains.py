"""A usage limit in the middle of a chain.

A limit only pauses a chain. Its steps are kept, the step it stopped runs again when
the wait is over, and what it comes back with is read. Real chain runner, real retry
loop, real git, on the small bot of scripts/_cut_off_world.py: only the CLI and
Discord are stand-ins. Restarts without a limit are in scripts/test_cut_off_chains.py.

    python scripts/test_limit_chains.py            # all
    python scripts/test_limit_chains.py release    # those with "release" in the name

What must hold is written down in docs/design/drain-queue.md.
"""

from __future__ import annotations

import _bootstrap  # noqa: F401  -- relaunches under .venv if deps are missing

import asyncio
import sys
import time
from datetime import datetime, timedelta, timezone
from functools import partial, update_wrapper
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from _cut_off_world import World, check, git, run_cases  # noqa: E402
from test_cut_off_chains import (  # noqa: E402
    BUILD, CARRY_ON, CHECK, DONE, HANG, PHASES, RECAP, RELEASE, REVIEW, STEPS,
    VERIFY, O, after, chains, complaints, cut, in_master, merged_once, plan, upto,
)

from bot import app, chain_again, config  # noqa: E402
from bot.app_server import capture, offers, resting  # noqa: E402
from bot.claude.types import (  # noqa: E402
    LIMIT_CANCELLED, LIMIT_FAILED, LIMIT_MAX, LIMIT_WAIT, Instance, InstanceStatus, InstanceType,
)
from bot.discord import taps  # noqa: E402
from bot.engine import (  # noqa: E402
    chain_runner, cmd_state, instance_cmds, limit_wait, usage_brake, waiting,
)

LIMIT = [["limit"]]
AGAIN = config.LIMIT_STOPPED_NOTE[:60]
#: A plan check with something to say, and the author's answer to it.
CHECK_FINDS = [["say", "One thing.\n\n### 1. High: it is a.txt, not b.txt\nIn the plan.\n\n"
                "```review-status\nNEEDS_REVISION: yes\n```"]]
AUTHOR = [["say", "Right, corrected.\n\n~~~plan\nAdd a.txt, really.\n\nPrior attempts: none found\n~~~"]]

CASES: list = []


def case(fn):
    CASES.append(fn)
    return fn


def many(fn, *rows, **named) -> None:
    """One case per row of arguments, named after them."""
    for row in rows:
        one = update_wrapper(partial(fn, *row), fn)
        one.__name__ = "_".join([fn.__name__.strip("_"), *map(str, row)])
        CASES.append(one)


async def limited(w: World, *runs: list, last: list = LIMIT, extra: str = "",
                  thread: str = "100", words: list | None = None):
    """A chain whose last given run finds the account full. Returns that run."""
    w.cli(words or plan(extra), *runs, last)
    w.say(thread, "ship it")
    await w.idle()
    return w.runs()[-1]


async def over(w: World, *runs: list) -> None:
    """The wait is over: what the next CLI runs do, and one pass of the retry loop."""
    w.cli(*runs)
    w.limit_over()
    await w.retry_pass()


def meta(w: World) -> dict:
    [one] = [w.store.get_autopilot_chain_meta(s) for s in chains(w)] or [{}]
    return one or {}


def asked(w: World) -> list[str]:
    """What calls for the owner. The limit's own run is a failed one, as ever, a plan
    check that is left out is one quiet line, and so is a chain that a new one replaced."""
    return [t for t in complaints(w) if not t.startswith(("\u274c [", "Replaced a paused chain"))
            and "as written" not in t]


def called(w: World) -> bool:
    """Is whoever started the chain called to it? Not the mention above an answer."""
    return any(t.startswith("<@u1> ") for t in w.messenger.shown.values())


def waits(w: World, step: str, run, reason: str = LIMIT_WAIT) -> None:
    """The chain stands at *step*, and says so to nobody or to the owner."""
    check("the chain keeps this step and those after it",
          [c[0] for c in chains(w).values()] == [step], chains(w))
    now = meta(w)
    check("it is paused, for this run", (now.get("status"), now.get("reason"), now.get("stopped_run"))
          == ("paused", reason, run.id), now)
    # An account that has to sign in again is on that list for itself.
    kinds = [i.kind for i in waiting.collect(w.store) if i.kind != "account"]
    if reason == LIMIT_WAIT:
        check("the run has its planned retry", bool(run.cooldown_retry_at), run.error)
        check("nobody is asked for anything", not asked(w), asked(w))
        check("nor in the list of what waits for the owner", not kinds, kinds)
    else:
        check("no retry is left behind", not run.cooldown_retry_at)
        check("the owner has it in the list, once", len(kinds) == 1, kinds)


def at_home(w: World, since: int) -> None:
    """Every step from journal row *since* on ran in the build's own branch and
    folder, and went on in the conversation the chain was started from."""
    first, later = w.journal()[0], w.journal()[since:]
    built = {(j["branch"], j["cwd"]) for j in w.journal() if ".worktrees" in j["cwd"]}
    ran = [(j["branch"], j["cwd"]) for j in later]
    check("all of it in the build's own branch and folder",
          len(built) == 1 and set(ran) <= built, (built, ran))
    check("and in the conversation of the thread", {j["resume"] for j in later} <= {first["session"]},
          [(j["prompt"][-60:], j["resume"]) for j in later])


def button(w: World, word: str) -> str:
    """The id behind the newest button of this kind, as Discord would send it."""
    found = [b.callback_data for rows in w.messenger.buttons.values() for row in rows for b in row
             if b.callback_data.startswith(word + ":")]
    if not found:
        raise AssertionError(f"no {word} button in the thread")
    return found[-1].split(":", 1)[1]


async def tap(w: World, word: str, *runs: list) -> None:
    """The owner taps the newest button of this kind."""
    w.cli(*runs)
    w.tap("100", word, button(w, word))
    await w.idle()


async def quiet(w: World, name: str = "nothing is left that runs by itself") -> None:
    """Whatever the retry loop and a restart find now, no CLI run comes of it."""
    before = len(w.journal())
    w.limit_over()
    await w.retry_pass()
    check(name, len(w.journal()) == before, [j["prompt"][-200:] for j in w.journal()[before:]])


# --- Every step ---------------------------------------------------------------

#: What ran before the step, for each step of a ship chain.
BEFORE = {**{step: upto(step) for step in STEPS}, "author": [CHECK_FINDS]}


async def _step(step: str, w: World) -> None:
    """*step* finds the account full. The chain waits there and gets to its merge."""
    at = "plan_check" if step == "author" else step
    begun = [["write", "half.txt", "half\n"], *LIMIT] if step == "build" else LIMIT
    run = await limited(w, *BEFORE[step], last=begun)
    before, was = len(w.journal()), w.journal()[-1]
    waits(w, at, run)
    check("the limit card is there, once", len([t for t in w.messenger.shown.values()
                                                if "limit hit" in t]) == 1)
    check("nothing is made up about the step", not w.messenger.says("crashed")
          and not w.messenger.says("as written") and not w.messenger.says("halted"),
          list(w.messenger.shown.values())[-3:])
    await w.retry_pass()
    check("nothing runs before the wait is over", len(w.journal()) == before)

    runs = [CHECK_FINDS, AUTHOR] if step == "author" else [STEPS[step]]
    await over(w, *runs, *after(at))
    again = w.journal()[before]
    check("the step runs again in its own folder", again["cwd"] == was["cwd"], again["cwd"])
    if at == "plan_check":
        check("the check starts from its beginning", AGAIN not in again["prompt"]
              and "wait is over" not in again["prompt"])
    else:
        check("it is told that a limit stopped it", again["prompt"].count(AGAIN) == 1,
              again["prompt"][-300:])
        check("and not that the bot restarted", CARRY_ON not in again["prompt"])
        check("it goes on in its own conversation", again["resume"] == was["session"],
              (again["resume"], was["session"]))
    check("the thread says once that it goes on, and where", len(
        [t for t in w.messenger.shown.values()
         if t.startswith("The wait is over.") and f"goes on at {at.replace('_', ' ')}." in t]) == 1)
    later = w.journal()[before + len(runs):]
    check("the steps after it are not told", not [j for j in later if AGAIN in j["prompt"]])
    check("no step ran twice after that", len(later) == len(after(at)), len(later))
    if step == "build":
        check("its uncommitted file was still there", "half.txt" in again["dirty"], again["dirty"])
        check("and is in what was built", git(w.repo, "show", "master:half.txt") == "half")
        check("no second branch", len({i.branch for i in w.runs(O.BUILD)}) == 1)
    check("no retry is left", not [i.id for i in w.runs() if i.cooldown_retry_at])
    check("still nobody is asked", not asked(w), asked(w))
    at_home(w, before + len(runs))
    merged_once(w)


many(_step, *[(name,) for name in BEFORE])


# --- The wait ends without a run ------------------------------------------------

async def stands(w: World, step: str, run, reason: str) -> None:
    """The chain is the owner's now: said once, nothing runs, and Continue goes on."""
    waits(w, step, run, reason)
    said = [t for t in w.messenger.shown.values() if " waits at " in t and "tap Continue" in t]
    check("the thread says at which step", len(said) == 1
          and f"waits at {step.replace('_', ' ')}." in said[0], said)
    check("and why", limit_wait._WHY[reason] in said[0], said)
    await quiet(w)
    before = len(w.journal())
    await tap(w, "continue_autopilot", STEPS[step], *after(step))
    ran = w.journal()[before:]
    check("Continue runs that step and those after it, once", len(ran) == 1 + len(after(step)),
          len(ran))
    if step != "plan_check":
        check("in its own conversation, with the note", ran[0]["resume"] == run.session_id
              and ran[0]["prompt"].count(AGAIN) == 1, (ran[0]["resume"], run.session_id))
    at_home(w, before + (step in ("plan_check", "build")))
    merged_once(w)


async def _full_at_every_try(step: str, w: World) -> None:
    """Three planned tries. Only the plan check may be left out after them."""
    at = "plan_check" if step == "author" else step
    await limited(w, *BEFORE[step])
    for tries in (2, 3):
        await over(w, LIMIT)
        run = w.runs()[-1]
        check(f"it is try {tries} of the step", run.cooldown_retries == tries, run.cooldown_retries)
        waits(w, at, run)
    check("nobody was called so far", not called(w))
    await over(w, LIMIT)
    run = w.runs()[-1]
    if at != "plan_check":
        check("whoever started it is called", called(w))
        return await stands(w, at, run, LIMIT_MAX)
    check("the check is left out with one quiet line", len(
        [t for t in w.messenger.shown.values() if "as written" in t]) == 1)
    check("the build has tries of its own", (run.origin, run.cooldown_retries) == (O.BUILD, 1),
          (run.origin, run.cooldown_retries))
    waits(w, "build", run)
    await over(w, BUILD, *after("build"))
    merged_once(w)


many(_full_at_every_try, *[(name,) for name in BEFORE])


async def _cancelled(step: str, w: World) -> None:
    run = await limited(w, *upto(step))
    said = taps.parked_run(w.bot, run.id, start=False)
    check("the tap is taken", said.state == "done", said)
    await said.after()
    check("a second tap finds nothing", taps.parked_run(w.bot, run.id, start=False).state == "stale")
    await stands(w, step, run, LIMIT_CANCELLED)


many(_cancelled, *[(name,) for name in STEPS])


async def _by_hand(step: str, word: str, w: World) -> None:
    """The owner does not wait for the retry. It is this step that runs, and once."""
    run = await limited(w, *upto(step))
    w.limit_over()
    before = len(w.journal())
    w.cli(STEPS[step], *after(step))
    if word == "start now":
        check("the tap is taken", taps.parked_run(w.bot, run.id, start=True).state == "done")
        await w.retry_pass()
    else:
        w.tap("100", word, run.id)
        await w.idle()
    check("the step runs again, and those after it", len(w.journal()) == before + 1 + len(after(step)),
          len(w.journal()) - before)
    await quiet(w, "the planned retry does not run as well")
    at_home(w, before + (step in ("plan_check", "build")))
    merged_once(w)


many(_by_hand, *[(step, word) for step in ("plan_check", "build", "review_code", "release")
                 for word in ("retry", "continue_autopilot", "start now")])


@case
async def full_again_after_continue_by_hand(w: World) -> None:
    """A tap gives the step its automatic tries back."""
    run = await limited(w, *upto("verify"))
    await taps.parked_run(w.bot, run.id, start=False).after()
    w.limit_over()
    await tap(w, "continue_autopilot", LIMIT)
    run = w.runs()[-1]
    check("it counts from one again", run.cooldown_retries == 1, run.cooldown_retries)
    waits(w, "verify", run)
    await over(w, VERIFY, *after("verify"))
    merged_once(w)


@case
async def full_in_two_steps(w: World) -> None:
    """The next step counts for itself."""
    await limited(w, *upto("review_code"))
    await over(w, LIMIT)
    check("two for the review", w.runs()[-1].cooldown_retries == 2)
    await over(w, REVIEW, LIMIT)
    run = w.runs()[-1]
    check("one for the final check", (run.origin, run.cooldown_retries) == (O.VERIFY, 1),
          (run.origin, run.cooldown_retries))
    waits(w, "verify", run)
    await over(w, VERIFY, *after("verify"))
    merged_once(w)


# --- Restarts --------------------------------------------------------------------

async def _restart_while_it_waits(step: str, how: str, w: World) -> None:
    at = "plan_check" if step == "author" else step
    run = await limited(w, *BEFORE[step])
    before = len(w.journal())
    await cut(w, how)
    await w.resume_chains()
    await w.release_all()
    await w.idle()
    check("a restart does not start it before its time", len(w.journal()) == before)
    waits(w, at, w.store.get_instance(run.id))
    runs = [CHECK_FINDS, AUTHOR] if step == "author" else [STEPS[step]]
    await over(w, *runs, *after(at))
    check("no step ran twice", len(w.journal()) == before + len(runs) + len(after(at)))
    if at != "plan_check":
        check("the step knows of the limit", AGAIN in w.journal()[before]["prompt"])
    check("nobody is asked", not asked(w), asked(w))
    at_home(w, before + len(runs))
    merged_once(w)


many(_restart_while_it_waits, *[(step, how) for step in BEFORE for how in ("kill_all", "crash")])


async def _restart_after_going_on(step: str, how: str, w: World) -> None:
    """First a limit, then a restart in the run that went on. Both let it go on."""
    await limited(w, *upto(step))
    w.cli([HANG])
    w.limit_over()
    await w.retry_pass(wait=False)
    await w.hanging(1)
    was, before = w.journal()[-1], len(w.journal())
    await cut(w, how)
    run = w.runs()[-1]
    check("the cut-off run waits to go on", run.cut_off == "waiting", (run.cut_off, run.error))
    check("the chain stands at that step", [c[0] for c in chains(w).values()] == [step], chains(w))
    w.cli(STEPS[step], *after(step))
    await w.resume_chains()
    await w.idle()
    again = w.journal()[before]
    check("in the same folder", again["cwd"] == was["cwd"], (again["cwd"], was["cwd"]))
    if step != "plan_check":
        check("told of the restart, and once", again["prompt"].count(CARRY_ON) == 1
              and AGAIN not in again["prompt"][-800:], again["prompt"][-400:])
    check("no step ran twice", len(w.journal()) == before + 1 + len(after(step)))
    check("nobody is asked", not asked(w), asked(w))
    at_home(w, before + (step in ("plan_check", "build")))
    merged_once(w)


async def _limit_after_going_on(step: str, how: str, w: World) -> None:
    """First a restart, then a limit in the run that went on."""
    w.cli(plan(), *upto(step), [HANG])
    w.say("100", "ship it")
    await w.hanging(1)
    await cut(w, how)
    w.cli(LIMIT)
    await w.resume_chains()
    await w.idle()
    run, before = w.runs()[-1], len(w.journal())
    waits(w, step, run)
    await over(w, STEPS[step], *after(step))
    if step != "plan_check":
        check("told of the limit, and once", w.journal()[before]["prompt"].count(AGAIN) == 1)
    check("no step ran twice", len(w.journal()) == before + 1 + len(after(step)))
    check("nobody is asked", not asked(w), asked(w))
    at_home(w, before + (step in ("plan_check", "build")))
    merged_once(w)


for _fn in (_restart_after_going_on, _limit_after_going_on):
    many(_fn, *[(step, how) for step in STEPS for how in ("kill_all", "crash")])


async def _crash_around(moment: str, step: str, w: World) -> None:
    """The bot goes away between two writes: just before the chain is marked as
    waiting, or just after the wait and before the new run exists."""
    run = await limited(w, *upto(step))
    [sid] = chains(w)
    before = len(w.journal())
    if moment == "before_it_waits":
        # As it was on disk while the step ran, which is written before its run exists.
        w.store.set_autopilot_chain_status(sid, "running", tries=0)
        w.store._autopilot_chain_meta[sid]["updated_at"] = run.created_at
        check("the chain knows of no limit yet", "stopped_run" not in meta(w), meta(w))
    else:
        w.limit_over()
        limit_wait.take_up(w.bot.ctx("100"), sid)
    await cut(w, "crash")
    run = w.store.get_instance(run.id)
    w.cli(*([] if moment == "before_it_waits" else [STEPS[step], *after(step)]))
    await w.resume_chains()
    await w.idle()
    if moment == "before_it_waits":
        check("nothing runs before the wait is over", len(w.journal()) == before)
        waits(w, step, run)
        await over(w, STEPS[step], *after(step))
    if step != "plan_check":
        check("the step goes on with the note",
              w.journal()[before]["prompt"].count(AGAIN) == 1, w.journal()[before]["prompt"][-300:])
    check("no step ran twice", len(w.journal()) == before + 1 + len(after(step)))
    await quiet(w)
    check("nobody is asked", not asked(w), asked(w))
    at_home(w, before + (step in ("plan_check", "build")))
    merged_once(w)


many(_crash_around, *[(moment, step) for moment in ("before_it_waits", "after_the_wait")
                      for step in ("plan_check", "build", "verify", "release")])


@case
async def a_crash_right_after_the_last_try(w: World) -> None:
    """The thread says to tap Continue. So it must not go on by itself after all."""
    await limited(w, *upto("verify"))
    for _ in range(3):
        await over(w, LIMIT)
    run, before = w.runs()[-1], len(w.journal())
    await w.crash()
    w.boot()
    await w.resume_chains()
    await w.idle()
    check("nothing runs by itself", len(w.journal()) == before)
    waits(w, "verify", w.store.get_instance(run.id), LIMIT_MAX)


@case
async def a_crash_right_after_a_tap_on_continue(w: World) -> None:
    """The tap is not lost with the bot, though no run came of it yet."""
    run = await limited(w, *upto("verify"))
    [sid] = chains(w)
    await taps.parked_run(w.bot, run.id, start=False).after()
    before = len(w.journal())
    limit_wait.take_up(w.bot.ctx("100"), sid, by_hand=True)
    await w.crash()
    w.boot()
    w.limit_over()
    w.cli(VERIFY, *after("verify"))
    await w.resume_chains()
    await w.idle()
    check("the step runs, and those after it", len(w.journal()) == before + 1 + len(after("verify")))
    at_home(w, before)
    merged_once(w)


def _status(yes: str, *later: str) -> str:
    return f"```review-status\nNEEDS_REVISION: {yes}\nDEFERRED:\n" + "".join(
        f"- {x}\n" for x in later) + "```"


async def _plan_review(who: str, w: World) -> None:
    """The step the Autopilot button starts with: up to three runs, all read."""
    fine = [["say", "Fine.\n\n" + _status("no")]]
    before_it = {"reviewer": [], "triage": [[["say", "A name.\n\n" + _status("no", "Medium: a name")]]],
                 "author": [[["say", "Wrong file.\n\n" + _status("yes")]]]}[who]
    w.cli([["say", "The plan: add a.txt."]])
    w.say("100", "make a plan")
    await w.idle()
    w.cli(*before_it, LIMIT)
    w.tap("100", "autopilot", w.runs()[0].id)
    await w.idle()
    run, before = w.runs()[-1], len(w.journal())
    check("the limit hit the " + who, before == 2 + len(before_it), before)
    waits(w, "review_loop", run)
    check("nothing is built on half a review", not w.runs(O.BUILD))
    await over(w, fine, *after("plan_check"))
    ran = w.journal()[before:]
    check("the review runs again, and then the rest", len(ran) == 1 + len(after("plan_check")), len(ran))
    check("it is the review that runs again", ran[0]["prompt"].startswith(
        w.journal()[1]["prompt"][:200]), ran[0]["prompt"][:200])
    check("nobody is asked", not asked(w), asked(w))
    at_home(w, before + 1)
    merged_once(w)


many(_plan_review, ("reviewer",), ("triage",), ("author",))


# --- Builds ----------------------------------------------------------------------

HALF_ONE = [["write", "a.txt", "a\n"], ["commit", "Half of one"], *LIMIT]
REST_ONE = [["write", "a2.txt", "a\n"], ["commit", "Rest of one"], ["say", "One."]]
HALF_TWO = [["write", "b.txt", "b\n"], ["commit", "Half of two"], *LIMIT]
REST_TWO = [["write", "b2.txt", "b\n"], ["commit", "Rest of two"], ["say", "Two."]]
TWO = [["write", "b.txt", "b\n"], ["commit", "Two"], ["say", "Two."]]


async def _phase(which: str, gate: str, how: str, w: World) -> None:
    """A phase that had committed already is not taken for a finished one."""
    first = which == "one"
    before_it, half = ([CHECK], HALF_ONE) if first else ([CHECK, BUILD], HALF_TWO)
    run = await limited(w, *before_it, last=half, extra=PHASES.format(gate=gate))
    if not first and gate == "risk":
        check("the gate after the first phase holds", len(w.runs(O.BUILD)) == 1)
        w.tap("100", "continue_autopilot", run.id)
        await w.idle()
        run = w.runs()[-1]
    [sid] = chains(w)
    head, before = w.store.get_chain_phases(sid).pre_phase_head, len(w.journal())
    if how != "no_restart":
        await cut(w, how)
        await w.resume_chains()
        await w.idle()
        check("a restart does not start it before its time", len(w.journal()) == before)
    waits(w, "build", w.store.get_instance(run.id))
    state = w.store.get_chain_phases(sid)
    check("the phase is not counted as done", state.cursor == (0 if first else 1), state.cursor)
    check("and measured from where it began", bool(head) and state.pre_phase_head == head)

    await over(w, *([REST_ONE, TWO] if first else [REST_TWO]), *after("build"))
    if first and gate == "risk":
        check("the gate after it holds as ever", len(w.journal()) == before + 1
              and w.store.get_chain_phases(sid).paused_at == "post", len(w.journal()) - before)
        w.tap("100", "continue_autopilot", w.runs(O.BUILD)[-1].id)
        await w.idle()
    ran = w.journal()[before:]
    check("that phase again",
          ("The first half" if first else "The second half") in ran[0]["prompt"])
    check("told of the limit", [AGAIN in r["prompt"] for r in ran[:3]] == [True, False, False])
    for subject in (("Half of one", "Rest of one", "Two") if first
                    else ("Add a", "Half of two", "Rest of two")):
        check(f"'{subject}' lands once", in_master(w, subject) == 1)
    check("one branch for all", len({i.branch for i in w.runs(O.BUILD)}) == 1)
    check("nobody is asked", not asked(w), asked(w))
    at_home(w, before)
    merged_once(w)


many(_phase, *[(which, gate, how) for which in ("one", "two") for gate in ("mechanical", "risk")
               for how in ("no_restart", "kill_all", "crash")])


@case
async def each_phase_has_tries_of_its_own(w: World) -> None:
    """A limit in the first phase counts for that one, also after a restart in the second."""
    await limited(w, CHECK, last=HALF_ONE, extra=PHASES.format(gate="mechanical"))
    w.cli(REST_ONE, [HANG])
    w.limit_over()
    await w.retry_pass(wait=False)
    await w.hanging(1)
    check("the second phase knows of no limit", not {"tries", "stopped_run"} & set(meta(w)), meta(w))
    await cut(w, "crash")
    w.cli(LIMIT)
    await w.resume_chains()
    await w.idle()
    run = w.runs()[-1]
    check("so its first limit is its first", run.cooldown_retries == 1, run.cooldown_retries)
    waits(w, "build", run)
    await over(w, TWO, *after("build"))
    merged_once(w)


async def _nudge(phases: str, w: World) -> None:
    """A build that did nothing is asked to finish, and that question hits the limit."""
    run = await limited(w, CHECK, [["say", "I looked around."]],
                        extra=PHASES.format(gate="mechanical") if phases == "in_phases" else "")
    before = len(w.journal())
    check("the account was full at the nudge", len(w.runs(O.BUILD)) == 2, len(w.runs(O.BUILD)))
    waits(w, "build", run)
    check("not taken for an empty build", not w.messenger.says("Build stopped"))
    rest = [TWO] if phases == "in_phases" else []
    await over(w, BUILD, *rest, *after("build"))
    check("the build goes on", AGAIN in w.journal()[before]["prompt"])
    check("on its own branch", len({i.branch for i in w.runs(O.BUILD)}) == 1)
    check("nobody is asked", not asked(w), asked(w))
    at_home(w, before)
    merged_once(w)


many(_nudge, ("in_phases",), ("in_one",))


# --- A run of another session, and messages in between -----------------------------

PLAIN = [["say", "Just an answer."]]


async def _a_message_in_between(step: str, how: str, w: World) -> None:
    """The owner types something while the chain waits. It is an ordinary turn, also
    when it finds the account full itself and is released before the chain."""
    at = "plan_check" if step == "author" else step
    run = await limited(w, *BEFORE[step])
    # The limit is still on, so a message is refused before its CLI starts. One
    # that finishes finds room, as with an account that has some again early.
    if "finishes" in how:
        w.limit_over()
        w.cli(PLAIN)
    w.say("100", "And how is it going?")
    await w.idle()
    typed = w.runs()[-1]
    check("the message is a run of its own", typed.id != run.id and typed.origin == O.DIRECT)
    check("it did what the case is about", bool(typed.cooldown_retry_at) != ("finishes" in how),
          (typed.status, typed.error))
    waits_still = w.store.get_instance(run.id)
    check("the chain waits as before", w.store.chain_waiting_for(run.id) == next(iter(chains(w)))
          and bool(waits_still.cooldown_retry_at), meta(w))
    if "restart" in how:
        await cut(w, "crash")
        await w.resume_chains()
        await w.idle()
    before = len(w.journal())
    runs = [CHECK_FINDS, AUTHOR] if step == "author" else [STEPS[step]]
    w.limit_over()
    if "finishes" not in how:
        # One release at a time, and the owner's message goes first.
        w.cli(PLAIN)
        await w.retry_pass()
        check("the message runs first, and alone", len(w.journal()) == before + 1
              and "And how is it going?" in w.journal()[before]["prompt"],
              [j["prompt"][-80:] for j in w.journal()[before:]])
        check("the chain has not moved", [c[0] for c in chains(w).values()] == [at]
              and w.store.chain_waiting_for(run.id), chains(w))
        before += 1
    w.cli(*runs, *after(at))
    await w.retry_pass()
    check("then the step, and those after it, once", len(w.journal()) == before + len(runs)
          + len(after(at)), len(w.journal()) - before)
    if at != "plan_check":
        check("the step is that step", AGAIN in w.journal()[before]["prompt"])
    check("nobody is asked", not asked(w), asked(w))
    at_home(w, before + len(runs) - (at not in ("plan_check", "build")))
    merged_once(w)


many(_a_message_in_between, *[
    (step, how) for step in BEFORE
    for how in ("that_finishes", "that_waits_too", "that_finishes_and_a_restart",
                "that_waits_too_and_a_restart")])


@case
async def a_reviewer_has_a_session_of_its_own(w: World) -> None:
    run = await limited(w)
    [sid] = chains(w)
    check("the run is not the chain's own session", run.session_id != sid, (run.session_id, sid))
    check("the chain is found by its run", w.store.chain_waiting_for(run.id) == sid)
    check("and waits, asked by its session", w.store.waits_for_limit(sid))


# --- Ends of a chain, and the release ------------------------------------------------

@case
async def the_last_step(w: World) -> None:
    """A chain that stops after its final check: that one goes on too, and is read."""
    look = [["say", plan()[0][1].replace(
        "preset=ship", 'preset=verify reason="the owner wants to look first"')]]
    run = await limited(w, *upto("verify"), words=look)
    waits(w, "verify", run)
    check("it is the last one", next(iter(chains(w).values())) == ["verify"], chains(w))
    before = len(w.journal())
    await over(w, VERIFY, RECAP)
    check("it runs again", AGAIN in w.journal()[before]["prompt"])
    check("and the end card follows", len(w.journal()) == before + 2, len(w.journal()) - before)
    check("the chain is over", not chains(w), chains(w))
    check("nothing is merged", not git(w.repo, "log", "--merges", "--format=%s"))
    check("the owner is offered the branch", bool(button(w, "merge")))
    check("nobody is told that something failed", not asked(w), asked(w))
    await quiet(w)


@case
async def the_check_of_the_release_notes(w: World) -> None:
    """The step between wrapping up and the release, which only runs when something
    was committed there."""
    done = [["write", "notes.txt", "n\n"], ["commit", "Notes"], ["say", "Wrapped up."]]
    fine = [["say", '```json\n{"verdict": "ok", "phantom_bullets": [], "needs_inspection": [], '
                    '"summary": "fine"}\n```']]
    run = await limited(w, *upto("done"), done)
    waits(w, "verify_release", run)
    before = len(w.journal())
    await over(w, fine, RELEASE, RECAP)
    check("it runs again, and what follows once", len(w.journal()) == before + 3,
          len(w.journal()) - before)
    check("nobody is asked", not asked(w), asked(w))
    at_home(w, before)
    merged_once(w)


BUMP = [["write", "CHANGELOG.md", "# Changelog\n\n## [Unreleased]\n\n## v0.2.0: A\n"],
        ["commit", "v0.2.0: A"]]


async def _release(state: str, how: str, w: World) -> None:
    """Git is asked how far the release got before it runs again."""
    steps = {"tagged": [*BUMP, ["git", "tag", "v0.2.0"]], "untagged": BUMP, "unknown": BUMP,
             "dirty": [["write", "CHANGELOG.md", "half\n"]], "clean": []}[state]
    run = await limited(w, *upto("release"), last=[*steps, *LIMIT])
    waits(w, "release", run)
    before = len(w.journal())
    if how == "restart":
        await cut(w, "crash")
        await w.clean_up()
        await w.resume_chains()
        await w.idle()
        waits(w, "release", w.store.get_instance(run.id))
    if state == "unknown":
        Path(run.worktree_path, ".git").write_text("gitdir: /nowhere\n")
    await over(w, *([RELEASE, RECAP] if state == "clean" else [RECAP]))
    ran = [j for j in w.journal()[before:] if AGAIN in j["prompt"]]
    shown = list(w.messenger.shown.values())
    check("no text speaks of a restart", not [t for t in shown if "restart" in t.lower()], shown[-4:])
    if state == "clean":
        check("the release runs again, once", len(ran) == 1, len(ran))
        return merged_once(w)
    check("the release does not run again", not ran, len(ran))
    if state == "tagged":
        check("the chain goes on past it", w.messenger.says("finished before its run was stopped"),
              shown[-3:])
        check("the tag is still the release commit's",
              git(w.repo, "log", "-1", "--format=%s", "v0.2.0") == "v0.2.0: A")
        return merged_once(w)
    word = {"untagged": "before its tag", "dirty": "changed and not committed",
            "unknown": "could not say"}[state]
    told = [t for t in shown if "The release was stopped" in t and word in t]
    check("the reason is in the thread, once", len(told) == 1, told or shown[-4:])
    check("nothing is merged", not git(w.repo, "log", "--merges", "--format=%s"))
    check("the chain is paused, not lost", meta(w).get("status") == "paused", meta(w))
    await quiet(w)
    if state == "untagged":
        await tap(w, "continue_autopilot", RECAP)
        check("Continue takes the merge, and no second release",
              len(w.runs(O.RELEASE)) == 1, len(w.runs(O.RELEASE)))
        check("which sets the tag", git(w.repo, "log", "-1", "--format=%s", "v0.2.0") == "v0.2.0: A")
        merged_once(w)
    if state == "dirty":
        git(run.worktree_path, "checkout", "--", ".")
        await tap(w, "continue_autopilot", RELEASE, RECAP)
        check("Continue runs the release again", len(w.runs(O.RELEASE)) == 2, len(w.runs(O.RELEASE)))
        merged_once(w)


many(_release, *[(state, how) for state in ("tagged", "untagged", "dirty", "clean", "unknown")
                 for how in ("no_restart", "restart")])


# --- Something else ends the chain while it waits --------------------------------------

async def _ended_by(how: str, w: World) -> None:
    """The planned retry goes with the chain: its prompt has no branch to run in."""
    run = await limited(w, *upto("verify"))
    [old] = chains(w)
    first, build = w.runs()[0], w.runs(O.BUILD)[0]
    w.limit_over()
    before = len(w.journal())
    if how == "new_chain":
        w.cli(plan(), *STEPS.values(), RECAP)
        w.say("100", "a better plan")
    elif how == "build_and_ship":
        w.cli(*STEPS.values(), RECAP)
        w.tap("100", how, first.id)
    else:
        w.cli(*([DONE] if how == "done" else []), RECAP)
        w.tap("100", how, build.id)
    await w.idle()
    check("the planned retry is gone", run.cooldown_retry_at is None, run.cooldown_retry_at)
    check("and so is the chain", not chains(w), chains(w))
    check("no chain stands at that run any more", w.store.chain_stopped_at(run.id) is None)
    ran = w.journal()[before:]
    check("the stopped step did not run on its own",
          not [j for j in ran if AGAIN in j["prompt"]], [j["prompt"][-200:] for j in ran])
    await quiet(w)
    merged = git(w.repo, "log", "--merges", "--format=%s")
    if how in ("done", "merge"):
        check("it is merged, once", in_master(w, "Add a") == 1, merged)
    elif how == "discard":
        check("nothing is merged", not merged, merged)
    else:
        check("the new chain ran from its first step", len(w.runs(O.PLAN_CHECK)) == 2)
        check("and to its merge", bool(merged), complaints(w))


many(_ended_by, *[(how,) for how in ("done", "merge", "discard", "new_chain", "build_and_ship")])


@case
async def a_new_chain_that_waits_as_well(w: World) -> None:
    """The old one's run is not taken for the new one's."""
    old = await limited(w, *upto("verify"))
    w.limit_over()
    w.cli(plan(), CHECK, LIMIT)
    w.say("100", "a better plan")
    await w.idle()
    run = w.runs()[-1]
    check("the old retry is gone", old.cooldown_retry_at is None, old.cooldown_retry_at)
    waits(w, "build", run)
    before = len(w.journal())
    await over(w, BUILD, *after("build"))
    check("the new one goes on, and nothing else", len(w.journal()) == before + 1 + len(after("build")),
          len(w.journal()) - before)
    check("the old check stays where it was", len(w.runs(O.VERIFY)) == 2, len(w.runs(O.VERIFY)))
    check("it is merged", bool(git(w.repo, "log", "--merges", "--format=%s")), asked(w))


@case
async def continue_on_a_card_the_chain_has_left(w: World) -> None:
    """The button is still on the old card when the chain has gone past that step."""
    run = await limited(w, *upto("review_code"))
    await taps.parked_run(w.bot, run.id, start=False).after()
    old = button(w, "continue_autopilot")
    check("the button names the run that was stopped", old == run.id, (old, run.id))
    w.limit_over()
    await tap(w, "continue_autopilot", REVIEW, *after("review_code"))
    merged_once(w)
    before = len(w.journal())
    for word in ("continue_autopilot", "retry"):
        w.tap("100", word, old)
        await w.idle()
    ran = [j["prompt"] for j in w.journal()[before:]]
    check("Continue runs nothing any more", len(ran) <= 1, [p[-200:] for p in ran])
    check("and says why", w.messenger.says("That step already went on, or its chain has ended."),
          list(w.messenger.shown.values())[-3:])
    check("nothing lands a second time", in_master(w, "Add a") == 1)


@case
async def a_plan_check_no_chain_waits_for(w: World) -> None:
    """Its answer would be read by nobody, so it is dropped and never run bare."""
    run = await limited(w)
    [sid] = chains(w)
    planned = run.cooldown_retry_at, run.cooldown_channel_id
    w.store.clear_autopilot_chain(sid)
    check("ending the chain takes the retry away", run.cooldown_retry_at is None)
    run.cooldown_retry_at, run.cooldown_channel_id = planned       # one that slipped through
    w.store.update_instance(run)
    await quiet(w, "the check does not run on its own")
    check("and it is not planned any more", run.cooldown_retry_at is None, run.cooldown_retry_at)
    before = len(w.journal())
    w.tap("100", "retry", run.id)
    await w.idle()
    check("nor when somebody retries it", len(w.journal()) == before)
    check("which is answered", w.messenger.says("Only a chain can run that step"),
          list(w.messenger.shown.values())[-3:])


# --- Something else was first ------------------------------------------------------

async def _taken_away(what: str, w: World) -> None:
    """The wait is over while something else has the thread. Cancelled before its turn
    comes, the retry runs nothing."""
    if what == "a_typed_message":
        w.cli(LIMIT)
        w.say("100", "what is this?")
        await w.idle()
        run = w.runs()[-1]
    else:
        run = await limited(w, *upto("verify"))
    before = len(w.journal())
    w.limit_over()
    async with cmd_state._get_channel_lock("100"):
        await w.retry_pass(wait=False)
        await asyncio.sleep(0.05)   # it stands at the lock now
        said = taps.parked_run(w.bot, run.id, start=False)
        if said.after:
            await said.after()
    await w.idle()
    check("nothing runs after the cancel", len(w.journal()) == before)
    if what == "a_step":
        await stands(w, "verify", run, LIMIT_CANCELLED)


many(_taken_away, ("a_typed_message",), ("a_step",))


async def _ended_while_its_step_ran(which: str, w: World) -> None:
    """Then nothing waits for the limit that step ran into: it leaves no retry, and
    nobody is told to tap Continue for a chain that is gone."""
    hangs = [["gate"], *LIMIT]
    if which == "at_the_first_try":
        w.cli(plan(), *upto("verify"), hangs)
        w.say("100", "ship it")
    else:
        await limited(w, *upto("verify"))
        for _ in (2, 3):
            await over(w, LIMIT)
        w.cli(hangs)
        w.limit_over()
        await w.retry_pass(wait=False)
    await w.hanging(1)
    [sid] = chains(w)
    w.store.clear_chain_state(sid)
    w.open_gate()
    await w.idle()
    run = w.runs()[-1]
    check("no try is left, or there would be", run.limit_gave_up == (which == "at_the_last_try"))
    check("no chain came back", not chains(w), chains(w))
    check("no retry is planned", not run.cooldown_retry_at and not run.cooldown_channel_id)
    check("no word of steps that are kept", not w.messenger.says("tap Continue"),
          list(w.messenger.shown.values())[-2:])
    check("and nobody is called for it", not called(w))
    await quiet(w)


many(_ended_while_its_step_ran, ("at_the_first_try",), ("at_the_last_try",))


async def in_another_thread(w: World) -> None:
    """A retry by hand of a chain's step, from a thread the chain is not in."""
    run = await limited(w, *upto("verify"))
    before = len(w.journal())
    w.limit_over()
    w.cli([["say", "nobody should read this"]])
    ctx = w.bot.ctx("101")
    check("it starts nothing", await instance_cmds._start_retry(ctx, run, None) is None)
    check("and says where to go", w.messenger.says("a chain that waits in <#100>"),
          list(w.messenger.shown.values())[-1])
    check("no run came of it", len(w.journal()) == before)
    waits(w, "verify", run)


in_another_thread.threads = {"100": None, "101": None}
case(in_another_thread)


# --- The retry itself goes wrong, and accounts that are signed out ---------------------

@case
async def no_run_left_to_go_on_from(w: World) -> None:
    """The chain cannot go on by itself. It says so once and is not tried every minute."""
    run = await limited(w, *upto("verify"))
    for other in list(w.store._instances):
        if other != run.id:
            del w.store._instances[other]
    before = len(w.journal())
    await over(w)
    check("nothing ran", len(w.journal()) == before)
    waits(w, "verify", run, LIMIT_FAILED)
    await quiet(w)
    said = [t for t in w.messenger.shown.values() if limit_wait._WHY[LIMIT_FAILED] in t]
    check("the thread says it, once", len(said) == 1, said)


async def _broken(where: str, w: World) -> None:
    """An error is no reason to lose the chain, and it is not tried every minute."""
    run = await limited(w, *upto("verify"))
    before = len(w.journal())

    async def boom(*_a, **_kw):
        raise RuntimeError("a stand-in for a fault of the bot's own")
    target = {"before_the_step": (chain_again, "after_limit"), "in_the_step": (chain_runner, "on_verify"),
              "without_a_bot": (chain_again, "after_limit")}[where]
    with patch.object(*target, boom):
        if where == "without_a_bot":
            await app._do_cooldown_retry(w.store, w.runner, run, None, set())
            check("nobody can be told, but the list has it", meta(w).get("reason") == LIMIT_FAILED)
            await limit_wait.tell(w.messenger, w.store, "100", next(iter(chains(w))))
        else:
            await over(w)
    check("no run came of it", len(w.journal()) == before, len(w.journal()) - before)
    if where != "without_a_bot":
        check("whoever started it is called", called(w))
    await stands(w, "verify", run, LIMIT_FAILED)


many(_broken, ("before_the_step",), ("in_the_step",), ("without_a_bot",))


@case
async def a_typed_message_whose_retry_breaks(w: World) -> None:
    """No chain waits for it. Its planned retry goes, or it is tried every minute."""
    w.cli(LIMIT)
    w.say("100", "a question")
    await w.idle()
    [run] = w.runs()
    with patch.object(w.store, "clone_instance_for_rerun", side_effect=RuntimeError("a stand-in")):
        await over(w)
    check("no retry is planned any more", not run.cooldown_retry_at and not run.cooldown_channel_id)
    await quiet(w)
    check("no run came of it", len(w.runs()) == 1, len(w.runs()))


@case
async def an_account_that_is_signed_out(w: World) -> None:
    """The bot plans the same retry for it. It waits the same way, and none of the
    texts calls it a usage limit."""
    run = await limited(w, *upto("verify"))
    [account] = w.accounts
    key = Path(account, ".credentials.json")
    good, before, old = key.read_text(), len(w.journal()), set(w.messenger.shown)
    w.limit_over()
    key.write_text("{}")
    w.runner._auth_dead.add(account)
    w.runner._set_account_cooldown(account, datetime.now(timezone.utc) + timedelta(days=1))
    for tries in (2, 3):
        run.cooldown_retry_at = "2020-01-01T00:00:00+00:00"
        await w.retry_pass()
        run = w.runs()[-1]
        check(f"try {tries} of the step", run.cooldown_retries == tries, run.cooldown_retries)
        check("its card says what is wrong", w.messenger.says("Every Claude account is signed out"))
        waits(w, "verify", run)
    run.cooldown_retry_at = "2020-01-01T00:00:00+00:00"
    await w.retry_pass()
    run = w.runs()[-1]
    said = [t for mid, t in w.messenger.shown.items() if mid not in old]
    check("nothing speaks of a limit", said and not [t for t in said if "limit" in t.lower()], said)
    check("no CLI was started for any of it", len(w.journal()) == before)
    key.write_text(good)
    w.runner._auth_dead.discard(account)
    w.store.drop_account_alert(account)
    await stands(w, "verify", run, LIMIT_MAX)


@case
async def one_account_full_and_the_other_signed_out(w: World) -> None:
    other = w.accounts[1]
    Path(other, ".credentials.json").write_text("{}")
    run = await limited(w, *upto("verify"))
    waits(w, "verify", run)
    before = len(w.journal())
    await over(w, VERIFY, *after("verify"))
    ran = w.journal()[before:]
    check("it goes on on the one that works", {j["account"] for j in ran} == {w.accounts[0]}, ran[:1])
    check("no step ran twice", len(ran) == 1 + len(after("verify")), len(ran))
    merged_once(w)

one_account_full_and_the_other_signed_out.accounts = 2


@case
async def pay_per_use_is_not_offered_to_a_chain(w: World) -> None:
    """It starts the bare prompt on another bill, and a chain could not read that."""
    def offered() -> list[str]:
        return [b.callback_data for rows in w.messenger.buttons.values() for row in rows for b in row
                if b.callback_data.startswith("continue_ppu")]
    with patch.object(config, "API_FALLBACK_ENABLED", True):
        await limited(w)
        check("not for the reviewer, with a session of its own", not offered(), offered())
        await over(w, CHECK, LIMIT)
        check("nor for the build", not offered(), offered())
        w.cli(LIMIT)
        w.limit_over()
        w.say("101", "a question")
        await w.idle()
        check("a run outside a chain has it as ever", offered() == [f"continue_ppu:{w.runs()[-1].id}"],
              offered())
        # A card from before this change can still have the button.
        run = next(i for i in w.runs(O.BUILD))
        w.limit_over()
        before = len(w.journal())
        w.cli(BUILD, *after("build"))
        w.tap("100", "continue_ppu", run.id)
        await w.idle()
    ran = w.journal()[before:]
    check("on an old card it lets the chain go on, on the accounts there are",
          len(ran) == 1 + len(after("build")) and {j["account"] for j in ran} == set(w.accounts), len(ran))
    merged_once(w)

pay_per_use_is_not_offered_to_a_chain.threads = {"100": None, "101": None}


@case
async def what_the_app_is_given(w: World) -> None:
    """A usage wait with its time, and nothing to tap until the wait is off."""
    def seen():
        return capture.take(store=w.store, runner=w.runner, forum_projects=w.bot._forums.forum_projects,
                            now=time.time())
    run = await limited(w, *upto("verify"))
    [sid] = chains(w)
    now = seen()
    [held] = now.held
    check("it is held by a usage limit", (held.id, held.thread_id, held.why) == (run.id, "100", "usage"), held)
    check("with the time it goes on", abs(held.until - datetime.fromisoformat(
        run.cooldown_retry_at).timestamp()) < 1, held.until)
    check("the chain is no paused one yet", sid in now.chained and sid not in now.paused, now.paused)
    braked = usage_brake.Decision(
        True, "the week is nearly used up", lifts_at=datetime.now(timezone.utc) + timedelta(days=2))
    due = run.cooldown_retry_at
    run.unattended, run.cooldown_retry_at = True, datetime.now(timezone.utc).isoformat()
    with patch.object(usage_brake, "holding_now", lambda _store: braked):
        [held] = seen().held
    check("the weekly brake is not what holds it", held.why == "usage", held)
    run.unattended, run.cooldown_retry_at = False, due
    await taps.parked_run(w.bot, run.id, start=False).after()
    now = seen()
    check("after a cancel it is, and nothing is held", now.paused == {sid: run.id} and not now.held, now.held)
    can = offers.for_thread(now, resting.sort_out(now), "100", None).can
    check("the app offers Continue, as the thread says, and no retry beside the chain",
          can.get("continue") == run.id and "retry" not in can, can)
    w.limit_over()
    await tap(w, "continue_autopilot", VERIFY, *after("verify"))
    now = seen()
    check("and in the end neither", not now.paused and not now.held and not now.chained)
    merged_once(w)


@case
async def whatever_sets_the_status_keeps_the_step(w: World) -> None:
    """Both setters write the chain's meta anew. What a step that runs again needs has
    to come through each of them, and the next step starts without it."""
    store = w.store
    store.set_autopilot_chain("s", ["verify", "done"], source="q-1", stopped_run="q-2", tries=2)
    for status, reason in (("paused", "gate"), ("running", None)):
        store.set_autopilot_chain_status("s", status, reason=reason)
        now = store.get_autopilot_chain_meta("s")
        check(f"set to {status} it still knows its source and its tries",
              (now.get("source"), now.get("tries")) == ("q-1", 2), now)
    store.set_autopilot_chain("s", ["done"], source="q-3")
    now = store.get_autopilot_chain_meta("s")
    check("the next step has its own source and no tries",
          now.get("source") == "q-3" and not {"tries", "stopped_run", "reason"} & set(now), now)


# --- A planned retry is kept, however many runs come after it --------------------

def crowd(w: World) -> int:
    """More finished runs after it than the registry keeps, and its clean-up."""
    now = datetime.now(timezone.utc).isoformat()
    for n in range(w.store._max_retained + 10):
        run = Instance(f"q-9{n:04d}", None, InstanceType.QUERY, "x", "", "",
                       InstanceStatus.COMPLETED, created_at=now)
        w.store._instances[run.id] = run
    return w.store.archive_old()


THREE = PHASES.format(gate="mechanical").replace(
    "\n```\n", "\n- id: three | title: The last bit | gate: mechanical\n```\n")


async def _outlives(where: str, w: World) -> None:
    """The weekly limit can be days away, and a day can bring 250 runs."""
    if where == "phase":
        # The last one goes on from the second, in the first one's branch and folder.
        run = await limited(w, CHECK, BUILD, TWO, last=LIMIT, extra=THREE)
    else:
        run = await limited(w, *upto("verify"))
    if where == "after_a_cancel":
        await taps.parked_run(w.bot, run.id, start=False).after()
    [sid] = chains(w)
    first, source, before = w.runs(O.BUILD)[0], meta(w)["source"], len(w.journal())
    reports = [Path(w.store.get_instance(i).result_file) for i in (first.id, source)]
    check("the clean-up has something to do", crowd(w) >= 10)
    kept = {run.id, source, first.id} if where == "phase" else {run.id, source}
    check("it leaves the run that waits and those it goes on from",
          kept <= {i.id for i in w.runs()}, kept - {i.id for i in w.runs()})
    check("with their reports", where != "phase" or all(r.exists() for r in reports), reports)
    await cut(w, "kill_all")
    await w.resume_chains()
    await w.idle()
    check("a restart does not start it before its time", len(w.journal()) == before)
    check("nor clean up its branch", bool(git(w.repo, "branch", "--list", first.branch)), first.branch)
    if where == "after_a_cancel":
        w.limit_over()
        await tap(w, "continue_autopilot", VERIFY, *after("verify"))
    else:
        await over(w, *([[["write", "c.txt", "c\n"], ["commit", "Three"], ["say", "Three."]],
                         *after("build")] if where == "phase" else [VERIFY, *after("verify")]))
    if where == "phase":
        check("all three phases land", [in_master(w, x) for x in ("Add a", "Two", "Three")] == [1, 1, 1])
    at_home(w, before)
    merged_once(w)


many(_outlives, ("phase",), ("verify",), ("after_a_cancel",))


@case
async def a_typed_message_outlives_them_too(w: World) -> None:
    w.cli(LIMIT)
    w.say("100", "a question")
    await w.idle()
    [run] = w.runs()
    crowd(w)
    check("the planned retry is still there", bool(w.store.get_instance(run.id)))
    await w.stop()
    w.boot()
    await over(w, [["say", "The answer."]])
    check("and is answered in the end", bool(w.messenger.says("The answer.")))
    crowd(w)
    check("after which it is a run like any other", w.store.get_instance(run.id) is None)


if __name__ == "__main__":
    sys.exit(run_cases(CASES, sys.argv[1:]))
