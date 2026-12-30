"""A stop, a kill or a crash of the bot in the middle of a chain.

Every chain here starts the way the owner starts one: a turn ends with a /chain
directive and the chain's own steps do the rest, in a real repo with real worktrees
(scripts/_cut_off_world.py). Single turns are in scripts/test_cut_off.py.

    python scripts/test_cut_off_chains.py            # all
    python scripts/test_cut_off_chains.py release    # those with "release" in the name

What must hold is written down in docs/design/drain-queue.md.
"""

from __future__ import annotations

import _bootstrap  # noqa: F401  -- relaunches under .venv if deps are missing

import asyncio
import sys
from functools import partial, update_wrapper
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from _cut_off_world import World, check, git, run_cases  # noqa: E402

from bot import config  # noqa: E402
from bot.claude.types import InstanceOrigin, InstanceStatus  # noqa: E402
from bot.discord import orchestrator  # noqa: E402
from bot.engine import waiting  # noqa: E402

O = InstanceOrigin
COMPLETED = InstanceStatus.COMPLETED
CARRY_ON = config.CUT_OFF_NOTE[:60]
HANG = ["hang"]

PHASES = """
```phase-plan
- id: one | title: The first half | gate: {gate} | reason: look at it
- id: two | title: The second half | gate: mechanical
```
"""


def plan(extra: str = "") -> list:
    return [["say", "I will build it.\n" + extra + "\n[BOT_CMD: /chain preset=ship]\n"
             "~~~plan\nAdd a.txt.\n\nPrior attempts: none found\n~~~"]]


CHECK = [["say", "Fine.\n\n```review-status\nNEEDS_REVISION: no\n```"]]
BUILD = [["write", "a.txt", "a\n"], ["commit", "Add a"], ["say", "Built."]]
REVIEW = [["say", "No issues.\n\n```review-status\nNEEDS_REVISION: no\n```"]]
VERIFY = [["say", "```verify\nRESULT: pass\nACTIONS_TESTED: a\nENDPOINTS_USED: b\nSUMMARY: works\n```"]]
DONE = [["say", "Wrapped up."]]
RELEASE = [["say", "Nothing to release."]]
RECAP = [["say", "ok"]]
#: The CLI runs of a ship chain, in order. No verify_release: DONE commits nothing.
STEPS = {"plan_check": CHECK, "build": BUILD, "review_code": REVIEW, "verify": VERIFY,
         "done": DONE, "release": RELEASE}

CASES: list = []


def case(fn):
    CASES.append(fn)
    return fn


def after(step: str) -> list:
    """The runs of the steps that follow *step*, and the end card's."""
    names = list(STEPS)
    return [STEPS[n] for n in names[names.index(step) + 1:]] + [RECAP]


def upto(step: str) -> list:
    names = list(STEPS)
    return [STEPS[n] for n in names[:names.index(step)]]


async def ship(w: World, *runs: list, extra: str = "", thread: str = "100") -> None:
    """Start a chain in *thread* and wait until its last given run hangs."""
    w.cli(plan(extra), *runs)
    w.say(thread, "ship it")
    await w.hanging(len(w.journal("hang")) + 1)


async def cut(w: World, how: str) -> None:
    """End the bot in the middle of what it does, and start the next one."""
    if how == "crash":
        w.store.save()  # the auto-save of the last minute
        await w.crash()
    else:
        if how == "systemd":
            w.cli_dies()
        await w.stop()
    w.boot()


def chains(w: World) -> dict:
    return w.store.get_all_autopilot_chains()


def complaints(w: World) -> list[str]:
    """What calls for the owner or says that something failed."""
    words = ("needs your attention", "blocked at", "stopped at", "failed", "Exit code",
             "could not", "stopped before")
    return [t for t in w.messenger.shown.values() if any(x in t for x in words)]


def in_master(w: World, subject: str) -> int:
    return git(w.repo, "log", "--format=%s", "master").splitlines().count(subject)


def merged_once(w: World) -> None:
    merges = [s for s in git(w.repo, "log", "--format=%s", "--merges", "master").splitlines()]
    check("the branch is merged, once", len(merges) == 1, merges)
    check("the chain is over", not chains(w), chains(w))
    check("nothing is left in the queue", not w.queue(), w.queue())
    check("no worktree is left behind", not list((w.repo / ".worktrees").glob("t-*")))


# --- Every step, in every way ------------------------------------------------

async def _step(step: str, how: str, w: World) -> None:
    """*step* is cut off, and the chain goes on there and gets to its merge."""
    begun = [["write", "half.txt", "half\n"], HANG] if step == "build" else [HANG]
    await ship(w, *upto(step), begun)
    before = len(w.journal())
    was = w.journal()[-1]
    await cut(w, how)
    run = w.runs()[-1]
    check("the cut-off run waits", run.cut_off == "waiting", (run.origin, run.cut_off, run.error))
    check("the chain stands at that step", [c[0] for c in chains(w).values()] == [step], chains(w))
    check("it is the chain that goes on, not the queue", not w.queue(), w.queue())
    check("nobody is asked for anything", not complaints(w), complaints(w))
    items = [i.kind for i in waiting.collect(w.store)]
    check("nor in the list of what waits for the owner", not items, items)

    w.cli(STEPS[step], *after(step))
    await w.resume_chains()
    await w.idle()
    again = w.journal()[before]
    check("the step runs again in its own worktree", again["cwd"] == was["cwd"], again["cwd"])
    if step == "plan_check":  # a reviewer reads a plan, there is nothing half done
        check("the check starts fresh", CARRY_ON not in again["prompt"])
    else:
        check("it is told that it was cut off", again["prompt"].count(CARRY_ON) == 1)
        check("it goes on in its own conversation", again["resume"] == was["session"],
              (again["resume"], was["session"]))
    later = w.journal()[before + 1:]
    check("the steps after it are not", not [j for j in later if CARRY_ON in j["prompt"]])
    check("no step ran twice after that", len(later) == len(after(step)), len(later))
    if step == "build":
        check("its uncommitted file was still there", "half.txt" in again["dirty"], again["dirty"])
        check("and is in what was built", git(w.repo, "show", "master:half.txt") == "half")
    check("the cut-off run went on", w.store.get_instance(run.id).cut_off == "went_on")
    check("still nobody is asked", not complaints(w), complaints(w))
    merged_once(w)


for _how in ("kill_all", "systemd", "crash"):
    for _name in STEPS:
        _fn = update_wrapper(partial(_step, _name, _how), _step)
        _fn.__name__ = f"{_name}_ended_by_{_how}"
        CASES.append(_fn)


@case
async def the_parent_sees_a_chain_that_goes_on(w: World) -> None:
    await ship(w, CHECK, BUILD, [HANG], thread="101")
    await cut(w, "kill_all")
    child = orchestrator._recorded_child_state(w.bot, "101")
    check("a child whose chain goes on is at work", child.state == "running", child)
    check("and not missing", orchestrator._child_is_live(w.bot, child))
the_parent_sees_a_chain_that_goes_on.threads = {"100": None, "101": None}


# --- Builds --------------------------------------------------------------------

@case
async def build_that_had_committed_already(w: World) -> None:
    """All its work was in before the cut. What is left to do is to say so."""
    await ship(w, CHECK, [["write", "a.txt", "a\n"], ["commit", "Add a"], HANG])
    await cut(w, "kill_all")
    w.cli([["say", "It was finished already."]], *after("build"))
    await w.resume_chains()
    await w.idle()
    check("not taken for an empty build", not complaints(w), complaints(w))
    check("its commit lands once", in_master(w, "Add a") == 1)
    merged_once(w)


@case
async def build_that_does_nothing_at_all(w: World) -> None:
    await ship(w, CHECK, [HANG])
    await cut(w, "kill_all")
    w.cli([["say", "I looked around."]], [["say", "Still nothing."]])
    await w.resume_chains()
    await w.idle()
    check("an empty build is still caught", w.messenger.says("Build stopped before committing"),
          list(w.messenger.shown.values())[-3:])
    check("and nothing is merged", not git(w.repo, "log", "--merges", "--format=%s"))


@case
async def build_whose_worktree_is_gone(w: World) -> None:
    await ship(w, CHECK, [HANG])
    await cut(w, "kill_all")
    lost = w.runs(O.BUILD)[0]
    git(w.repo, "worktree", "remove", "--force", lost.worktree_path)
    git(w.repo, "branch", "-D", lost.branch)
    w.cli(BUILD, *after("build"))
    await w.resume_chains()
    await w.idle()
    fresh = w.runs(O.BUILD)[1]
    check("a new build on a new branch", bool(fresh.id != lost.id and in_master(w, "Add a") == 1))
    check("and the thread is told", w.messenger.says("worktree") and w.messenger.says("gone"),
          list(w.messenger.shown.values()))
    merged_once(w)


# --- Phases ----------------------------------------------------------------------

@case
async def phase_cut_off_twice_waits_for_the_owner(w: World) -> None:
    """Cut off after its first commit, and again after its second. It is not skipped."""
    await ship(w, CHECK, [["write", "a.txt", "a\n"], ["commit", "Half of one"], HANG],
               extra=PHASES.format(gate="mechanical"))
    sid = next(iter(chains(w)))
    head = w.store.get_chain_phases(sid).pre_phase_head
    first = w.runs(O.BUILD)[0]
    await cut(w, "kill_all")
    check("no phase is counted as done", w.store.get_chain_phases(sid).cursor == 0)
    check("nobody is asked for anything", not complaints(w), complaints(w))

    w.cli([["write", "a2.txt", "a\n"], ["commit", "Rest of one"], HANG])
    w.go(w.resume_chains())
    await w.hanging(2)
    again = w.journal()[-1]
    state = w.store.get_chain_phases(sid)
    check("the first phase runs again",
          "The first half" in again["prompt"] and state.cursor == 0, state)
    check("with the note", again["prompt"].count(CARRY_ON) == 1)
    check("on its own branch", again["branch"] == first.branch, (again["branch"], first.branch))
    check("measured from where it began", state.pre_phase_head == head, (state.pre_phase_head, head))
    check("and its place is known by now", state.worktree_path == first.worktree_path, state)

    await cut(w, "kill_all")
    before = len(w.journal())
    await w.resume_chains()
    await w.release_all()
    await w.idle()
    check("it does not run a third time by itself", len(w.journal()) == before)
    check("the chain is paused at that phase", w.store.get_chain_phases(sid).cursor == 0
          and w.store.get_autopilot_chain_meta(sid)["status"] == "paused",
          w.store.get_autopilot_chain_meta(sid))
    check("and says why", w.messenger.says(TWICE))

    w.cli([["write", "a3.txt", "a\n"], ["commit", "End of one"], ["say", "One."]],
          [["write", "b.txt", "b\n"], ["commit", "Two"], ["say", "Two."]], *after("build"))
    w.tap("100", "continue_autopilot", w.runs(O.BUILD)[-1].id)
    await w.idle()
    check("a tap runs that phase again", "The first half" in w.journal()[before]["prompt"])
    for subject in ("Half of one", "Rest of one", "End of one", "Two"):
        check(f"'{subject}' lands once", in_master(w, subject) == 1)
    merged_once(w)


async def _phases_to_the_end(w: World, gate: str, how: str) -> None:
    await ship(w, CHECK, [["write", "a.txt", "a\n"], ["commit", "Half of one"], HANG],
               extra=PHASES.format(gate=gate))
    sid = next(iter(chains(w)))
    first = w.runs(O.BUILD)[0]
    await cut(w, how)
    two = [["write", "b.txt", "b\n"], ["commit", "Two"], ["say", "Two is in."]]
    w.cli([["write", "a2.txt", "a\n"], ["commit", "Rest of one"], ["say", "One is in."]],
          two, *after("build"))
    before = len(w.journal())
    await w.resume_chains()
    await w.idle()
    if gate == "risk":
        check("the gate after the first phase holds", len(w.journal()) == before + 1,
              len(w.journal()) - before)
        check("and says so", w.store.get_chain_phases(sid).paused_at == "post")
        w.tap("100", "continue_autopilot", w.runs(O.BUILD)[-1].id)
        await w.idle()
    ran = w.journal()[before:]
    check("one, then two", "The first half" in ran[0]["prompt"] and "The second half" in ran[1]["prompt"])
    check("both on the first one's branch", {ran[0]["branch"], ran[1]["branch"]} == {first.branch},
          [r["branch"] for r in ran])
    check("only the first has the note", [CARRY_ON in r["prompt"] for r in ran[:2]] == [True, False])
    for subject in ("Half of one", "Rest of one", "Two"):
        check(f"'{subject}' lands once", in_master(w, subject) == 1)
    merged_once(w)


for _gate in ("mechanical", "risk"):
    for _how in ("kill_all", "crash"):
        _fn = update_wrapper(partial(_phases_to_the_end, gate=_gate, how=_how), _phases_to_the_end)
        _fn.__name__ = f"phase_one_{_gate}_{_how}"
        CASES.append(_fn)


@case
async def phase_two_cut_off_after_its_first_commit(w: World) -> None:
    await ship(w, CHECK, BUILD, [["write", "b.txt", "b\n"], ["commit", "Half of two"], HANG],
               extra=PHASES.format(gate="mechanical"))
    sid = next(iter(chains(w)))
    head = w.store.get_chain_phases(sid).pre_phase_head
    was = w.journal()[-1]
    await cut(w, "crash")
    check("the second phase is not done", w.store.get_chain_phases(sid).cursor == 1)
    w.cli([["write", "b2.txt", "b\n"], ["commit", "Rest of two"], ["say", "Two."]], *after("build"))
    before = len(w.journal())
    await w.resume_chains()
    await w.idle()
    again = w.journal()[before]
    check("it runs again on the branch", "The second half" in again["prompt"]
          and again["branch"] == was["branch"] and CARRY_ON in again["prompt"])
    check("it had begun after the first", bool(head))
    for subject in ("Add a", "Half of two", "Rest of two"):
        check(f"'{subject}' lands once", in_master(w, subject) == 1)
    merged_once(w)


@case
async def crash_after_a_phase_and_before_the_next(w: World) -> None:
    """The phase came to its own end, so its commit does count."""
    await ship(w, CHECK, BUILD, [HANG], extra=PHASES.format(gate="mechanical"))
    sid = next(iter(chains(w)))
    state = w.store.get_chain_phases(sid)
    state.cursor, state.pre_phase_head, state.paused_at = 0, git(w.repo, "rev-parse", "master"), None
    w.store.set_chain_phases(sid, state)
    # As it was on disk a moment before: the second run did not exist yet.
    w.store._instances.pop(w.runs(O.BUILD)[1].id)
    await cut(w, "crash")
    w.cli([["write", "b.txt", "b\n"], ["commit", "Two"], ["say", "Two."]], *after("build"))
    before = len(w.journal())
    await w.resume_chains()
    await w.idle()
    check("the first phase is not done over", "The second half" in w.journal()[before]["prompt"])
    merged_once(w)


# --- At most once in a row, and other ends -----------------------------------------

TWICE = "second time in a row"


async def _twice(step: str, how: str, w: World) -> None:
    await ship(w, *upto(step), [HANG])
    await cut(w, how)
    w.cli([HANG])
    w.go(w.resume_chains())
    await w.hanging(2)
    await cut(w, how)
    run = w.runs()[-1]
    check("the second time it stays stopped", run.cut_off == "stopped", (run.cut_off, run.error))
    before = len(w.journal())
    await w.resume_chains()
    await w.release_all()
    await w.idle()
    check("nothing runs a third time", len(w.journal()) == before, len(w.journal()) - before)
    last = list(w.messenger.shown.values())[-4:]
    check("the thread says why", w.messenger.says(TWICE), last)
    check("and calls whoever started the chain",
          [t for t in last if t.startswith("<@u1>") and f"stopped at {step}" in t], last)
    check("the chain is not left running", not chains(w), chains(w))


for _name in ("plan_check", "build", "review_code", "release"):
    for _how in ("kill_all", "crash"):
        _fn = update_wrapper(partial(_twice, _name, _how), _twice)
        _fn.__name__ = f"{_name}_cut_off_twice_by_{_how}"
        CASES.append(_fn)


@case
async def one_cut_in_each_of_two_steps(w: World) -> None:
    """A step that is new work has its own turn at going on."""
    await ship(w, CHECK, [HANG])
    await cut(w, "kill_all")
    w.cli(BUILD, [HANG])
    w.go(w.resume_chains())
    await w.hanging(2)
    await cut(w, "kill_all")
    w.cli(REVIEW, *after("review_code"))
    await w.resume_chains()
    await w.idle()
    check("both went on", [r.cut_off for r in w.runs() if r.cut_off] == ["went_on"] * 2)
    merged_once(w)


@case
async def killed_by_the_owner_as_the_bot_stops(w: World) -> None:
    await ship(w, CHECK, [HANG])
    run = w.runs()[-1]
    w.runner.hold_new_work()
    await w.runner.kill_and_wait(run.id, reason="kill")
    await cut(w, "kill_all")
    before = len(w.journal())
    await w.resume_chains()
    await w.release_all()
    run = w.store.get_instance(run.id)
    check("a Kill stays a Kill", (run.status, run.cut_off) == (InstanceStatus.KILLED, ""),
          (run.status, run.cut_off))
    check("the chain ends with it", len(w.journal()) == before and not chains(w), chains(w))


@case
async def reboot_drain_lets_the_step_finish(w: World) -> None:
    """A reboot waits for running work. The step after it is for the next bot."""
    await ship(w, CHECK, [["write", "a.txt", "a\n"], ["commit", "Add a"], ["gate"]])
    w.runner._draining = True
    w.open_gate()
    await w.idle()
    build = w.runs()[-1]
    check("the build is finished, not cut off", (build.origin, build.status, build.cut_off)
          == (O.BUILD, COMPLETED, ""), (build.origin, build.status, build.cut_off))
    check("the review is still to do", [c[0] for c in chains(w).values()] == ["review_code"], chains(w))
    await cut(w, "kill_all")
    w.cli(REVIEW, *after("review_code"))
    before = len(w.journal())
    await w.resume_chains()
    await w.idle()
    check("the next bot starts with it", w.journal()[before]["cwd"] == build.worktree_path
          and CARRY_ON not in w.journal()[before]["prompt"])
    check("nobody was asked for anything", not complaints(w), complaints(w))
    merged_once(w)


@case
async def chain_started_while_a_reboot_waits(w: World) -> None:
    """The owner says go: the first step starts, the later ones are for the next bot."""
    w.cli([["gate"]])
    w.say("101", "a long job")
    await w.hanging()
    over = w.reboot_waits(20)
    w.cli(plan(), CHECK)
    w.say("100", "ship it")
    for _ in range(500):
        if len(w.journal("end")) >= 2:
            break
        await asyncio.sleep(0.02)
    await asyncio.sleep(0.5)
    steps = [r.origin for r in w.runs() if r.channel_id == "100"]
    check("what was typed and the first step ran, and no more", steps == [O.DIRECT, O.PLAN_CHECK], steps)
    w.open_gate()
    await asyncio.wait_for(over.wait(), 15)
    await w.stop()
    (w.dir / "gate").unlink()
    before = len(w.journal())
    w.boot()
    check("the chain is kept", len(chains(w)) == 1, chains(w))
    check("and nobody was asked for anything", not complaints(w), complaints(w))
    w.cli(*after("plan_check"))
    await w.resume_chains()
    await w.idle()
    check("the next bot does the rest", len(w.journal()) - before == len(after("plan_check")),
          len(w.journal()) - before)
    merged_once(w)


chain_started_while_a_reboot_waits.threads = {"100": None, "101": None}


@case
async def step_that_outlasts_the_wait(w: World) -> None:
    """A step still at work at the limit is stopped, and runs on after the start."""
    await ship(w, CHECK, [["write", "half.txt", "half\n"], HANG])
    await asyncio.wait_for(w.reboot_waits(0.1).wait(), 15)
    await w.stop()
    w.boot()
    check("the build waits", w.runs()[-1].cut_off == "waiting", w.runs()[-1].error)
    w.cli(STEPS["build"], *after("build"))
    await w.resume_chains()
    await w.idle()
    check("nobody was asked for anything", not complaints(w), complaints(w))
    merged_once(w)


@case
async def step_that_dies_in_a_cancelled_drain(w: World) -> None:
    """Nothing stopped this bot, so a dead run is a failure as ever."""
    await ship(w, CHECK, [HANG])
    w.runner._draining = True
    w.cli_dies()
    w.runner.clear_reboots()
    await w.idle()
    run = w.runs()[-1]
    check("it is a failure", (run.status, run.cut_off) == (InstanceStatus.FAILED, ""),
          (run.status, run.cut_off))
    check("and is said", bool(complaints(w)))
    check("the chain ends there", not chains(w), chains(w))


# --- Release, in the five states git can be in ----------------------------------------

BUMP = [["write", "CHANGELOG.md", "# Changelog\n\n## [Unreleased]\n\n## v0.2.0: A\n"],
        ["commit", "v0.2.0: A"]]


async def _release(state: str, scan: str, w: World) -> None:
    steps = {
        "tagged": [*BUMP, ["git", "tag", "v0.2.0"], HANG],
        "untagged": [*BUMP, HANG],
        "dirty": [["write", "CHANGELOG.md", "half\n"], HANG],
        "clean": [HANG],
        "unknown": [*BUMP, HANG],
    }[state]
    await ship(w, *upto("release"), steps)
    run = w.runs(O.RELEASE)[0]
    await cut(w, "crash" if scan == "scan_first" else "kill_all")
    if state == "unknown":
        dot_git = Path(run.worktree_path, ".git")
        dot_git.write_text("gitdir: /nowhere\n")
    before = len(w.journal())
    w.cli(*([RELEASE, RECAP] if state == "clean" else [RECAP]))
    if scan == "scan_first":
        await w.clean_up()
    await w.resume_chains()
    if scan == "scan_last":
        await w.clean_up()
    await w.idle()
    ran = [j for j in w.journal()[before:] if "release" in j["prompt"].lower()
           and CARRY_ON in j["prompt"]]
    shown = list(w.messenger.shown.values())
    if state == "clean":
        check("the release runs again, once", len(ran) == 1, len(ran))
        merged_once(w)
        return
    check("the release does not run again", not ran, len(ran))
    if state == "tagged":
        check("the chain goes on past it", w.messenger.says("finished before the restart"), shown[-3:])
        check("the tag is still the release commit's",
              git(w.repo, "log", "-1", "--format=%s", "v0.2.0") == "v0.2.0: A")
        last = w.runs(O.RELEASE)[-1]
        check("its run is finished, not busy for good",
              (last.status, last.cut_off) == (COMPLETED, ""), (last.status, last.cut_off))
        merged_once(w)
        return
    word = {"untagged": "before its tag", "dirty": "changed and not committed",
            "unknown": "could not say"}[state]
    told = [t for t in shown if "restart" in t.lower() and "release" in t.lower()
            and "waits" not in t and word in t]
    check("the reason is in the thread, once", len(told) == 1, told or shown[-4:])
    check("the scan does not say it again", not w.messenger.says("crashed mid-tag"),
          [t for t in shown if "mid-tag" in t])
    check("nothing is merged", not git(w.repo, "log", "--merges", "--format=%s"))
    [meta] = [w.store.get_autopilot_chain_meta(s) for s in chains(w)]
    check("the chain is paused, not lost", meta["status"] == "paused", meta)
    if state == "untagged":
        check("the version is named", "v0.2.0" in told[0], told)
        w.cli(RECAP)
        w.tap("100", "continue_autopilot", w.runs(O.DONE)[-1].id)
        await w.idle()
        check("Continue takes the merge, and no second release",
              len(w.runs(O.RELEASE)) == 1, len(w.runs(O.RELEASE)))
        check("which sets the tag", git(w.repo, "log", "-1", "--format=%s", "v0.2.0") == "v0.2.0: A")
        merged_once(w)
    if state == "dirty":
        git(run.worktree_path, "checkout", "--", ".")
        w.cli(RELEASE, RECAP)
        w.tap("100", "continue_autopilot", w.runs(O.DONE)[-1].id)
        await w.idle()
        check("Continue runs the release again", len(w.runs(O.RELEASE)) == 2, len(w.runs(O.RELEASE)))
        merged_once(w)


for _state in ("tagged", "untagged", "dirty", "clean", "unknown"):
    for _scan in ("scan_first", "scan_last"):
        _fn = update_wrapper(partial(_release, _state, _scan), _release)
        _fn.__name__ = f"release_{_state}_{_scan}"
        CASES.append(_fn)


# --- Merge -------------------------------------------------------------------------------

async def _merge(landed: bool, first: str, w: World) -> None:
    """The bot is gone in the merge step, before or right after ``git merge``."""
    at_merge = asyncio.Event()

    async def held(instance, **kw):
        if landed:
            git(w.repo, "merge", "--no-ff", "-m",
                f"Merge {instance.branch} ([{instance.id}])", instance.branch)
        at_merge.set()
        await asyncio.Event().wait()
    w.runner.merge_branch = held
    w.cli(plan(), *STEPS.values(), RECAP)
    w.say("100", "ship it")
    await asyncio.wait_for(at_merge.wait(), 40)
    await cut(w, "crash")
    check("the chain stands at its merge", list(chains(w).values()) == [["merge"]], chains(w))
    w.cli(RECAP, RECAP)
    if first == "clean_up":
        await w.clean_up()
    await w.resume_chains()
    if first == "resume":
        await w.clean_up()
    await w.idle()
    check("the build is in once", in_master(w, "Add a") == 1)
    check("not called a failure", not complaints(w), complaints(w))
    merged_once(w)


for _landed in (False, True):
    for _first in ("clean_up", "resume"):
        _fn = update_wrapper(partial(_merge, _landed, _first), _merge)
        _fn.__name__ = f"merge_{'landed' if _landed else 'not_begun'}_{_first}_first"
        CASES.append(_fn)


async def _resolver_cut_off(w: World, *orders: list) -> tuple:
    """The merge conflicts, and the run that resolves it is cut off after *orders*.
    The build and the resolver's own start."""
    await ship(w, *upto("review_code"), [HANG])
    build = w.runs(O.BUILD)[0]
    (w.repo / "a.txt").write_text("something else\n")
    git(w.repo, "add", "a.txt")
    git(w.repo, "commit", "-m", "Another a")
    await cut(w, "kill_all")
    w.runner._auto_resolve_merge_conflicts = lambda *a: -1  # one it cannot solve itself
    w.cli(REVIEW, *after("review_code"))
    await w.resume_chains()
    await w.idle()
    [conflicted] = w.store.list_pending_merges()
    w.cli([*orders, HANG])
    w.tap("100", "resolve_merge", conflicted)
    await w.hanging(2)
    was = w.journal()[-1]
    await cut(w, "kill_all")
    return build, was


RESOLVE = [["write", "a.txt", "both\n"], ["git", "add", "a.txt"]]


@case
async def resolver_goes_on_over_the_open_merge(w: World) -> None:
    build, was = await _resolver_cut_off(w, *RESOLVE)
    check("the merge is still open in the build's worktree",
          bool(git(build.worktree_path, "rev-parse", "-q", "--verify", "MERGE_HEAD")))
    w.cli([["git", "commit", "--no-edit"], ["say", "Resolved."]], RECAP)
    before = len(w.journal())
    await w.resume_chains()
    await w.release_all()
    await w.idle()
    again = w.journal()[before]
    check("the resolver goes on there", again["cwd"] == was["cwd"] == build.worktree_path, again["cwd"])
    check("told so, with its own orders", again["prompt"].count(CARRY_ON) == 1
          and was["prompt"][:200] in again["prompt"])
    check("over what it had resolved already", "AA a.txt" in was["dirty"]
          and "a.txt" in again["dirty"] and "AA" not in again["dirty"], (was["dirty"], again["dirty"]))
    check("its version is the one in master", git(w.repo, "show", "master:a.txt") == "both")
    check("nothing waits for a merge any more", not w.store.list_pending_merges())


@case
async def resolver_that_had_committed_already(w: World) -> None:
    await _resolver_cut_off(w, *RESOLVE, ["git", "commit", "--no-edit"])
    before = len(w.journal())
    w.cli(RECAP)
    await w.release_all()
    await w.idle()
    check("no second resolver", not [j for j in w.journal()[before:] if CARRY_ON in j["prompt"]])
    check("its version is the one in master", git(w.repo, "show", "master:a.txt") == "both")
    last = w.runs(O.RESOLVE_MERGE)[-1]
    check("its run is finished, not busy for good",
          (last.status, last.cut_off) == (COMPLETED, ""), (last.status, last.cut_off))


@case
async def clean_up_leaves_a_chain_its_branch(w: World) -> None:
    """The startup clean-up merges finished Done runs by itself, but not a chain's."""
    await ship(w, *upto("release"), [HANG])
    await cut(w, "crash")
    await w.clean_up()
    check("nothing is merged behind the chain's back",
          not git(w.repo, "log", "--merges", "--format=%s"))
    w.cli(RELEASE, RECAP)
    await w.resume_chains()
    await w.idle()
    merged_once(w)


@case
async def reconnect_leaves_a_running_chain_its_branch(w: World) -> None:
    """Discord dropping the line runs the same clean-up again, in the middle of a chain."""
    await ship(w, *upto("release"), [["gate"], *RELEASE], RECAP)
    await w.clean_up()
    check("nothing is merged behind the chain's back",
          not git(w.repo, "log", "--merges", "--format=%s"))
    folder = Path(w.journal("start")[-1]["cwd"])
    check("the release still has its folder", folder.parent.name == ".worktrees" and folder.is_dir(), folder)
    w.open_gate()
    await w.idle()
    merged_once(w)


if __name__ == "__main__":
    sys.exit(run_cases(CASES, sys.argv[1:]))
