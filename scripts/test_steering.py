"""Steering a session that is at work: send now, change, cancel, and what stops for it.

Real engine, real lock, real runner and real git on the small bot of
scripts/_cut_off_world.py. Only the CLI and Discord are stand-ins, and the only
processes that are stopped are the stand-in CLIs this world started itself.

    python scripts/test_steering.py            # all
    python scripts/test_steering.py chain      # those with "chain" in the name

What must hold is written down in docs/design/kill-steer.md, "Steering".
"""

from __future__ import annotations

import _bootstrap  # noqa: F401  -- relaunches under .venv if deps are missing

import asyncio
import sys
from functools import partial, update_wrapper
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from _cut_off_world import World, check, run_cases  # noqa: E402
from test_cut_off_chains import (  # noqa: E402
    BUILD, CHECK, HANG, PHASES, REVIEW, chains, complaints, plan, ship,
)

from bot import boot_recovery, replay_queue  # noqa: E402
from bot.claude.types import InstanceOrigin, InstanceStatus, KillOutcome  # noqa: E402
from bot.discord import interactions  # noqa: E402
from bot.engine import cmd_state, pending, steering  # noqa: E402
from bot.engine.pending import STEER_HEADER, Own  # noqa: E402
from bot.engine.turn_lock import HELD, TurnLock  # noqa: E402

T = "100"
STATUS = "```review-status\nNEEDS_REVISION: {}\nDEFERRED:\n"
KILLED = InstanceStatus.KILLED
SAY = [["say", "fine"]]

CASES: list = []


def case(fn):
    CASES.append(fn)
    return fn


def many(fn, *rows) -> None:
    for row in rows:
        one = update_wrapper(partial(fn, *row), fn)
        one.__name__ = "_".join([fn.__name__.strip("_"), *map(str, row)])
        CASES.append(one)


def tapper(w: World) -> steering.Bot:
    return steering.Bot(w.store, w.runner, w.messenger)


def say(w: World, text: str, *, now: bool = False, **kw) -> asyncio.Task:
    """A message the way inbound.py sends it: with its own words apart."""
    from bot.engine import commands
    ctx = w.bot.ctx(T, **kw)
    ctx.own, ctx.interrupt_now = Own(text), now

    async def turn() -> None:
        try:
            await commands.on_text(ctx, text)
        finally:
            await w.bot._after_turn(ctx, T)
    return w.go(turn(), f"say {text}")


async def queued(count: int = 1) -> list[pending.PendingPrompt]:
    for _ in range(200):
        if len(pending.of_channel(T)) == count:
            await asyncio.sleep(0.01)
            return pending.of_channel(T)
        await asyncio.sleep(0.01)
    raise AssertionError(f"{len(pending.of_channel(T))} wait, not {count}")


async def at_work(w: World, *waiting: str) -> list[pending.PendingPrompt]:
    """A turn that hangs, with these messages behind it."""
    w.cli([HANG])
    say(w, "the first")
    await w.hanging()
    for n, text in enumerate(waiting, 1):
        say(w, text)
        await queued(n)
    return pending.of_channel(T)


def ran(w: World) -> list[str]:
    """What each CLI run was asked, without the line about the interruption."""
    return [j["prompt"].replace(STEER_HEADER, "").strip().splitlines()[-1] for j in w.journal()]


def quiet(w: World) -> None:
    check("nobody is asked for anything", not complaints(w), complaints(w))
    check("nothing waits any more", not pending.everything(), pending.everything())
    check("no Queued card is left", not w.messenger.says("Queued"), list(w.messenger.shown.values()))
    check("the thread is free", not cmd_state._get_channel_lock(T).locked())


# --- One waiting message ------------------------------------------------------


@case
async def sent_now_stops_what_runs_and_goes_once(w: World) -> None:
    [one] = await at_work(w, "the second")
    w.cli(SAY)
    answer = await steering.send_now(tapper(w), one.id)
    check("the tap worked", answer.done, answer)
    await w.idle()
    check("each ran once", ran(w) == ["the first", "the second"], ran(w))
    check("the session is told", w.journal()[1]["prompt"].count(STEER_HEADER) == 1)
    first, second = w.runs()
    check("the first was stopped, not failed", first.status == KILLED, first.status)
    check("no other account was tried", len({j["account"] for j in w.journal()}) == 1)
    check("the second finished", second.status == InstanceStatus.COMPLETED)
    check("in the same conversation", w.journal()[1]["resume"] == w.journal()[0]["session"],
          (w.journal()[1]["resume"], w.journal()[0]["session"]))
    check("the thread kept its session", w.bot.info(T).session_id == w.journal()[0]["session"])
    quiet(w)


async def _the_card_after_steer(may: bool, w: World) -> None:
    """The button in Discord. The chain can get to its merge while the tap is on its way."""
    [one] = await at_work(w, "the second")
    w.cli(SAY)
    said: list[str] = []

    async def say_to_them(text, **_kw) -> None:
        said.append(text)
    tap = SimpleNamespace(followup=SimpleNamespace(send=say_to_them), message=None)
    card, looks = one.message_id, 0

    def may_interrupt(*_a):
        nonlocal looks
        looks += 1
        return steering.Interrupt(may or looks == 1, "" if may else "It is merging.")
    real, steering.may_interrupt = steering.may_interrupt, may_interrupt
    try:
        await interactions._handle_pending_action(w.bot, tap, "steer", one.id)
    finally:
        steering.may_interrupt = real
    if may:
        await w.idle()
        check("it went", ran(w) == ["the first", "the second"] and not said, (ran(w), said))
    else:
        check("the card keeps its words and its buttons",
              w.messenger.shown[card] == steering.QUEUED_TEXT and w.messenger.buttons[card],
              (w.messenger.shown[card], w.messenger.buttons[card]))
        check("and they hear why", said == ["It is merging."], said)
        await steering.cancel(tapper(w), one.id)
        for run in list(w.runner.tracked_ids):
            await w.runner.kill_and_wait(run, reason="kill")
        await w.idle()


many(_the_card_after_steer, (True,), (False,))


@case
async def left_alone_it_waits_its_turn(w: World) -> None:
    w.cli([["gate"], ["say", "done"]], SAY)
    say(w, "the first")
    await w.hanging()
    say(w, "the second")
    await queued()
    check("it shows as waiting", w.messenger.says(steering.QUEUED_TEXT))
    w.open_gate()
    await w.idle()
    check("both ran, in order", ran(w) == ["the first", "the second"], ran(w))
    check("and it is not told that it interrupted", STEER_HEADER not in w.journal()[1]["prompt"])
    quiet(w)


@case
async def cancelled_it_never_runs(w: World) -> None:
    w.cli([["gate"], ["say", "done"]])
    say(w, "the first")
    await w.hanging()
    say(w, "the second")
    [one] = await queued()
    check("the tap worked", (await steering.cancel(tapper(w), one.id)).done)
    w.open_gate()
    await w.idle()
    check("only the first ran", ran(w) == ["the first"], ran(w))
    check("a second tap is too late", (await steering.cancel(tapper(w), one.id)).state == "cancelled")
    quiet(w)


@case
async def changed_it_runs_with_the_new_words(w: World) -> None:
    w.cli([["gate"], ["say", "done"]], SAY)
    say(w, "the first")
    await w.hanging()
    say(w, "the second")
    [one] = await queued()
    one.own.tweets, one.own.before, one.own.after = "(old tweet)\n", "(old tweet)\n(before)\n", "\n(after)"
    check("it is held", steering.hold(one.id, 0).done)
    check("and not twice", steering.hold(one.id, 0).state == HELD)
    check("the new words are in", steering.change(one.id, "the third", "(new tweet)\n").done)
    check("a tap on the old words is told so", steering.hold(one.id, 0).state == "changed")
    w.open_gate()
    await w.idle()
    check("the new words ran, with what stood around them",
          w.journal()[1]["prompt"].endswith("(new tweet)\n(before)\nthe third\n(after)"), w.journal()[1]["prompt"][-80:])
    check("and the old ones did not", len(w.journal()) == 2 and "the second" not in w.journal()[1]["prompt"] and "old tweet" not in w.journal()[1]["prompt"])
    quiet(w)


@case
async def held_it_lets_others_by_and_keeps_its_place(w: World) -> None:
    w.cli([["gate"], ["say", "done"]], SAY, SAY)
    say(w, "the first")
    await w.hanging()
    say(w, "the second")
    await queued()
    say(w, "the third")
    one, _ = await queued(2)
    steering.hold(one.id, 0)
    w.open_gate()
    for _ in range(500):
        if len(w.journal("end")) == 2:
            break
        await asyncio.sleep(0.01)
    check("the third went by", ran(w) == ["the first", "the third"], ran(w))
    for _ in range(200):
        if not cmd_state._get_channel_lock(T).locked():
            break
        await asyncio.sleep(0.01)
    check("the thread is free meanwhile", not cmd_state._get_channel_lock(T).locked())
    steering.change(one.id, None)
    await w.idle()
    check("then the second, with its old words", ran(w)[2:] == ["the second"], ran(w))
    quiet(w)


# --- Two waiting --------------------------------------------------------------


@case
async def the_second_of_two_sent_now_goes_first(w: World) -> None:
    _, two = await at_work(w, "the second", "the third")
    w.cli(SAY, SAY)
    await steering.send_now(tapper(w), two.id)
    await w.idle()
    check("the tapped one, then the other", ran(w) == ["the first", "the third", "the second"], ran(w))
    check("only the tapped one interrupted",
          [STEER_HEADER in j["prompt"] for j in w.journal()] == [False, True, False])
    check("and only the first run was stopped", [r.status == KILLED for r in w.runs()] == [True, False, False])
    quiet(w)


@case
async def a_cancelled_front_one_does_not_block_the_next(w: World) -> None:
    one, _ = await at_work(w, "the second", "the third")
    w.cli(SAY)
    await steering.cancel(tapper(w), one.id)
    [run] = w.runner.tracked_ids
    await w.runner.kill_and_wait(run, reason="kill")
    await w.idle()
    check("the one behind it ran", ran(w) == ["the first", "the third"], ran(w))
    quiet(w)


# --- Races: exactly one of two wins --------------------------------------------


async def _race(first: str, second: str, w: World) -> None:
    """Two taps on one message in the same moment."""
    [one] = await at_work(w, "the second")
    w.cli(SAY)
    bot = tapper(w)
    taps = {"now": lambda: steering.send_now(bot, one.id), "cancel": lambda: steering.cancel(bot, one.id)}

    async def held():
        return steering.hold(one.id, 0)
    taps["hold"] = held
    a, b = await asyncio.gather(taps[first](), taps[second]())
    if "hold" in (first, second) and one.state == HELD:
        steering.change(one.id, "the second")
        await steering.send_now(bot, one.id)
    # A message that is held or waits can still be cancelled; nothing else has two winners.
    check("the first tap won", a.done, (a, b))
    cancelled = one.state == "cancelled"
    if not (cancelled and first != "cancel"):
        check("the second is told", (first, second) == ("now", "hold") and b.done or not b.done, (a, b))
    if cancelled:
        for run in list(w.runner.tracked_ids):
            await w.runner.kill_and_wait(run, reason="kill")
    await w.idle()
    check("it ran once or, cancelled, not at all",
          ran(w) == (["the first"] if cancelled else ["the first", "the second"]), (one.state, ran(w)))
    quiet(w)


many(_race, *[(a, b) for a in ("now", "cancel", "hold") for b in ("now", "cancel", "hold") if a != b])


async def _too_late(what: str, w: World) -> None:
    """The turn before it ends just before the tap: the message has begun."""
    w.cli([["gate"], ["say", "done"]], [HANG])
    say(w, "the first")
    await w.hanging()
    say(w, "the second")
    [one] = await queued()
    w.open_gate()
    await w.hanging(2)
    answer = (steering.hold(one.id, 0) if what == "hold" else
              await getattr(steering, {"now": "send_now"}.get(what, what))(tapper(w), one.id))
    check("the tap is too late", not answer.done and answer.state in ("started", "gone"), answer)
    check("and the message still runs", len(w.runner.tracked_ids) == 1)
    [run] = w.runner.tracked_ids
    await w.runner.kill_and_wait(run, reason="kill")
    await w.idle()
    check("both ran once", ran(w) == ["the first", "the second"], ran(w))


many(_too_late, ("now",), ("cancel",), ("hold",))


# --- With a new message --------------------------------------------------------


@case
async def a_new_message_interrupts(w: World) -> None:
    await at_work(w)
    w.cli(SAY)
    say(w, "drop that", now=True)
    await w.idle()
    check("each ran once", ran(w) == ["the first", "drop that"], ran(w))
    check("the first was stopped", w.runs()[0].status == KILLED)
    quiet(w)


@case
async def with_nothing_running_it_is_a_normal_message(w: World) -> None:
    w.cli(SAY)
    say(w, "drop that", now=True)
    await w.idle()
    check("it ran", ran(w) == ["drop that"])
    check("and is not told that it interrupted", STEER_HEADER not in w.journal()[0]["prompt"])


@case
async def words_the_session_never_heard_come_along(w: World) -> None:
    w.cli([["mute"]], SAY)
    say(w, "the first")
    await w.hanging()
    say(w, "drop that", now=True)
    await w.idle()
    prompt = w.journal()[1]["prompt"]
    check("both are in the turn that ran", 0 < prompt.find("the first") < prompt.find("drop that"), prompt)
    check("the line about the interruption once", prompt.count(STEER_HEADER) == 1)
    quiet(w)


@case
async def words_it_heard_are_not_said_again(w: World) -> None:
    await at_work(w)
    w.cli(SAY)
    say(w, "drop that", now=True)
    await w.idle()
    check("only the new one", "the first" not in w.journal()[1]["prompt"], w.journal()[1]["prompt"])


# --- A guest ------------------------------------------------------------------


@case
async def a_guest_stays_a_guest(w: World) -> None:
    await at_work(w)
    say(w, "from a guest", owner=False, user="g7")
    [one] = await queued()
    check("the entry says whose it is", (one.is_owner, one.user_id) == (False, "g7"))
    check("its words are not for changing", steering.hold(one.id, 0).state == "refused")
    w.cli(SAY)
    await steering.send_now(tapper(w), one.id)
    await w.idle()
    run = w.runs()[-1]
    check("sent now by the owner it runs as the guest's",
          (run.is_owner_session, run.user_id, run.vault_eligible) == (False, "g7", False),
          (run.is_owner_session, run.user_id, run.vault_eligible))


# --- A chain ------------------------------------------------------------------


def ended(w: World) -> None:
    check("the chain is over", not chains(w), chains(w))
    lines = [t for t in w.messenger.shown.values() if "your message goes first" in t]
    check("one line says so", len(lines) == 1, list(w.messenger.shown.values())[-6:])
    quiet(w)


async def _in_a_step(step: str, w: World) -> None:
    runs = {"plan_check": [], "build": [CHECK], "review_code": [CHECK, BUILD],
            "verify": [CHECK, BUILD, REVIEW]}[step]
    await ship(w, *runs, [HANG])
    count = len(w.journal())
    w.cli(SAY)
    say(w, "drop that", now=True)
    await w.idle()
    check("the message ran and no step after it", len(w.journal()) == count + 1 and ran(w)[-1] == "drop that", ran(w))
    ended(w)


many(_in_a_step, ("plan_check",), ("build",), ("review_code",), ("verify",))


@case
async def between_two_steps_of_a_chain(w: World) -> None:
    """No run to stop at that moment: the mark on the turn does it."""
    tapped: list[str] = []
    begin = w.runner.begin_task

    def seen(inst_id, *a, **kw):
        run = w.store.get_instance(inst_id)  # none for the chain's own entry
        if run and run.origin == InstanceOrigin.REVIEW_CODE and not tapped:
            tapped.append(inst_id)
            say(w, "drop that", now=True)
        return begin(inst_id, *a, **kw)
    w.runner.begin_task = seen
    await ship_until(w, CHECK, BUILD, SAY, SAY)
    check("the tap came right at a start", len(tapped) == 1)
    check("the message ran last, once", ran(w).count("drop that") == 1 and ran(w)[-1] == "drop that", ran(w))
    check("verify never ran", InstanceOrigin.VERIFY not in {r.origin for r in w.runs()})
    ended(w)


async def ship_until(w: World, *runs: list) -> None:
    w.cli(plan(), *runs)
    w.say(T, "ship it")
    await w.idle()


@case
async def in_a_phase_of_a_build(w: World) -> None:
    await ship(w, CHECK, [HANG], extra=PHASES.format(gate="mechanical"))
    count = len(w.journal())
    w.cli(SAY)
    say(w, "drop that", now=True)
    await w.idle()
    check("no second phase", len(w.journal()) == count + 1 and ran(w)[-1] == "drop that", ran(w))
    ended(w)


async def _in_a_plan_review(who: str, w: World) -> None:
    """The step the Autopilot button starts with. A stopped triage used to fall back
    to the review as it was, and the build began."""
    before_it = {"reviewer": [], "triage": [[["say", "A name.\n\n" + STATUS.format("no") + "- Medium: a name\n```"]]],
                 "author": [[["say", "Wrong file.\n\n" + STATUS.format("yes") + "```"]]]}[who]
    w.cli([["say", "The plan: add a.txt."]])
    w.say(T, "make a plan")
    await w.idle()
    w.cli(*before_it, [HANG])
    w.tap(T, "autopilot", w.runs()[0].id)
    await w.hanging()
    count = len(w.journal())
    check("the " + who + " is at work", count == 2 + len(before_it), count)
    w.cli(SAY)
    say(w, "drop that", now=True)
    await w.idle()
    check("the message ran and nothing was built", len(w.journal()) == count + 1
          and ran(w)[-1] == "drop that" and not w.runs(InstanceOrigin.BUILD), ran(w))
    ended(w)


many(_in_a_plan_review, ("reviewer",), ("triage",), ("author",))


async def _not_halfway(origin: InstanceOrigin, w: World) -> None:
    await at_work(w)
    w.runs()[0].origin = origin
    say(w, "drop that", now=True)
    [one] = await queued()
    await asyncio.sleep(0.05)
    check("it was not stopped", len(w.runner.tracked_ids) == 1 and not one.steered)
    answer = await steering.send_now(tapper(w), one.id)
    check("a tap says why", answer.state == "refused" and "waits until it is done" in answer.why, answer)
    [run] = w.runner.tracked_ids
    w.cli(SAY)
    await w.runner.kill_and_wait(run, reason="kill")
    await w.idle()
    check("and it ran after it", ran(w) == ["the first", "drop that"], ran(w))


many(_not_halfway, (InstanceOrigin.RELEASE,), (InstanceOrigin.DONE,))


@case
async def what_an_interrupt_breaks_is_said(w: World) -> None:
    await ship(w, CHECK, [HANG])
    can = steering.may_interrupt(tapper(w), T, w.bot.info(T).session_id)
    check("it may be interrupted", can.allowed)
    check("and the chain is named", any("ends at build" in line for line in can.lost), can.lost)
    for run in list(w.runner.tracked_ids):
        await w.runner.kill_and_wait(run, reason="kill")
    await w.idle()


@case
async def a_stopped_turn_is_not_asked_about_its_promises(w: World) -> None:
    """It said it would look again and was then stopped: no nudge to schedule that."""
    w.cli([["text", "I'll check back in 10 minutes and report."], HANG])
    say(w, "the first")
    await w.hanging()
    w.cli(SAY)
    say(w, "drop that", now=True)
    await w.idle()
    check("only the two turns ran", ran(w) == ["the first", "drop that"], ran(w))


@case
async def a_first_turn_that_is_stopped_leaves_the_thread_its_session(w: World) -> None:
    await at_work(w)
    [run] = w.runner.tracked_ids
    await w.runner.kill_and_wait(run, reason="kill")
    await w.idle()
    check("the thread has the session of that turn",
          w.bot.info(T).session_id == w.journal()[0]["session"], w.bot.info(T).session_id)


@case
async def pictures_go_through_a_restart(w: World) -> None:
    w.cli([HANG])
    say(w, "the first")
    await w.hanging()
    ctx = w.bot.ctx(T)
    ctx.own, ctx.pending_image_paths = Own("look"), ["/nowhere/a.png"]
    from bot.engine import commands
    w.go(commands.on_text(ctx, "look"))
    [one] = await queued()
    check("the entry has the path", one.image_paths == ["/nowhere/a.png"])
    w.store.save()
    await w.crash()
    replay_queue.import_restart_entries()
    [entry] = [e for e in w.queue() if e.get("prompt") == "look" or "look" in str(e)]
    check("the queue has it too", entry.get("image_paths") == ["/nowhere/a.png"], entry)
    check("and the words apart", entry.get("own", {}).get("words") == "look", entry)


# --- A restart, and a run that does not let go ---------------------------------


@case
async def a_restart_in_between_loses_nothing(w: World) -> None:
    await at_work(w, "the second", "the third")
    _, two = pending.of_channel(T)
    two.first, two.steered = 1, True  # tapped in the moment the bot stopped
    pending.changed()
    await w.stop()
    w.boot()
    w.cli(SAY, SAY, SAY)
    await w.release_all()
    asked = [p for p in ran(w)[1:]]
    check("each ran once after it", sorted(p for p in asked if p in ("the second", "the third"))
          == ["the second", "the third"], asked)
    check("the one sent now before the other", asked.index("the third") < asked.index("the second"), asked)


@case
async def a_held_message_does_not_start_after_a_restart(w: World) -> None:
    [one] = await at_work(w, "the second")
    one.own.attachments = [{"name": "berths.pdf"}]
    steering.hold(one.id, 0)
    w.store.save()
    await w.crash()
    kept = replay_queue.import_restart_entries()
    w.boot()
    w.cli(SAY, SAY)
    await w.release_all()
    check("neither old nor new words ran", "the second" not in ran(w), ran(w))
    await boot_recovery.restore_pending_prompts(w.bot, kept.imported, kept.leftovers)
    check("the thread gives the words back, once",
          len([t for t in w.messenger.shown.values() if t.endswith("It said:\nthe second")]) == 1,
          list(w.messenger.shown.values()))
    check("and names what has to be added again", w.messenger.says("again: berths.pdf."))


@case
async def a_run_cleared_by_force_lets_go(w: World) -> None:
    [one] = await at_work(w, "the second")
    [run] = w.runner.tracked_ids

    async def stuck(_iid, **_kw):
        return KillOutcome.FORCE_CLEARED
    w.runner.kill_and_wait, real = stuck, w.runner.kill_and_wait
    steering._LET_GO_SECS, was = 0.1, steering._LET_GO_SECS
    try:
        await steering.send_now(tapper(w), one.id)
    finally:
        w.runner.kill_and_wait, steering._LET_GO_SECS = real, was
    check("the run is written down as stopped", w.store.get_instance(run).status == KILLED)
    check("the owner hears that the thread is still taken", w.messenger.says(steering.STILL_BUSY_TEXT))
    w.cli(SAY)
    await w.runner.kill_and_wait(run, reason="steer")
    await w.idle()
    check("it ran all the same, once", ran(w) == ["the first", "the second"], ran(w))


@case
async def a_card_that_cannot_be_posted_loses_nothing(w: World) -> None:
    real = w.messenger.send_text

    async def broken(channel_id, text, *a, **kw):
        if text == steering.QUEUED_TEXT:
            raise RuntimeError("Discord is away")
        return await real(channel_id, text, *a, **kw)
    w.messenger.send_text = broken
    [one] = await at_work(w, "the second")
    check("it waits without a card", one.message_id == "")
    w.cli(SAY)
    await steering.send_now(tapper(w), one.id)
    await w.idle()
    check("and runs", ran(w) == ["the first", "the second"], ran(w))


# --- The lock by itself ---------------------------------------------------------


@case
async def the_lock_passes_from_hand_to_hand(_w: World) -> None:
    lock, order = TurnLock(), []
    await lock.acquire()

    async def take(name: str) -> None:
        async with lock:
            order.append((name, lock.locked()))
            await asyncio.sleep(0)
    tasks = [asyncio.create_task(take(n)) for n in "abc"]
    await asyncio.sleep(0)
    tasks[0].cancel()
    lock.holder.interrupted = True
    lock.release()
    check("it is never free with one in line", lock.locked())
    check("the mark was for the one before", not lock.holder.interrupted)
    await asyncio.gather(*tasks, return_exceptions=True)
    check("a cancelled one is skipped, the rest in order", order == [("b", True), ("c", True)], order)
    check("free at the end", not lock.locked())
    await lock.acquire()
    waiter = asyncio.create_task(take("d"))
    await asyncio.sleep(0)
    lock.release()       # it is d's now, before d ran
    waiter.cancel()      # and d ends without it
    await asyncio.gather(waiter, return_exceptions=True)
    check("one that ends right after it got the lock gives it back", not lock.locked())


if __name__ == "__main__":
    sys.exit(run_cases(CASES, sys.argv[1:]))
