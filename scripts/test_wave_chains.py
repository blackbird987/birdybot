"""A spawned session with a build chain of its own, and what its parent hears of it.

The parent hears once, when nothing of the child is still to come, and then how the
whole chain ended. Real /spawn, real chain runner, real retry loop, real wave, real
git, on the small bot of scripts/_cut_off_world.py: only the CLI and Discord are
stand-ins. Every state a child can be in, without a chain runner, is in
scripts/test_orchestrator_join.py.

    python scripts/test_wave_chains.py            # all
    python scripts/test_wave_chains.py limit      # those with "limit" in the name

What must hold is written down in docs/design/spawn-wave-join.md.
"""

from __future__ import annotations

import _bootstrap  # noqa: F401  -- relaunches under .venv if deps are missing

import asyncio
import logging
import re
import sys
from datetime import datetime, timedelta
from functools import partial, update_wrapper
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from _cut_off_world import Bot, World, check, git, run_cases  # noqa: E402
from test_cut_off_chains import (  # noqa: E402
    BUILD, CHECK, HANG, PHASES, RECAP, STEPS, O, after, chains, cut, plan,
)

from bot import config  # noqa: E402
from bot.claude.types import LIMIT_WAIT  # noqa: E402
from bot.discord import orchestrator, spawn_colors  # noqa: E402
from bot.discord.forums import ForumManager, ThreadInfo  # noqa: E402
from bot.engine import commands, steering  # noqa: E402
from bot.engine.pending import Own  # noqa: E402
from bot.scheduler import Scheduler  # noqa: E402

config.ORCH_AUTO_RESUME = True
config.ORCH_WAVE_TIMEOUT_MIN = 45

LIMIT = [["limit"]]
CASES: list = []


# --- What Discord does for a spawned session ----------------------------------

async def _new_thread(self: ForumManager, repo: str, *, session_id=None, topic="", **_kw):
    threads = self._forum_projects[repo].threads
    tid = str(max(map(int, threads)) + 1)
    threads[tid] = ThreadInfo(thread_id=tid, session_id=session_id, topic=topic, origin="spawn")
    self.save_forum_map()
    return SimpleNamespace(id=int(tid), guild=None)


async def _nothing(*_a, **_kw) -> None:
    return None


ForumManager.get_or_create_session_thread = _new_thread
spawn_colors.assign_slot = _nothing
Bot._try_apply_tags_after_run = _nothing
orchestrator._parent_is_alive = lambda _bot, _parent: True


class _Errors(logging.Handler):
    """A look at a wave never raises, it logs. So a check that nothing was said could
    pass because the look went wrong."""

    def __init__(self) -> None:
        super().__init__(logging.ERROR)
        self.rows: list[str] = []

    def emit(self, record: logging.LogRecord) -> None:
        self.rows.append(self.format(record))


ERRORS = _Errors()
logging.getLogger("bot").addHandler(ERRORS)
logging.getLogger("bot").setLevel(logging.ERROR)
logging.getLogger("bot").propagate = False


def _add(fn, name: str) -> None:
    async def run(w: World) -> None:
        ERRORS.rows.clear()
        await fn(w)
        check("the bot logged no error", not ERRORS.rows, "\n".join(ERRORS.rows)[-2000:])
    run.__name__ = name
    CASES.append(run)


def case(fn):
    _add(fn, fn.__name__)
    return fn


def many(fn, *rows) -> None:
    for row in rows:
        _add(update_wrapper(partial(fn, *row), fn), "_".join([fn.__name__.strip("_"), *row]))


# --- A family -----------------------------------------------------------------

def brief(n: int) -> str:
    return (f'[BOT_CMD: /spawn repo=proj title="Child {n}" mode=build]\n'
            f"~~~spawn\nBrief number {n}.\n~~~\n")


async def spawn(w: World, *runs: list, children: int = 1) -> None:
    """The session in thread 100 starts its children, in threads 101 and up. *runs*
    is what they do, in the order in which their CLI runs begin."""
    w.cli([["say", "I will split it up.\n" + "\n".join(brief(n + 1) for n in range(children))]],
          *runs)
    w.say("100", "do all of it")


def parent_run(w: World):
    return w.runs()[0]


def told(w: World) -> list[str]:
    """What is posted for the parent: progress, the end of the wave, late reports."""
    return [t for t in w.messenger.shown.values()
            if re.match(r"\W*(Spawn wave|Late report|Child \")", t)]


def heard(w: World) -> list[str]:
    """What woke the parent's session, after the message that started it all."""
    first = w.journal()[0]
    return [j["prompt"] for j in w.journal()[1:] if j["resume"] == first["session"]]


def under(w: World, text: str) -> list:
    """The buttons under a message."""
    return [b for mid, shown in w.messenger.shown.items() if shown == text
            for row in w.messenger.buttons[mid] for b in row]


def nothing_yet(w: World, when: str) -> None:
    check(f"the parent hears nothing {when}", not told(w) and not heard(w), told(w) + heard(w))


def older(w: World, minutes: int) -> None:
    """The wave was started that much longer ago."""
    run = parent_run(w)
    for field in ("created_at", "finished_at"):
        at = datetime.fromisoformat(getattr(run, field)) - timedelta(minutes=minutes)
        setattr(run, field, at.isoformat())
    w.store.update_instance(run, critical=True)


async def until(done) -> None:
    for _ in range(2000):
        if done():
            return
        await asyncio.sleep(0.01)
    raise AssertionError("it does not come to that")


async def sweep(w: World, *, beside: bool = False) -> None:
    """What the bot does every five minutes. *beside* a run that stays at work."""
    await orchestrator.sweep_stale_waves(w.bot)
    await (asyncio.sleep(0.3) if beside else w.idle())


def child(w: World, thread: str = "101") -> orchestrator.ChildState:
    return orchestrator._child_state(w.bot, thread)


def merge_sha(w: World) -> str:
    return git(w.repo, "log", "--merges", "--format=%h", "-1", "master")


def merged(w: World) -> str:
    return f"merged into master as {merge_sha(w)}"


def once(w: World, head: str, *words: str) -> str:
    """The parent heard one thing in all, in its thread and in its session."""
    check("it is posted once", len(told(w)) == 1 and head in told(w)[0], told(w))
    check("and wakes the parent once", len(heard(w)) == 1, heard(w))
    prompt = heard(w)[-1] if heard(w) else ""
    for word in (head, *words):
        check(f"the parent reads: {word}", word in prompt, prompt[:1500])
    return prompt


def files(prompt: str) -> dict[str, str]:
    """The reports it is given, by name, as they are on the disk now."""
    named = dict(re.findall(r"^\s+([\w ]+): (/\S+\.md)$", prompt, re.M))
    return {name: Path(path).read_text() if Path(path).exists() else "gone"
            for name, path in named.items()}


def with_its_reports(prompt: str) -> None:
    got = files(prompt)
    for name, words in (("First answer", "I will build it."), ("Build", "Built."),
                        ("Final check", "RESULT: pass")):
        check(f"with the report of the {name.lower()}", words in got.get(name, ""),
              {k: v[:200] for k, v in got.items()})


# --- The chain it asks for ----------------------------------------------------

GATED = [*BUILD[:2], ["gate"], BUILD[2]]


@case
async def a_chain_from_its_first_answer(w: World) -> None:
    """The fault this is about: the first answer was taken for the end."""
    await spawn(w, plan(), CHECK, GATED, *after("build"))
    await w.hanging()
    nothing_yet(w, "while the build is at work")
    check("the child is at work", child(w).state == "running", child(w))
    older(w, 50)
    await sweep(w, beside=True)
    nothing_yet(w, "after its 45 minutes either, the child is not gone")
    w.open_gate()
    await w.idle()
    prompt = once(w, "Spawn wave complete: 1/1 children back", merged(w))
    with_its_reports(prompt)
    check("the chain ran to its end", not chains(w) and len(w.runs(O.RELEASE)) == 1, chains(w))
    await sweep(w)
    check("and nothing comes after it", len(told(w)) == len(heard(w)) == 1, told(w))


@case
async def a_chain_next_to_a_plain_child(w: World) -> None:
    """One line when the other one is done, and none for each step of the chain."""
    await spawn(w, plan(), [["say", "Nothing to build."]], CHECK, GATED, *after("build"),
                children=2)
    await w.hanging()
    check("one line says that the other one is back", len(told(w)) == 1 and "1/2" in told(w)[0], told(w))
    check("the parent sleeps on", not heard(w), heard(w))
    w.open_gate()
    await w.idle()
    check("no line for a step", len(told(w)) == 2, told(w))
    check("then it wakes, once", len(heard(w)) == 1, heard(w))
    check("with both, and how the chain ended", "Spawn wave complete: 2/2 children back" in heard(w)[0]
          and merged(w) in heard(w)[0], heard(w))


@case
async def the_owner_interrupts_a_child(w: World) -> None:
    """What ``steering.may_interrupt`` says about it: the parent hears of the answer to
    the owner's message, and nothing of the run that made room for it."""
    await spawn(w, [HANG])
    await w.hanging()
    can = steering.may_interrupt(steering.Bot(w.store, w.runner, w.messenger), "101",
                                 w.bot.info("101").session_id)
    check("it says that another session waits", any("Another session waits" in t for t in can.lost), can.lost)
    w.cli([["say", "Done it your way."]])
    ctx = w.bot.ctx("101")
    ctx.own, ctx.interrupt_now = Own("do it another way"), True
    await commands.on_text(ctx, "do it another way")
    await w.bot._after_turn(ctx, "101")
    await w.idle()
    prompt = once(w, "1/1 children back", "Done it your way.")
    check("not that it was stopped", "KILLED" not in prompt, prompt[:1500])


@case
async def a_chain_by_a_button_in_an_open_wave(w: World) -> None:
    """The owner starts it on the child's answer, while another child is at work."""
    await spawn(w, [["say", "Here is what I would build."]], [["gate"], ["say", "Looked at it."]],
                children=2)
    await w.hanging()
    [first] = [r for r in w.runs()[1:] if r.finished_at]
    w.cli(*STEPS.values(), RECAP)
    w.tap(first.channel_id, "build_and_ship", first.id)
    await until(lambda: w.runs(O.RELEASE) and not chains(w))
    check("the chain is merged, and the parent sleeps on", bool(merge_sha(w)) and not heard(w), heard(w))
    w.open_gate()
    await w.idle()
    check("it wakes once, for both", len(heard(w)) == 1
          and "Spawn wave complete: 2/2 children back" in heard(w)[0], heard(w))
    check("and reads how the chain ended", merged(w) in heard(w)[0], heard(w))


@case
async def a_chain_by_a_button_after_the_wave(w: World) -> None:
    """The parent has heard about this child. What the owner starts there is theirs."""
    await spawn(w, [["say", "Here is what I would build."]])
    await w.idle()
    once(w, "Spawn wave complete: 1/1 children back", "Here is what I would build.")
    w.cli(*STEPS.values(), RECAP)
    w.tap("101", "build_and_ship", w.runs()[1].id)
    await w.idle()
    await sweep(w)
    check("the chain is merged", bool(merge_sha(w)) and not chains(w), chains(w))
    check("and starts no new report", len(told(w)) == len(heard(w)) == 1, told(w))


async def due(w: World, thread: str = "101", *, busy: bool = False) -> None:
    """Its timer is due: the scheduler's own way of letting one go off, without the wait.
    With *busy* somebody is at work in the thread, and it tries again a minute later."""
    async def on_wake(channel_id: str, prompt: str, *, owner_started: bool = False) -> str:
        if busy:
            return "busy"
        check("a timer that goes off is no longer still to come",
              not orchestrator._still_to_come(w.bot, thread))
        await w.bot._replay_to_thread(channel_id, prompt + config.UNATTENDED_TURN_PROTOCOL,
                                      source="wake", owner_started=owner_started)
        return "done"

    [timer] = w.store.one_shot_wakes(thread)
    w.go(Scheduler(w.store, w.runner, on_wake=on_wake)._fire_wake(timer), "timer")
    await w.idle()
    check("no timer is noted as going off any more", not w.store.firing_wakes, w.store.firing_wakes)


@case
async def a_timer_of_its_own(w: World) -> None:
    """The answer that sets it is not the end, the timer is stored before the parent is
    told. A turn that leaves nothing behind gets one nudge, which is a timer too."""
    await spawn(w, [["say", "It is still going.\n[BOT_CMD: /wake delay=60]\n~~~wake\nLook again.\n~~~"]])
    await w.idle()
    nothing_yet(w, "while the child has a timer")
    await due(w, busy=True)
    await sweep(w)
    nothing_yet(w, "when the timer comes at a bad moment and tries again")
    w.cli([["say", "I will look at it once more."]])
    await due(w)
    nothing_yet(w, "while the child gets a nudge")
    w.cli([["say", "It went well.\n[TURN_COMPLETE]"]])
    await due(w)
    once(w, "Spawn wave complete: 1/1 children back", "It went well.")


@case
async def a_check_that_found_nothing_new(w: World) -> None:
    """The last run of a child can be a check without news. The child is finished all
    the same, and what the parent hears is its last answer, not that check."""
    await spawn(w, [["say", "The answer is 42.\n[BOT_CMD: /wake delay=60]\n~~~wake\nLook again.\n~~~"]],
                [["say", f"Looked, no change.\n{config.NOTHING_NEW_SENTINEL}"]])
    await w.idle()
    nothing_yet(w, "while the child has a timer")
    await due(w)
    check("the check was quiet", any(i.nothing_new for i in w.runs()))
    check("the parent hears once", len(heard(w)) == 1, heard(w))
    [text] = heard(w)
    check("with the answer", "The answer is 42." in text and "Looked, no change" not in text, text)
    await sweep(w)
    check("and not again", len(heard(w)) == 1, heard(w))


# --- Cut off, and going on ----------------------------------------------------

async def _restart(how: str, w: World) -> None:
    """The bot stops in the middle of the build, and the chain goes on after it."""
    await spawn(w, plan(), CHECK, [["write", "a.txt", "a\n"], HANG])
    await w.hanging()
    await cut(w, how)
    nothing_yet(w, "from a bot that stops")
    older(w, 50)
    await sweep(w)
    nothing_yet(w, "before the chain has begun again")
    w.cli(BUILD, *after("build"))
    await w.resume_chains()
    await w.idle()
    with_its_reports(once(w, "Spawn wave complete: 1/1 children back", merged(w)))


many(_restart, ("kill_all",), ("systemd",), ("crash",))


@case
async def the_restart_takes_two_hours(w: World) -> None:
    """The build ends while the bot waits for a restart. The review is for the next bot,
    and until then nobody has the chain in hand."""
    await spawn(w, plan(), CHECK, [*BUILD[:-1], ["gate"], BUILD[-1]])
    await w.hanging()
    w.runner._draining = True
    w.open_gate()
    await w.idle()
    check("the review is still to do", [c[0] for c in chains(w).values()] == ["review_code"], chains(w))
    older(w, 50)
    await sweep(w)
    nothing_yet(w, "while the bot waits for the restart")
    await w.stop()
    (w.dir / "gate").unlink()
    w.boot()
    w.cli(STEPS["review_code"], *after("review_code"))
    await w.resume_chains()
    await w.idle()
    with_its_reports(once(w, "Spawn wave complete: 1/1 children back", merged(w)))


async def _given_up(how: str, w: World) -> None:
    """Cut off twice in a row, so the chain is over. A bot that stops says so itself, and
    the parent's turn waits for the next one. After a crash only the sweep can see it."""
    await spawn(w, plan(), CHECK, [HANG])
    await w.hanging()
    await cut(w, how)
    w.cli([HANG])
    w.go(w.resume_chains())
    await w.hanging(2)
    nothing_yet(w, "while the build goes on")
    await cut(w, how)
    await w.resume_chains()
    await w.idle()
    check("the chain is given up", not chains(w), chains(w))
    if how == "crash":
        nothing_yet(w, "from the chain, which no runner ended")
        await sweep(w)
    else:
        check("its turn waits in the queue", [e["source"] for e in w.queue()] == ["wave_resume"],
              w.queue())
        await w.release_all()
    once(w, "Spawn wave complete: 1/1 children back", "FAILED", "stopped at build")
    await sweep(w)
    check("and nothing comes after it", len(told(w)) == len(heard(w)) == 1, told(w))


many(_given_up, ("kill_all",), ("crash",))


async def _limit(where: str, w: World) -> None:
    """The account is full. The child waits for that, for however long it takes."""
    if where == "in_its_build":
        await spawn(w, plan(), CHECK, LIMIT)
        rest, ends = [GATED, *after("build")], merged
    else:
        await spawn(w, LIMIT)
        rest, ends = [[["gate"], ["say", "The answer.\n[TURN_COMPLETE]"]]], lambda _w: "The answer."
    await w.idle()
    nothing_yet(w, "when the limit is hit")
    run = w.runs()[-1]
    check("the run goes on by itself", bool(run.cooldown_retry_at), run.error)
    if where == "in_its_build":
        check("the chain waits for the limit", [w.store.get_autopilot_chain_meta(s)["reason"]
                                                for s in chains(w)] == [LIMIT_WAIT])
    older(w, 7 * 60)
    await sweep(w)
    nothing_yet(w, "in the 7 hours it waits")
    check("no end of the wait is noted yet", w.bot.info("101").brake_released_at is None)
    w.cli(*rest)
    w.limit_over()
    await w.retry_pass(wait=False)
    check("the end of the wait is noted, the clocks count from there",
          bool(w.bot.info("101").brake_released_at), w.bot.info("101"))
    await sweep(w, beside=True)
    nothing_yet(w, "just after it")
    w.open_gate()
    await w.idle()
    once(w, "Spawn wave complete: 1/1 children back", ends(w))


many(_limit, ("in_its_build",), ("in_its_first_answer",))


# --- Waiting for the owner ------------------------------------------------------

async def _owner(how: str, w: World) -> None:
    """The chain stands still for the owner. The parent hears that after 45 minutes,
    and once more when it is over, however it ends."""
    await spawn(w, plan(PHASES.format(gate="risk")), CHECK, BUILD)
    await w.idle()
    build = w.runs(O.BUILD)[-1]
    nothing_yet(w, "when the chain stops for the owner")
    check("the child waits for the owner", child(w).state == "paused", child(w))
    older(w, 50)
    await sweep(w)
    await sweep(w)
    check("then it is said, once", len(told(w)) == 1, told(w))
    for word in ("Spawn wave released early: 0/1 children back", "WAITING FOR THE OWNER", "at build"):
        check(f"with the words: {word}", word in told(w)[0], told(w)[0])
    check("and going on without the child is the owner's tap",
          not heard(w) and "Resume parent" in [b.label for b in under(w, told(w)[0])], heard(w))

    two = [["write", "b.txt", "b\n"], ["commit", "Two"], ["say", "Two is in."]]
    if how == "continue":
        w.cli(two, *after("build"))
        w.tap("101", "continue_autopilot", build.id)
    else:
        w.cli(RECAP)
        w.tap("101", how, build.id)
    await w.idle()
    if how != "continue":  # which needs no sweep, the runner tells it
        await sweep(w)
    check("the chain is over", not chains(w), chains(w))
    check("one late report follows", len(told(w)) == 2 and len(heard(w)) == 1, told(w) + heard(w))
    for word in ('Late report: child "Child 1" finished after its wave closed',
                 "discarded" if how == "discard" else merged(w)):
        check(f"the parent reads: {word}", word in heard(w)[-1], heard(w)[-1])
    await sweep(w)
    check("and nothing comes after it", len(told(w)) == 2 and len(heard(w)) == 1, told(w) + heard(w))


many(_owner, ("continue",), ("merge",), ("discard",))


@case
async def only_the_merge_was_left(w: World) -> None:
    """A merge has no run of its own that could tell the parent. The chain's end does,
    without a sweep."""
    at_merge = asyncio.Event()

    async def held(*_a, **_kw):
        at_merge.set()
        await asyncio.Event().wait()

    w.runner.merge_branch = held
    await spawn(w, plan(), *STEPS.values())
    await asyncio.wait_for(at_merge.wait(), 40)
    await cut(w, "crash")
    check("the chain stands at its merge", list(chains(w).values()) == [["merge"]], chains(w))
    nothing_yet(w, "of a merge that was cut off")
    w.cli(RECAP)
    await w.resume_chains()
    await w.idle()
    with_its_reports(once(w, "Spawn wave complete: 1/1 children back", merged(w)))


@case
async def a_build_that_fails(w: World) -> None:
    await spawn(w, plan(), CHECK, [["write", "a.txt", "a\n"], ["fail", "boom"]])
    await w.idle()
    once(w, "Spawn wave complete: 1/1 children back", "FAILED", "stopped at build")


if __name__ == "__main__":
    sys.exit(run_cases(CASES, sys.argv[1:]))
