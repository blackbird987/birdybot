"""Regression test for the orchestrator spawn-wave join (t-7400).

Background: a parent that fanned out N children used to get N separate
callbacks, each with 400 chars of the child's report and its own Resume
button — the human was the join point, the relay, and the watchdog. Now the
wave is reported ONCE when every child has settled, the parent is handed the
report FILE PATHS (not truncated text), it auto-resumes, and a child parked on
a question is reported so the parent can answer it with /reply.

Covers, driving the real code over fake bot/store/forums seams:
- child state derivation: completed / failed / killed / running / pending /
  blocked / gone, and which of those count as settled
- a wave with an outstanding child posts a progress line and does NOT resume
- the last child to land closes the wave: one post, one auto-resume
- the resume prompt carries absolute report FILE PATHS, not just excerpts
- release is idempotent — a second callback and the timeout sweep can't
  re-deliver a wave already released
- a blocked child does not close the wave, and its notice names /reply
- the timeout sweep releases a wave whose child never reached a terminal
  state, marks it partial, and does NOT auto-resume it
- ...but a child with a LIVE process holds its wave open past that deadline
  (up to ORCH_WAVE_MAX_MIN), while a stale RUNNING record left by a crash
  still times out
- a report that lands after its wave closed is delivered on its own, exactly
  once, instead of being dropped — but only for a child the release could not
  account for, so a later turn in a cleanly-reported child's thread is not
  mistaken for a straggler
- an archived parent gets an Ark notice instead of a silent log line
- /reply pairing + the "only your own children" guard
- a child whose answer is there but who still has a chain, a timer, a watch, a
  restart it asked for or a turn behind a usage limit ahead of it is not done,
  and one that waits for the owner is told as such
- what that does to the wave's clocks, and the one report of a child that was
  still at it when its wave was released, also when nothing called for it
- the runs that report names outlive the clean-up for as long as it is owed

Run: python scripts/test_orchestrator_join.py
Exit 0 = all pass, exit 1 = failures.
"""

from __future__ import annotations

import _bootstrap  # noqa: F401  -- relaunches under .venv if deps are missing

import os
import sys

_HERE = os.path.dirname(os.path.abspath(__file__))
_ROOT = os.path.dirname(_HERE)
sys.path.insert(0, _ROOT)

import asyncio
import atexit
import json
import logging
import shutil
import subprocess
import tempfile
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

from bot import config, replay_queue
from bot.claude.types import (
    LATE_REPORT_OWED_FOR,
    NOT_A_TURN,
    Instance,
    InstanceOrigin,
    InstanceStatus,
    InstanceType,
    Watch,
)
from bot.discord import orchestrator as orch
from bot.platform.base import HUMAN_SOURCES
from bot.engine import cmd_state, how_it_ended, lifecycle, still_to_come, usage_brake
from bot.engine.directives import chain as chain_directive
from bot.store.state import StateStore
from bot.engine.commands import (
    _MAX_REPLIES_PER_RESPONSE,
    _handle_reply_directives,
    _own_child_thread_ids,
    _pair_reply_directives,
)

# A wave asks these what is held and which restart is on its way. Never the bot's own.
_DIR = Path(tempfile.mkdtemp(prefix="orch-join-test-"))
atexit.register(shutil.rmtree, _DIR, ignore_errors=True)
config.USAGE_QUEUE_FILE = _DIR / "usage_queue.json"
config.REBOOT_MSG_FILE = _DIR / "reboot_message.json"
config.REBOOT_REQUEST_DEFERRED_FILE = _DIR / "reboot_request.deferred.json"

_failures: list[str] = []


def _check(cond: bool, label: str) -> None:
    if cond:
        print(f"  ok:   {label}")
    else:
        _failures.append(label)
        print(f"  FAIL: {label}")


# --- Fakes ------------------------------------------------------------------


class FakeThreadInfo:
    def __init__(self, thread_id, session_id=None, topic=None, parent=None):
        self.thread_id = thread_id
        self.session_id = session_id
        self.topic = topic
        self.parent_thread_id = parent
        self.brake_released_at = None
        self.held_cancelled_at = None


class FakeProject:
    def __init__(self, threads):
        self.threads = threads
        self.repo_name = "bot"


class FakeForums:
    def __init__(self, threads: dict):
        self._threads = threads
        self.forum_projects = {"bot": FakeProject(threads)}

    def thread_to_project(self, thread_id):
        info = self._threads.get(str(thread_id))
        if info is None:
            return None
        return self.forum_projects["bot"], info


class FakeStore(StateStore):
    """The real store, in a folder of its own. A wave asks it about chains, timers
    and planned retries too, and a double with rules of its own drifts away from them."""

    def __init__(self, instances):
        folder = Path(tempfile.mkdtemp(dir=_DIR))
        super().__init__(folder / "state.json", folder / "results")
        self.put(*instances)

    def put(self, *instances):
        for inst in instances:
            self.update_instance(inst)


class FakeMessenger:
    def __init__(self):
        self.posts = []

    async def send_text(self, channel_id, text, buttons=None, silent=False):
        self.posts.append(
            SimpleNamespace(channel=str(channel_id), text=text, buttons=buttons),
        )


class FakeChannel:
    def __init__(self, archived=False, locked=False):
        self.archived = archived
        self.locked = locked


class FakeRunner:
    """Stands in for the live process table the liveness check consults."""

    def __init__(self, sessions=(), channels=()):
        self._sessions = set(sessions)
        self._channels = {str(c) for c in channels}
        self.reboots = []
        self.is_draining = False

    def is_session_active(self, session_id):
        return bool(session_id) and session_id in self._sessions

    def active_instance_for_channel(self, channel_id):
        return "q-live" if str(channel_id) in self._channels else None

    def pending_reboots(self):
        return list(self.reboots)


class FakeBot:
    def __init__(self, threads, instances, *, archived_parents=(),
                 live_sessions=(), live_channels=()):
        self._forums = FakeForums(threads)
        self._store = FakeStore(instances)
        self.messenger = FakeMessenger()
        self._lobby_channel_id = "999"
        self._archived = set(archived_parents)
        self._runner = FakeRunner(live_sessions, live_channels)
        self.resumes = []

    def get_channel(self, cid):
        return FakeChannel(archived=str(cid) in self._archived)

    async def fetch_channel(self, cid):
        return self.get_channel(cid)

    async def _hold_start(self, entry, what, label):
        return False  # the weekly brake is open, see test_usage_brake.py

    async def _replay_to_thread(self, channel_id, prompt, repo_name=None, *, source="replay"):
        self.resumes.append((str(channel_id), prompt, source))
        return True


def _inst(iid, session, status, *, needs_input=False, children=(),
          result_file=None, created="2026-08-18T10:00:00+00:00",
          released=False, summary=None, sealed=True, blocked_resumes=0):
    return Instance(
        id=iid, name=None, instance_type=InstanceType.QUERY, prompt="",
        repo_name="bot", repo_path="/tmp", status=status,
        session_id=session, created_at=created, needs_input=needs_input,
        spawn_dispatched_thread_ids=list(children),
        spawn_wave_released=released, spawn_wave_sealed=sealed,
        spawn_blocked_resumes=blocked_resumes,
        result_file=result_file, summary=summary,
    )


async def _drain() -> None:
    """Let detached auto-resume tasks run."""
    await asyncio.sleep(0)
    await asyncio.sleep(0)


# --- Tests ------------------------------------------------------------------


def test_child_states() -> None:
    print("\n[child state derivation]")
    threads = {
        "101": FakeThreadInfo("101", "s1", "Research auth"),
        "102": FakeThreadInfo("102", "s2", "Research db"),
        "103": FakeThreadInfo("103", None, "Never started"),
        "104": FakeThreadInfo("104", "s4", "Asked a question"),
        "105": FakeThreadInfo("105", "s5", "Cancelled"),
        "106": FakeThreadInfo("106", "s6", "Still going"),
    }
    insts = [
        _inst("q-1", "s1", InstanceStatus.COMPLETED),
        _inst("q-2", "s2", InstanceStatus.FAILED),
        _inst("q-4", "s4", InstanceStatus.COMPLETED, needs_input=True),
        _inst("q-5", "s5", InstanceStatus.KILLED),
        _inst("q-6", "s6", InstanceStatus.RUNNING),
    ]
    bot = FakeBot(threads, insts)
    got = {tid: orch._child_state(bot, tid).state for tid in threads}
    _check(got["101"] == "completed", "completed child reads completed")
    _check(got["102"] == "failed", "failed child reads failed")
    _check(got["103"] == "pending", "child with no session reads pending")
    _check(got["104"] == "blocked", "needs_input child reads blocked, not completed")
    _check(got["105"] == "killed", "killed child reads killed")
    _check(got["106"] == "running", "in-flight child reads running")
    _check(orch._child_state(bot, "nope").state == "gone", "unmapped thread reads gone")

    settled = {tid: orch._child_state(bot, tid).settled for tid in threads}
    _check(settled["101"] and settled["102"] and settled["105"],
           "completed/failed/killed all settle")
    _check(not settled["104"], "blocked child does NOT settle (wave stays open)")
    _check(not settled["103"] and not settled["106"],
           "pending/running children do NOT settle")

    # Newest instance wins when a session has several turns.
    bot._store.put(_inst("q-7", "s1", InstanceStatus.RUNNING,
                         created="2026-08-18T12:00:00+00:00"))
    _check(orch._child_state(bot, "101").state == "running",
           "newest instance for a session wins over an older one")


def test_wave_join() -> None:
    print("\n[wave join]")
    with tempfile.TemporaryDirectory() as td:
        r1 = Path(td) / "q-1.md"
        r1.write_text("FULL REPORT ONE\n" + ("detail " * 200), encoding="utf-8")
        r2 = Path(td) / "q-2.md"
        r2.write_text("FULL REPORT TWO\n" + ("detail " * 200), encoding="utf-8")

        threads = {
            "100": FakeThreadInfo("100", "sp", "Parent"),
            "101": FakeThreadInfo("101", "s1", "Research auth", parent="100"),
            "102": FakeThreadInfo("102", "s2", "Research db", parent="100"),
        }
        parent = _inst("q-p", "sp", InstanceStatus.COMPLETED, children=["101", "102"])
        child1 = _inst("q-1", "s1", InstanceStatus.COMPLETED, result_file=str(r1))
        child2 = _inst("q-2", "s2", InstanceStatus.RUNNING)
        bot = FakeBot(threads, [parent, child1, child2])

        # First child lands, second still running -> progress only.
        asyncio.run(orch.post_parent_callback(bot, "101", "COMPLETED", "done"))
        _check(len(bot.messenger.posts) == 1, "outstanding wave posts one progress line")
        _check("1/2" in bot.messenger.posts[0].text,
               "progress line counts children back")
        _check(not bot.resumes, "parent is NOT resumed while a child is outstanding")
        _check(not parent.spawn_wave_released, "wave stays open")

        # Second child finishes -> wave closes.
        bot._store.put(_inst("q-2", "s2", InstanceStatus.COMPLETED, result_file=str(r2)))
        asyncio.run(_run_and_drain(orch.post_parent_callback(bot, "102", "COMPLETED", "done")))
        _check(parent.spawn_wave_released, "wave marked released")
        _check(len(bot.messenger.posts) == 2, "wave closes with exactly one more post")
        body = bot.messenger.posts[1].text
        _check("2/2" in body, "closing post says 2/2 children back")
        _check(bot.messenger.posts[1].buttons is None,
               "auto-resumed wave carries no Resume button")
        _check(len(bot.resumes) == 1, "parent auto-resumed once")
        prompt = bot.resumes[0][1]
        _check(bot.resumes[0][2] == "wave_resume" and "wave_resume" not in HUMAN_SOURCES,
               "resume is tagged wave_resume (does not reset the wave cap)")
        _check(str(r1) in prompt and str(r2) in prompt,
               "resume prompt carries BOTH children's full report file paths")
        _check("FULL REPORT ONE" in prompt, "resume prompt includes an excerpt")
        _check(len(prompt) < 4000,
               "resume prompt stays small — reports travel as paths, not inline text")

        # Idempotence: a late duplicate callback must not re-deliver.
        before = len(bot.messenger.posts), len(bot.resumes)
        asyncio.run(_run_and_drain(orch.post_parent_callback(bot, "101", "COMPLETED", "done")))
        _check((len(bot.messenger.posts), len(bot.resumes)) == before,
               "already-released wave ignores a duplicate child callback")


async def _run_and_drain(coro):
    await coro
    await _drain()


def test_blocked_child() -> None:
    print("\n[blocked child]")
    threads = {
        "100": FakeThreadInfo("100", "sp", "Parent"),
        "101": FakeThreadInfo("101", "s1", "Needs a decision", parent="100"),
        "102": FakeThreadInfo("102", "s2", "Other", parent="100"),
    }
    parent = _inst("q-p", "sp", InstanceStatus.COMPLETED, children=["101", "102"])
    blocked = _inst("q-1", "s1", InstanceStatus.COMPLETED, needs_input=True,
                    summary="Should I use Postgres or SQLite?")
    other = _inst("q-2", "s2", InstanceStatus.COMPLETED)
    bot = FakeBot(threads, [parent, blocked, other])

    asyncio.run(_run_and_drain(orch.post_parent_callback(bot, "101", "BLOCKED", "question")))
    _check(not parent.spawn_wave_released,
           "a blocked child does NOT close the wave even if every sibling is done")
    _check(len(bot.messenger.posts) == 1, "blocked child posts one notice")
    _check("waiting on an answer" in bot.messenger.posts[0].text,
           "notice says the child is waiting")
    _check(len(bot.resumes) == 1, "parent auto-resumed to answer it")
    prompt = bot.resumes[0][1]
    _check("/reply thread=101" in prompt,
           "resume prompt tells the parent exactly how to answer the child")
    _check("Should I use Postgres" in prompt, "the child's question reaches the parent")


def test_timeout_sweep() -> None:
    print("\n[timeout sweep]")
    old = (datetime.now(timezone.utc)
           - timedelta(minutes=config.ORCH_WAVE_TIMEOUT_MIN + 5)).isoformat()
    fresh = datetime.now(timezone.utc).isoformat()

    threads = {
        "100": FakeThreadInfo("100", "sp", "Parent"),
        "101": FakeThreadInfo("101", "s1", "Came back", parent="100"),
        "102": FakeThreadInfo("102", None, "Died before starting", parent="100"),
    }
    parent = _inst("q-p", "sp", InstanceStatus.COMPLETED, children=["101", "102"],
                   created=old)
    bot = FakeBot(threads, [parent, _inst("q-1", "s1", InstanceStatus.COMPLETED)])

    n = asyncio.run(_sweep_and_drain(bot))
    _check(n == 1, "sweep releases the stale wave")
    _check(parent.spawn_wave_released, "stale wave marked released")
    body = bot.messenger.posts[0].text
    _check("released early" in body, "partial release says so")
    _check("1/2" in body, "partial release reports how many came back")
    _check(bot.messenger.posts[0].buttons is not None,
           "partial release offers a Resume button instead of auto-resuming")
    _check(not bot.resumes,
           "partial release does NOT auto-resume — proceeding without a child is a human call")
    resume_prompt = list(orch._get_payloads(bot).values())[0]["prompt"]
    _check("never reported back" in resume_prompt,
           "the parent is told which children contributed nothing")

    # A fresh wave is left alone.
    parent2 = _inst("q-p2", "sp", InstanceStatus.COMPLETED, children=["101", "102"],
                    created=fresh)
    bot2 = FakeBot(threads, [parent2, _inst("q-1", "s1", InstanceStatus.COMPLETED)])
    _check(asyncio.run(_sweep_and_drain(bot2)) == 0, "a wave inside its window is untouched")
    _check(not parent2.spawn_wave_released, "fresh wave stays open")

    # An already-released wave is never re-swept.
    parent3 = _inst("q-p3", "sp", InstanceStatus.COMPLETED, children=["101"],
                    created=old, released=True)
    bot3 = FakeBot(threads, [parent3])
    _check(asyncio.run(_sweep_and_drain(bot3)) == 0, "released wave is not re-released")


async def _sweep_and_drain(bot):
    n = await orch.sweep_stale_waves(bot)
    await _drain()
    return n


def test_archived_parent() -> None:
    print("\n[archived parent]")
    threads = {
        "100": FakeThreadInfo("100", "sp", "Parent"),
        "101": FakeThreadInfo("101", "s1", "Child", parent="100"),
    }
    parent = _inst("q-p", "sp", InstanceStatus.COMPLETED, children=["101"])
    bot = FakeBot(threads, [parent, _inst("q-1", "s1", InstanceStatus.COMPLETED)],
                  archived_parents=["100"])
    # orchestrator only touches discord for the isinstance(ch, Thread) archived
    # check, so pointing that name at the fake channel is the whole seam.
    real_discord = orch.discord
    orch.discord = SimpleNamespace(Thread=FakeChannel)
    try:
        asyncio.run(_run_and_drain(orch.post_parent_callback(bot, "101", "COMPLETED", "x")))
    finally:
        orch.discord = real_discord
    _check(not bot.resumes, "archived parent is not resumed")
    _check(any(p.channel == "999" for p in bot.messenger.posts),
           "undeliverable wave surfaces in The Ark instead of only the log")
    _check(parent.spawn_wave_released,
           "wave is still marked released so it can't be retried forever")


def test_reply_directive() -> None:
    print("\n[/reply directive]")
    text = (
        "Answering it now.\n\n"
        "[BOT_CMD: /reply thread=555]\n~~~reply\nUse SQLite.\n~~~\n"
        "[BOT_CMD: /reply thread=666]\n~~~reply\nSkip the cache.\n~~~\n"
    )
    pairs, no_body, over_cap = _pair_reply_directives(text)
    _check(len(pairs) == 2 and not no_body and not over_cap, "two directives pair cleanly")
    _check(pairs[0] == ("thread=555", "Use SQLite."), "first pair keeps its own body")

    shared = "[BOT_CMD: /reply thread=1]\n[BOT_CMD: /reply thread=2]\n~~~reply\nx\n~~~"
    pairs, no_body, _ = _pair_reply_directives(shared)
    _check(len(pairs) == 1 and no_body == 1, "two directives cannot share one body")

    quoted = "> [BOT_CMD: /reply thread=7]\n> ~~~reply\n> x\n> ~~~"
    _check(_pair_reply_directives(quoted)[0] == [], "quoted directive is skipped")

    many = "".join(
        f"[BOT_CMD: /reply thread={i}]\n~~~reply\nb{i}\n~~~\n" for i in range(7)
    )
    pairs, _, over_cap = _pair_reply_directives(many)
    _check(len(pairs) == _MAX_REPLIES_PER_RESPONSE and over_cap == 2,
           f"cap holds at {_MAX_REPLIES_PER_RESPONSE} with the rest reported")

    # Ownership guard.
    delivered: list[tuple[str, str]] = []
    notices: list[str] = []

    class _Msgr:
        async def send_text(self, cid, text, buttons=None, silent=False):
            notices.append(text)

    async def _reply(tid, body):
        delivered.append((tid, body))
        return True

    store = FakeStore([
        _inst("q-p", "sp", InstanceStatus.COMPLETED, children=["555"]),
        _inst("q-x", "other", InstanceStatus.COMPLETED, children=["666"]),
    ])
    ctx = SimpleNamespace(
        session_id="sp", store=store, messenger=_Msgr(), channel_id="100",
        reply_to_child=_reply,
    )
    _check(_own_child_thread_ids(ctx) == {"555"},
           "ownership is scoped to this session's own dispatched children")

    asyncio.run(_handle_reply_directives(ctx, text))
    _check(delivered == [("555", "Use SQLite.")],
           "only the child this session spawned is answered")
    _check(any("not a session this thread spawned" in n for n in notices),
           "the foreign target is refused with a visible reason")

    # A malformed id never reaches the platform callback.
    delivered.clear()
    notices.clear()
    asyncio.run(_handle_reply_directives(
        ctx, "[BOT_CMD: /reply thread=../etc]\n~~~reply\nx\n~~~"))
    _check(not delivered and any("not a thread id" in n for n in notices),
           "a non-numeric thread id is rejected before dispatch")


def test_wave_seal() -> None:
    print("\n[wave seal — the half-written-roster race]")
    threads = {
        "100": FakeThreadInfo("100", "sp", "Parent"),
        "101": FakeThreadInfo("101", "s1", "Instant failure", parent="100"),
        "102": FakeThreadInfo("102", "s2", "Slow research", parent="100"),
    }
    # Mid-dispatch: child 1 was created and died immediately; child 2's thread
    # does not exist on the roster yet, and the wave is not sealed.
    parent = _inst("q-p", "sp", InstanceStatus.COMPLETED, children=["101"],
                   sealed=False)
    bot = FakeBot(threads, [parent, _inst("q-1", "s1", InstanceStatus.FAILED)])
    asyncio.run(_run_and_drain(orch.post_parent_callback(bot, "101", "FAILED", "boom")))
    _check(not parent.spawn_wave_released,
           "an unsealed wave is NOT closed by its first child, even if that child is the whole roster so far")
    _check(not bot.resumes, "no resume off a half-written roster")

    # Dispatch finishes: child 2 is appended and the wave is sealed. Both
    # children are already terminal, so nothing else would trigger the join.
    parent.spawn_dispatched_thread_ids.append("102")
    parent.spawn_wave_sealed = True
    bot._store.put(_inst("q-2", "s2", InstanceStatus.COMPLETED))
    asyncio.run(_run_and_drain(orch.evaluate_wave_now(bot, "100")))
    _check(parent.spawn_wave_released, "sealing closes a wave whose children all finished during dispatch")
    _check(len(bot.resumes) == 1, "sealed wave resumes the parent exactly once")
    _check("2/2" in bot.messenger.posts[-1].text,
           "the sealed wave reports BOTH children, not just the one that raced")

    # Sealing a wave with an outstanding child stays silent.
    parent2 = _inst("q-p2", "sp2", InstanceStatus.COMPLETED, children=["101", "106"])
    threads["100"] = FakeThreadInfo("100", "sp2", "Parent")
    threads["106"] = FakeThreadInfo("106", "s6", "Still going", parent="100")
    bot2 = FakeBot(threads, [parent2,
                             _inst("q-1", "s1", InstanceStatus.FAILED),
                             _inst("q-6", "s6", InstanceStatus.RUNNING)])
    asyncio.run(_run_and_drain(orch.evaluate_wave_now(bot2, "100")))
    _check(not parent2.spawn_wave_released and not bot2.messenger.posts,
           "sealing with a child still running says nothing and waits")


def test_two_waves_on_one_parent() -> None:
    print("\n[two waves on one parent]")
    # A parent woken by wave A can dispatch wave B while A is still filling up.
    # A child's callback must resolve the wave that LISTS that child, or wave B
    # hijacks wave A's callbacks and neither ever closes.
    threads = {
        "100": FakeThreadInfo("100", "sp", "Parent"),
        "101": FakeThreadInfo("101", "s1", "Wave A first", parent="100"),
        "102": FakeThreadInfo("102", "s2", "Wave A second", parent="100"),
        "103": FakeThreadInfo("103", "s3", "Wave B only", parent="100"),
    }
    wave_a = _inst("q-a", "sp", InstanceStatus.COMPLETED, children=["101", "102"],
                   created="2026-08-18T10:00:00+00:00")
    wave_b = _inst("q-b", "sp", InstanceStatus.COMPLETED, children=["103"],
                   created="2026-08-18T11:00:00+00:00")
    bot = FakeBot(threads, [
        wave_a, wave_b,
        _inst("q-1", "s1", InstanceStatus.COMPLETED),
        _inst("q-2", "s2", InstanceStatus.RUNNING),
        _inst("q-3", "s3", InstanceStatus.RUNNING),
    ])
    asyncio.run(_run_and_drain(orch.post_parent_callback(bot, "101", "COMPLETED", "a1")))
    _check("1/2" in bot.messenger.posts[-1].text,
           "a wave-A child is counted against wave A, not against the newer wave B")
    _check(not wave_a.spawn_wave_released and not wave_b.spawn_wave_released,
           "neither wave closes while each still has an outstanding child")

    # Wave A's last child lands: A closes, B is untouched.
    bot._store.put(_inst("q-2", "s2", InstanceStatus.COMPLETED))
    asyncio.run(_run_and_drain(orch.post_parent_callback(bot, "102", "COMPLETED", "a2")))
    _check(wave_a.spawn_wave_released, "wave A closes on its own last child")
    _check(not wave_b.spawn_wave_released, "wave B is left open by wave A closing")
    _check(len(bot.resumes) == 1, "closing wave A resumes the parent once")


def test_abandoned_wave_retired_silently() -> None:
    print("\n[abandoned wave]")
    ancient = (datetime.now(timezone.utc) - timedelta(hours=30)).isoformat()
    threads = {
        "100": FakeThreadInfo("100", "sp", "Parent"),
        "101": FakeThreadInfo("101", "s1", "Long done", parent="100"),
    }
    parent = _inst("q-p", "sp", InstanceStatus.COMPLETED, children=["101"],
                   created=ancient)
    bot = FakeBot(threads, [parent, _inst("q-1", "s1", InstanceStatus.COMPLETED)])
    n = asyncio.run(_sweep_and_drain(bot))
    _check(parent.spawn_wave_released, "a wave nobody can act on any more is closed out")
    _check(not bot.messenger.posts,
           "an ancient wave posts nothing — this is what absorbs waves recorded before the join existed")
    _check(not bot.resumes, "an ancient wave never resumes a days-old parent")
    _check(n == 0, "a retired wave is not counted as a release")


def test_settled_wave_closed_without_callback() -> None:
    print("\n[wave whose last child never called back]")
    # A child the user kills takes an early return in finalize, so the parent is
    # never told. Every child is settled, but nothing triggered the join — the
    # sweep has to close it on its normal tick rather than making the parent
    # wait out the full timeout for a demonstrably complete wave.
    fresh = datetime.now(timezone.utc).isoformat()
    threads = {
        "100": FakeThreadInfo("100", "sp", "Parent"),
        "101": FakeThreadInfo("101", "s1", "Finished", parent="100"),
        "102": FakeThreadInfo("102", "s2", "Killed by user", parent="100"),
    }
    parent = _inst("q-p", "sp", InstanceStatus.COMPLETED, children=["101", "102"],
                   created=fresh)
    bot = FakeBot(threads, [parent,
                            _inst("q-1", "s1", InstanceStatus.COMPLETED),
                            _inst("q-2", "s2", InstanceStatus.KILLED)])
    n = asyncio.run(_sweep_and_drain(bot))
    _check(n == 1, "the sweep closes a fully-settled wave inside its timeout window")
    _check("2/2" in bot.messenger.posts[0].text,
           "it closes as complete, not as a partial release")
    _check(len(bot.resumes) == 1, "a complete wave still auto-resumes the parent")


def test_timeout_disabled() -> None:
    print("\n[timeout disabled]")
    old = (datetime.now(timezone.utc) - timedelta(hours=3)).isoformat()
    threads = {
        "100": FakeThreadInfo("100", "sp", "Parent"),
        "101": FakeThreadInfo("101", "s1", "Grinding away", parent="100"),
    }
    parent = _inst("q-p", "sp", InstanceStatus.COMPLETED, children=["101"], created=old)
    bot = FakeBot(threads, [parent, _inst("q-1", "s1", InstanceStatus.RUNNING)])
    prev = config.ORCH_WAVE_TIMEOUT_MIN
    config.ORCH_WAVE_TIMEOUT_MIN = 0
    try:
        n = asyncio.run(_sweep_and_drain(bot))
    finally:
        config.ORCH_WAVE_TIMEOUT_MIN = prev
    _check(n == 0 and not parent.spawn_wave_released,
           "timeout 0 means a wave waits for its children however long they take")


def test_blocked_resume_cap() -> None:
    print("\n[blocked-child resume budget]")
    threads = {
        "100": FakeThreadInfo("100", "sp", "Parent"),
        "101": FakeThreadInfo("101", "s1", "Keeps asking", parent="100"),
    }

    def _build(blocked_resumes):
        parent = _inst("q-p", "sp", InstanceStatus.COMPLETED, children=["101"],
                       blocked_resumes=blocked_resumes)
        bot = FakeBot(threads, [
            parent,
            _inst("q-1", "s1", InstanceStatus.COMPLETED, needs_input=True),
        ])
        return parent, bot

    parent, bot = _build(0)
    asyncio.run(_run_and_drain(orch.post_parent_callback(bot, "101", "BLOCKED", "?")))
    _check(len(bot.resumes) == 1, "the first question wakes the parent to answer it")
    _check(parent.spawn_blocked_resumes == 1, "the wave is charged for that wake-up")

    parent, bot = _build(orch._MAX_BLOCKED_RESUMES)
    asyncio.run(_run_and_drain(orch.post_parent_callback(bot, "101", "BLOCKED", "?")))
    _check(not bot.resumes,
           "past the budget the parent is no longer woken — a parent/child question loop cannot run away")
    _check(bot.messenger.posts and bot.messenger.posts[-1].buttons is not None,
           "the notice still arrives, it just needs a tap")
    _check(parent.spawn_blocked_resumes == orch._MAX_BLOCKED_RESUMES,
           "a refused wake-up is not charged")

    # A blocked child of a wave that is already gone has nothing bounding it.
    parent, bot = _build(0)
    parent.spawn_wave_released = True
    asyncio.run(_run_and_drain(orch.post_parent_callback(bot, "101", "BLOCKED", "?")))
    _check(not bot.resumes,
           "a blocked child with no open wave to charge gets a button, not an auto-resume")


def test_live_child_holds_wave_open() -> None:
    print("\n[a slow child is not a missing child]")
    # The 45m timeout exists for children that VANISHED. It was firing on
    # children that were merely slow: a 3h benchmark child got released as
    # "never came back" every single time, and the report it produced an hour
    # later was then dropped because its wave had closed.
    old = (datetime.now(timezone.utc)
           - timedelta(minutes=config.ORCH_WAVE_TIMEOUT_MIN + 30)).isoformat()
    threads = {
        "100": FakeThreadInfo("100", "sp", "Parent"),
        "101": FakeThreadInfo("101", "s1", "Three-hour bench", parent="100"),
    }

    def _build(**kw):
        parent = _inst("q-p", "sp", InstanceStatus.COMPLETED, children=["101"],
                       created=old)
        bot = FakeBot(threads, [parent, _inst("q-1", "s1", InstanceStatus.RUNNING)], **kw)
        return parent, bot

    parent, bot = _build(live_sessions=["s1"])
    _check(asyncio.run(_sweep_and_drain(bot)) == 0,
           "a wave past its deadline is held open while a child is still running")
    _check(not parent.spawn_wave_released and not bot.messenger.posts,
           "nothing is posted about a child that is simply taking a while")

    # Same records, but the process is gone — a RUNNING status frozen by a
    # crash or a reboot must NOT disable the timeout it was written for.
    parent, bot = _build()
    _check(asyncio.run(_sweep_and_drain(bot)) == 1,
           "a stale RUNNING record with no live process still times out")
    _check(parent.spawn_wave_released, "the vanished-child wave is released")

    # A child too young to have recorded a session is live via its channel.
    threads["102"] = FakeThreadInfo("102", None, "Just launched", parent="100")
    parent = _inst("q-p", "sp", InstanceStatus.COMPLETED, children=["102"], created=old)
    bot = FakeBot(threads, [parent], live_channels=["102"])
    _check(asyncio.run(_sweep_and_drain(bot)) == 0,
           "a child with no session yet but a live process also holds the wave")

    # ...but not forever.
    parent, bot = _build(live_sessions=["s1"])
    prev = config.ORCH_WAVE_MAX_MIN
    config.ORCH_WAVE_MAX_MIN = 1
    try:
        n = asyncio.run(_sweep_and_drain(bot))
    finally:
        config.ORCH_WAVE_MAX_MIN = prev
    _check(n == 1 and parent.spawn_wave_released,
           "past ORCH_WAVE_MAX_MIN a live child no longer holds its parent open")

    # The partial release reports the real wait, not the configured deadline.
    body = bot.messenger.posts[0].text
    _check(f"waited {config.ORCH_WAVE_TIMEOUT_MIN + 30}m" in body,
           "the release names how long it actually waited, not the knob")


def test_late_child_report() -> None:
    print("\n[a report that arrives after its wave closed]")
    tmp = Path(tempfile.mkdtemp()) / "late.md"
    tmp.write_text("BENCH RESULT: closure ruler beats the image fit.", encoding="utf-8")
    threads = {
        "100": FakeThreadInfo("100", "sp", "Parent"),
        "101": FakeThreadInfo("101", "s1", "Straggler", parent="100"),
        "102": FakeThreadInfo("102", "s2", "Sibling", parent="100"),
    }

    recent = (datetime.now(timezone.utc) - timedelta(hours=2)).isoformat()

    def _build(children, *, created=recent, straggler_state=InstanceStatus.RUNNING):
        """Release a wave for real, THEN let the straggler finish.

        Driving the actual release is the point: it is what records which
        children the wave could not account for, which is what the late path
        is gated on.
        """
        parent = _inst("q-p", "sp", InstanceStatus.COMPLETED, children=children,
                       created=created)
        straggler = _inst("q-1", "s1", straggler_state)
        insts = [parent, straggler]
        if "102" in children:
            insts.append(_inst("q-2", "s2", InstanceStatus.RUNNING))
        bot = FakeBot(threads, insts)
        partial = straggler_state is InstanceStatus.RUNNING
        asyncio.run(_run_and_drain(
            orch.release_wave(bot, "100", parent, partial=partial),
        ))
        bot.messenger.posts.clear()
        bot.resumes.clear()
        straggler.status = InstanceStatus.COMPLETED
        straggler.result_file = str(tmp)
        return parent, bot

    parent, bot = _build(["101"])
    _check(parent.spawn_wave_unresolved_thread_ids == ["101"],
           "the release records the child it could not account for")
    asyncio.run(_run_and_drain(orch.post_parent_callback(bot, "101", "COMPLETED", "done")))
    _check(bool(bot.messenger.posts), "a straggler's report is delivered, not dropped")
    _check("Late report" in bot.messenger.posts[-1].text,
           "the post says plainly that this arrived after the wave closed")
    _check(len(bot.resumes) == 1,
           "the last outstanding child landing wakes the parent to use it")
    prompt = bot.resumes[0][1]
    _check(str(tmp) in prompt, "the parent is handed the full report path")
    _check("out of date" in prompt,
           "the parent is told its earlier 'this child is missing' conclusion is stale")
    _check(parent.spawn_late_reported_thread_ids == ["101"],
           "the late delivery is recorded on the wave")

    # A re-finalize (retry, replay) must not post the same report twice.
    posts_before = len(bot.messenger.posts)
    asyncio.run(_run_and_drain(orch.post_parent_callback(bot, "101", "COMPLETED", "done")))
    _check(len(bot.messenger.posts) == posts_before and len(bot.resumes) == 1,
           "the same late child is never reported twice")

    # With a sibling still running, one turn per straggler would be waste.
    parent, bot = _build(["101", "102"])
    asyncio.run(_run_and_drain(orch.post_parent_callback(bot, "101", "COMPLETED", "done")))
    _check(not bot.resumes and bot.messenger.posts[-1].buttons is not None,
           "a straggler with siblings still out gets a button, not an auto-resume")
    _check("Still out" in bot.messenger.posts[-1].text,
           "the post names who is still missing")

    # The gate. A child the wave already reported as COMPLETED is finished
    # business; its thread staying usable afterwards (the user asks it a
    # follow-up, a retry re-finalizes it) must not read as a straggler.
    parent, bot = _build(["101"], straggler_state=InstanceStatus.COMPLETED)
    _check(parent.spawn_wave_unresolved_thread_ids == [],
           "a wave that accounted for every child records nothing unresolved")
    asyncio.run(_run_and_drain(orch.post_parent_callback(bot, "101", "COMPLETED", "again")))
    _check(not bot.messenger.posts and not bot.resumes,
           "a later turn in a cleanly-reported child's thread does not wake the parent")

    # A wave old enough to have been retired still shows its work — the report
    # is real — but never resumes a parent that moved on days ago.
    ancient = (datetime.now(timezone.utc) - timedelta(hours=30)).isoformat()
    parent, bot = _build(["101"], created=ancient)
    asyncio.run(_run_and_drain(orch.post_parent_callback(bot, "101", "COMPLETED", "done")))
    _check(len(bot.messenger.posts) == 1 and bot.messenger.posts[-1].buttons is not None,
           "a retired wave's late child is posted with a button, not auto-resumed")
    _check(not bot.resumes,
           "nobody is woken days later for a wave everyone has forgotten")


# --- A child with more to come ----------------------------------------------


def _ago(minutes: float) -> str:
    return (datetime.now(timezone.utc) - timedelta(minutes=minutes)).isoformat()


def _ahead(minutes: float) -> str:
    return _ago(-minutes)


def _wave(children: int = 1, *, minutes: float = 5, **kw):
    """A wave of a parent in thread 100, with its children in 101 and up. Each has
    given its first answer. Returns the bot and the parent's run, which is the wave."""
    cmd_state._channel_locks.clear()  # a lock belongs to the event loop it was waited on in
    created = _ago(minutes)
    threads = {"100": FakeThreadInfo("100", "sp", "Parent")}
    runs = [_inst("q-p", "sp", InstanceStatus.COMPLETED, created=created,
                  children=[str(101 + n) for n in range(children)])]
    for n in range(1, children + 1):
        tid = str(100 + n)
        threads[tid] = FakeThreadInfo(tid, f"s{n}", f"Child {n}", parent="100")
        runs.append(_inst(f"q-{n}", f"s{n}", InstanceStatus.COMPLETED, created=created))
    return FakeBot(threads, runs, **kw), runs[0]


def _lands(bot, child: str = "101") -> None:
    """A turn or a chain of this child is over."""
    asyncio.run(_run_and_drain(orch.post_parent_callback(bot, child, "COMPLETED", "")))


def _sweeps(bot) -> int:
    return asyncio.run(_sweep_and_drain(bot))


def _forget(bot) -> None:
    bot.messenger.posts.clear()
    bot.resumes.clear()


class _Complaints(logging.Handler):
    """A look at a wave never raises. It logs, so a check after one that went wrong
    could pass only because nothing was posted."""

    def __init__(self) -> None:
        super().__init__(logging.ERROR)
        self.lines: list[str] = []

    def emit(self, record: logging.LogRecord) -> None:
        self.lines.append(f"{record.getMessage()} ({record.exc_info and record.exc_info[1]})")


_COMPLAINTS = _Complaints()
logging.getLogger("bot").addHandler(_COMPLAINTS)


def _chain(bot, *steps: str, paused: str = "", stopped_run: str | None = None,
           in_hand: bool = False, session: str = "s1") -> None:
    """A stored chain at the first of these steps."""
    store = bot._store
    store.set_chain_kwargs(session, label="Chain (ship)", silent_close=True)
    store.set_autopilot_chain(session, list(steps or ("verify", "merge")))
    if paused:
        store.set_autopilot_chain_status(session, "paused", reason=paused,
                                         stopped_run=stopped_run)
    if in_hand:
        chain_directive._chain_drainers.add(session)


def _all_over(bot, child: str = "101", session: str = "s1") -> None:
    """Nothing of this child is still to come."""
    store = bot._store
    chain_directive._chain_drainers.discard(session)
    chain_directive._pending_chains.pop(session, None)
    store.clear_autopilot_chain(session)
    for wake in store.one_shot_wakes(child):
        store.delete_schedule(wake.id)
    for watch in store.list_watches():
        store.delete_watch(watch.id)
    for record in store.peer_asked_all():
        store.peer_drop_asked(record["id"])
    bot._runner.reboots.clear()
    for path in (config.USAGE_QUEUE_FILE, config.REBOOT_MSG_FILE,
                 config.REBOOT_REQUEST_DEFERRED_FILE):
        path.unlink(missing_ok=True)
    run = store.latest_instance_for_session(session)
    run.status, run.cooldown_retry_at, run.cooldown_channel_id = (
        InstanceStatus.COMPLETED, None, None)


def _limited(bot, run_id: str = "q-1", child: str = "101") -> None:
    """This run stopped on a usage limit, and its retry is planned."""
    run = bot._store.get_instance(run_id)
    run.status = InstanceStatus.FAILED
    run.cooldown_retry_at, run.cooldown_channel_id = _ahead(90), child


def _limited_chain(bot) -> None:
    _limited(bot)
    _chain(bot, paused="usage_limit", stopped_run="q-1")


def _limited_turn_in_queue(bot) -> None:
    replay_queue.write_queue([{"qid": "1", "channel_id": "101", "status": "scheduled",
                               "prompt": "x", "run_at": _ahead(90)}])


def _timer(bot, minutes: float, **kw) -> None:
    bot._store.add_wake("look again", "101", _ahead(minutes), reason="the deploy", **kw)


def _watch(bot, minutes: float = 60, **kw) -> None:
    bot._store.add_watch(Watch(id="w-1", channel_id="101", prompt="p", label="the bench",
                               pid=1, timeout_at=_ahead(minutes), **kw))


_RESTART = {"channel_id": "101", "resume_prompt": "check that it works"}

# What it is, how it begins, the child's state, what is said of it, and what it does to
# the clocks: "live" while it is at work or has a time to go on, "stand still" while it
# waits for room, "run" when nobody can say that it ever goes on.
_STILL_TO_COME = [
    ("a chain it asked for", lambda bot: chain_directive._pending_chains.update(s1=None),
     "running", "its chain, which is starting", "live"),
    ("a chain that is being put together",
     lambda bot: chain_directive._chain_drainers.add("s1"),
     "running", "its chain, which is starting", "live"),
    ("a chain at work, also between two steps", lambda bot: _chain(bot, in_hand=True),
     "running", "Chain (ship) at verify", "live"),
    ("a chain that a crash left stored as running", lambda bot: _chain(bot),
     "running", "Chain (ship) at verify", "run"),
    ("a chain that waits for a usage limit", _limited_chain,
     "running", "Chain (ship) at verify, waiting for a usage limit (until ", "stand still"),
    ("a run that waits for a usage limit", _limited,
     "running", "its last run, waiting for a usage limit (until ", "stand still"),
    ("a turn in the queue for a usage limit", _limited_turn_in_queue,
     "running", "a turn, waiting for a usage limit (until ", "stand still"),
    ("a turn that a restart left in the queue",
     lambda bot: replay_queue.write_queue([{"qid": "1", "channel_id": "101", "prompt": "x",
                                            "lane": "drain", "source": "chat"}]),
     "running", "a turn that goes on after the restart", "live"),
    ("a timer", lambda bot: _timer(bot, 30),
     "running", "its timer for the deploy (until ", "live"),
    ("a timer that is due and does not go off", lambda bot: _timer(bot, -30),
     "running", "its timer for the deploy", "run"),
    ("a timer for the owner that they started themselves",
     lambda bot: _timer(bot, 30, asks_owner=True, owner_started=True),
     "running", "its timer for the deploy", "live"),
    ("a watch", _watch, "running", "it watches the bench", "live"),
    ("a watch past its time limit", lambda bot: _watch(bot, -5),
     "running", "it watches the bench", "run"),
    ("a restart it asked for", lambda bot: bot._runner.reboots.append(_RESTART),
     "running", "its work after the restart of the bot", "live"),
    ("a restart it asked for that was put off",
     lambda bot: config.REBOOT_REQUEST_DEFERRED_FILE.write_text(
         json.dumps({**_RESTART, "blocked_at": _ago(1)}), encoding="utf-8"),
     "running", "its work after the restart of the bot", "live"),
    ("a restart that is under way",
     lambda bot: config.REBOOT_MSG_FILE.write_text(json.dumps(_RESTART), encoding="utf-8"),
     "running", "its work after the restart of the bot", "live"),
    ("a chain that waits for the owner's answer",
     lambda bot: _chain(bot, "review_code", "verify", paused="needs_input"),
     "paused", "Chain (ship) at review code (needs the owner's answer)", "run"),
    ("a chain whose release check found something",
     lambda bot: _chain(bot, "merge", paused="phantom_detected"),
     "paused", "Chain (ship) at merge (release check flagged claims)", "run"),
    ("a chain whose retries are used up", lambda bot: _chain(bot, paused="retry_max"),
     "paused", "no account could take it, no retry left", "run"),
    ("a chain paused before reasons were kept", lambda bot: (
        _chain(bot), bot._store.set_autopilot_chain_status("s1", "paused")),
     "paused", "Chain (ship) at verify (it is paused)", "run"),
    ("a timer that only the owner ends", lambda bot: _timer(bot, 30, asks_owner=True),
     "paused", "its timer for the deploy", "run"),
    ("a watch that only the owner ends", lambda bot: _watch(bot, asks_owner=True),
     "paused", "it watches the bench", "run"),
    ("a message with a choice to make",
     lambda bot: replay_queue.write_queue([{"qid": "1", "channel_id": "101", "prompt": "x",
                                            "status": "awaiting_choice"}]),
     "paused", "a message with a choice still to make", "run"),
    ("a question to the other machine",
     lambda bot: bot._store.peer_put_asked({"id": "a", "thread_id": "101", "status": "asked"}),
     "paused", "its question to the other machine", "run"),
]


def test_still_to_come() -> None:
    print("\n[a child whose answer is there and whose work is not]")
    timeout, ceiling = config.ORCH_WAVE_TIMEOUT_MIN, config.ORCH_WAVE_MAX_MIN
    for what, begin, state, words, clocks in _STILL_TO_COME:
        bot, parent = _wave()
        begin(bot)
        child = orch._child_state(bot, "101")
        _check(child.state == state and not child.settled and words in child.note,
               f"{what}: {state}, and it says so ({child.state}: {child.note})")
        _lands(bot)
        _check(not parent.spawn_wave_released and not bot.messenger.posts and not bot.resumes,
               f"{what}: the answer before it tells the parent nothing")
        _all_over(bot)
        _check(orch._child_state(bot, "101").state == "completed", f"{what}: then it is done")
        _lands(bot)
        _check(parent.spawn_wave_released and len(bot.resumes) == 1
               and "1/1 children back" in bot.messenger.posts[-1].text,
               f"{what}: the parent hears once, at the end")

        for minutes, waits in ((timeout + 5, ("live", "stand still")),
                               (ceiling + 5, ("stand still",))):
            bot, parent = _wave(minutes=minutes)
            begin(bot)
            _sweeps(bot)
            _check(parent.spawn_wave_released == (clocks not in waits),
                   f"{what}: after {minutes} minutes the wave "
                   f"{'waits on' if clocks in waits else 'is released'}")
            if parent.spawn_wave_released:
                said = bot.messenger.posts[-1].text + str(orch._get_payloads(bot))
                _check("released early" in said and words in said
                       and "never reported back" not in said,
                       f"{what}: the parent hears what it is, not that it is gone")
                _check(parent.spawn_wave_left == {"101": state},
                       f"{what}: the release writes down that it was not done")
            _all_over(bot)

        bot, parent = _wave(minutes=13 * 60)
        begin(bot)
        _sweeps(bot)
        _check(parent.spawn_wave_released == (clocks != "stand still"),
               f"{what}: after 13 hours nobody waits on, unless the clocks stand still")
        _all_over(bot)


def test_a_chain_and_a_restart() -> None:
    print("\n[a chain that stopped between two steps for a restart of the bot]")
    late = config.ORCH_WAVE_TIMEOUT_MIN + 5
    bot, parent = _wave(minutes=late)
    _chain(bot)
    bot._runner.is_draining = True
    _sweeps(bot)
    _check(not parent.spawn_wave_released and not bot.messenger.posts,
           "it goes on after the restart, so the wave waits past the 45 minutes")
    bot._runner.is_draining = False
    _sweeps(bot)
    _check(parent.spawn_wave_released, "a restart that is called off starts no chain, and the clock counts again")
    _all_over(bot)

    bot, parent = _wave(minutes=late)
    _chain(bot)
    config.REBOOT_REQUEST_DEFERRED_FILE.write_text(json.dumps(
        {"channel_id": "555", "resume_prompt": "x", "blocked_at": _ago(1)}), encoding="utf-8")
    _sweeps(bot)
    _check(parent.spawn_wave_released, "while a restart is only put off, what a crash left behind is let go")
    _all_over(bot)

    bot, parent = _wave(minutes=config.ORCH_WAVE_MAX_MIN + 5)
    _chain(bot)
    bot._runner.is_draining = True
    _sweeps(bot)
    _check(parent.spawn_wave_released, "and the ceiling of a wave holds here too")
    _all_over(bot)


def test_other_threads_are_not_mine() -> None:
    print("\n[what is ahead of another thread]")
    bot, _ = _wave(2)
    for _what, begin, *_ in _STILL_TO_COME:
        begin(bot)
        if orch._child_state(bot, "102").state != "completed":
            _check(False, f"{_what}: only its own child has it")
        _all_over(bot)
    _check(True, "what one child has ahead of it says nothing about the other")
    parent_only, _ = _wave()
    parent_only._store.add_wake("p", "100", _ahead(30))
    _check(orch._child_state(parent_only, "101").state == "completed",
           "a timer of the parent does not hold its child")


def _limited_nudge(bot) -> None:
    _limited(bot)
    bot._store.get_instance("q-1").prompt = f"{lifecycle._NUDGE_PREFIX} go on"


def _limited_plan_check(bot) -> None:
    run = _inst("q-9", "s9", InstanceStatus.COMPLETED, created=_ago(1))
    run.origin = InstanceOrigin.PLAN_CHECK
    bot._store.put(run)
    _limited(bot, "q-9")


def _limited_and_went_on(bot) -> None:
    _limited(bot)
    bot._store.put(_inst("q-9", "s1", InstanceStatus.COMPLETED, created=_ahead(1)))


def _timer_going_off(bot) -> None:
    _timer(bot, -1)
    bot._store.firing_wakes.update(w.id for w in bot._store.one_shot_wakes("101"))


# Things that are stored for a child and that never happen, or are told elsewhere.
_NOT_TO_COME = [
    ("the retry of a nudge", _limited_nudge),
    ("the retry of a plan check without its chain", _limited_plan_check),
    ("a retry that the session has gone on without", _limited_and_went_on),
    ("a turn that the weekly brake holds, which is a state of its own",
     lambda bot: replay_queue.write_queue([{"qid": "1", "channel_id": "101", "prompt": "x",
                                            "lane": "brake", "status": "queued"}])),
    ("a restart with nothing to do after it",
     lambda bot: bot._runner.reboots.append({**_RESTART, "resume_prompt": ""})),
    ("a restart that was put off for too long",
     lambda bot: config.REBOOT_REQUEST_DEFERRED_FILE.write_text(json.dumps(
         {**_RESTART, "blocked_at": _ago(config.REBOOT_DEFERRED_TTL_SECS / 60 + 1)}),
         encoding="utf-8")),
    ("the timer whose turn this is", _timer_going_off),
]


def test_what_is_not_still_to_come() -> None:
    print("\n[what only looks as if it were still to come]")
    for what, begin in _NOT_TO_COME:
        bot, _ = _wave()
        begin(bot)
        coming = orch._still_to_come(bot, "101")
        _check(not coming, f"{what} ({len(coming)})")
        _all_over(bot)

    bot, _ = _wave()
    _limited_chain(bot)
    coming = orch._still_to_come(bot, "101")
    _check(len(coming) == 1, f"a chain and the run it waits for are one thing ({len(coming)})")
    _all_over(bot)
    _timer(bot, -30)
    note = orch._child_state(bot, "101").note
    _check("until" not in note, f"a time that is over is no time to wait for ({note})")
    _all_over(bot)
    _chain(bot, paused="needs_input")
    _timer(bot, 30)
    child = orch._child_state(bot, "101")
    _check(child.state == "running" and child.note.startswith("its timer"),
           f"what goes on by itself is told before what waits for the owner ({child.note})")
    _all_over(bot)

    _check(not still_to_come.at_work("101", "s1"), "nobody is at work in it now")
    chain_directive._chain_drainers.add("s1")
    _check(still_to_come.at_work("101", "s1"),
           "a chain is at work from the moment it is put together")
    chain_directive._chain_drainers.discard("s1")


def test_clocks_stand_still_for_a_braked_timer() -> None:
    print("\n[a timer that the weekly brake holds]")
    real = usage_brake.holding_now
    usage_brake.holding_now = lambda store: usage_brake.Decision(True, "a test")
    try:
        for started, held in ((False, True), (True, False)):
            bot, parent = _wave(minutes=config.ORCH_WAVE_TIMEOUT_MIN + 5)
            _timer(bot, -30, owner_started=started)
            _sweeps(bot)
            _check(parent.spawn_wave_released != held,
                   "a due timer that the brake holds stops the clocks" if held else
                   "one that the owner started is not held, so it stops nothing")
            _all_over(bot)
        bot, parent = _wave(minutes=config.ORCH_WAVE_MAX_MIN + 5)
        _timer(bot, 30)
        _sweeps(bot)
        _check(parent.spawn_wave_released, "nor is one that is not due yet")
        _all_over(bot)
    finally:
        usage_brake.holding_now = real


def test_clocks_count_again_after_a_hold() -> None:
    print("\n[the clocks after a wait for room]")
    bot, parent = _wave(minutes=config.ORCH_WAVE_TIMEOUT_MIN + 300)
    _limited(bot)
    _sweeps(bot)
    _check(not parent.spawn_wave_released, "nothing is late while a usage limit holds it")
    # The retry goes: the bot stamps the thread, and the run is at work.
    run = bot._store.get_instance("q-1")
    run.status, run.cooldown_retry_at, run.cooldown_channel_id = InstanceStatus.RUNNING, None, None
    info = bot._forums.thread_to_project("101")[1]
    info.brake_released_at = (datetime.now(timezone.utc) - timedelta(minutes=5)).timestamp()
    _sweeps(bot)
    _check(not parent.spawn_wave_released, "the 45 minutes begin again when it goes on")
    info.brake_released_at -= config.ORCH_WAVE_TIMEOUT_MIN * 60
    _sweeps(bot)
    _check(parent.spawn_wave_released, "and end again")


def test_the_turn_itself_still_has_the_thread() -> None:
    print("\n[a look waits until the thread is let go of]")

    async def turn(bot, inside=None, times=1) -> None:
        async with cmd_state._get_channel_lock("101"):
            for _ in range(times):
                await orch.post_parent_callback(bot, "101", "COMPLETED", "")
            await _drain()
            _check(not bot.messenger.posts and not bot.resumes,
                   "nothing is said while the turn still has its thread")
            _check(orch._child_state(bot, "101").state == "running",
                   "and until then the child counts as at work")
            if inside:
                inside()
        for _ in range(4):
            await _drain()

    bot, parent = _wave()
    asyncio.run(turn(bot, times=3))
    _check(parent.spawn_wave_released and len(bot.resumes) == 1,
           "the parent hears once, right after")
    bot, parent = _wave()
    asyncio.run(turn(bot, inside=lambda: chain_directive._pending_chains.update(s1=None)))
    _check(not parent.spawn_wave_released and not bot.messenger.posts,
           "a chain that the turn asked for on its way out is seen")
    _all_over(bot)
    bot, parent = _wave(2)
    _chain(bot, "build", in_hand=True, session="s2")
    asyncio.run(turn(bot, times=3))
    _check(len(bot.messenger.posts) == 1 and "1/2 children back" in bot.messenger.posts[0].text,
           f"three calls in one turn are one look, and one line ({len(bot.messenger.posts)})")
    _all_over(bot, "102", "s2")
    _check(not orch._WAITING_LOOKS, "no look stays behind")

    async def swept_during_a_turn(bot) -> None:
        async with cmd_state._get_channel_lock("101"):
            await _sweep_and_drain(bot)

    bot, parent = _wave(minutes=config.ORCH_WAVE_TIMEOUT_MIN + 5)
    asyncio.run(swept_during_a_turn(bot))
    _check(not parent.spawn_wave_released, "a sweep during a turn does not give up on its child")


def test_two_children_one_with_a_chain() -> None:
    print("\n[two children, one of them builds]")
    bot, parent = _wave(2)
    _chain(bot, "build", "review_code", in_hand=True, session="s2")
    _lands(bot, "101")
    _check([p.text for p in bot.messenger.posts] == [
        "Spawn wave: 1/2 children back. Still waiting on Child 2 "
        "(not finished yet: Chain (ship) at build)."],
           "the one that is done gives one line, which says what the other is at")
    for step in ("build", "review_code", "verify"):
        bot._store.set_autopilot_chain("s2", [step, "merge"])
        _lands(bot, "102")
    _check(len(bot.messenger.posts) == 1 and not bot.resumes,
           "the steps of the other one give no line of their own")
    _all_over(bot, "102", "s2")
    _lands(bot, "102")
    _check(parent.spawn_wave_released and len(bot.resumes) == 1
           and "2/2 children back" in bot.messenger.posts[-1].text,
           "the end of its chain closes the wave")

    # Another one that is done gives its line, also when one is still to start.
    bot, parent = _wave(3)
    _chain(bot, paused="needs_input", session="s2")
    bot._store.add_wake("p", "103", _ahead(30))
    bot._forums.thread_to_project("103")[1].session_id = None
    _lands(bot, "101")
    line = bot.messenger.posts[-1].text
    _check("WAITING FOR THE OWNER: Chain (ship) at verify (needs the owner's answer)" in line,
           "a child that waits for the owner is named as one")
    _check("Child 3 (not started yet: its timer (until " in line,
           "a child without a run can have a timer already")
    _all_over(bot, "102", "s2")
    for wake in bot._store.one_shot_wakes("103"):
        bot._store.delete_schedule(wake.id)


def test_a_first_turn_is_a_start() -> None:
    print("\n[a child in its first turn]")

    def state(bot, tid):
        return orch._child_state(bot, tid).state

    # A thread learns its session when its first turn ends, so its records are empty.
    bot, parent = _wave(3, live_channels=["102"])
    for tid in ("102", "103"):
        bot._forums.thread_to_project(tid)[1].session_id = None
    _lands(bot, "101")
    _check([p.text for p in bot.messenger.posts] == [
        "Spawn wave: 1/3 children back. Still waiting on Child 2 (still running), "
        "Child 3 (never started)."],
           f"only a child that nobody works on is called never started "
           f"({[p.text for p in bot.messenger.posts]})")
    _check(not parent.spawn_wave_released, "neither of them is back")

    async def on_its_way(bot) -> None:
        async with cmd_state._get_channel_lock("103"):
            _check(state(bot, "103") == "running",
                   "from the message on it has begun, before there is a run")

    asyncio.run(on_its_way(bot))
    _check(state(bot, "103") == "pending", "and without a turn it has not")
    cancelled = (datetime.now(timezone.utc) - timedelta(minutes=10)).timestamp()
    for tid in ("102", "103"):
        bot._forums.thread_to_project(tid)[1].held_cancelled_at = cancelled
    _check(state(bot, "102") == "running" and state(bot, "103") == "killed",
           "a cancelled start that got another message after all is at work")


def _released_early(**kw):
    """A wave that was released while its only child waited for the owner."""
    bot, parent = _wave(minutes=config.ORCH_WAVE_TIMEOUT_MIN + 5, **kw)
    _chain(bot, "review_loop", "build", paused="review_did_not_converge")
    _sweeps(bot)
    assert parent.spawn_wave_released
    return bot, parent


def test_released_while_it_waits_for_the_owner() -> None:
    print("\n[released while a child waits for the owner]")
    bot, parent = _released_early()
    post, prompt = bot.messenger.posts[-1].text, next(iter(orch._get_payloads(bot).values()))["prompt"]
    label = ("WAITING FOR THE OWNER: Chain (ship) at review loop "
             "(plan review did not converge)")
    _check(label in post and label in prompt, "both say which step waits, and why")
    _check("0/1 children back" in post and "never reported back" not in prompt,
           "it does not count as back, and not as lost either")
    _check("do not answer it for them" in prompt, "the parent leaves the answer to the owner")
    _forget(bot)

    _chain(bot, "build", "review_code", in_hand=True)
    _lands(bot)
    _sweeps(bot)
    _check(not bot.messenger.posts and not parent.spawn_late_reported_thread_ids,
           "a step after that does not use up the one late report")
    _all_over(bot)
    _lands(bot)
    _check(len(bot.resumes) == 1 and "Late report" in bot.messenger.posts[-1].text,
           "the end of the work does")
    _lands(bot)
    _sweeps(bot)
    _check(len(bot.messenger.posts) == 1, "and there is only one")

    # The owner starts another build in a child the parent has heard about.
    _chain(bot, "build", in_hand=True)
    _lands(bot)
    _all_over(bot)
    _lands(bot)
    _sweeps(bot)
    _check(len(bot.messenger.posts) == 1, "work begun after the late report starts no new one")
    bot, parent = _wave()
    _lands(bot)
    _forget(bot)
    _chain(bot, "build", in_hand=True)
    _lands(bot)
    _all_over(bot)
    _lands(bot)
    _sweeps(bot)
    _check(not bot.messenger.posts, "nor does work begun in a child that was back in time")


def test_ended_without_a_word() -> None:
    print("\n[a chain that ends without a run: Merge, Discard, given up at a restart]")
    bot, parent = _released_early()
    _forget(bot)
    _sweeps(bot)
    _check(not bot.messenger.posts, "a sweep says nothing while the child still waits")
    _all_over(bot)
    _sweeps(bot)
    _check(len(bot.messenger.posts) == 1 and len(bot.resumes) == 1
           and "Late report" in bot.messenger.posts[-1].text, "one sweep later the parent knows")
    _sweeps(bot)
    _check(len(bot.messenger.posts) == 1, "the next sweep has nothing to add")

    bot, parent = _wave()
    _chain(bot, paused="needs_input")
    _lands(bot)
    _all_over(bot)
    _check(_sweeps(bot) == 1 and parent.spawn_wave_released and len(bot.resumes) == 1,
           "in an open wave one sweep closes it")

    # The bot reads its state again after a restart.
    bot, parent = _released_early()
    _forget(bot)
    bot._store.save()
    again = StateStore(bot._store._file, bot._store._results_dir)
    again.clear_autopilot_chain("s1")
    bot._store = again
    _sweeps(bot)
    _check(len(bot.messenger.posts) == 1, "a restart in between loses nothing")

    bot, parent = _released_early()
    _forget(bot)
    _all_over(bot)
    del bot._forums._threads["101"]
    _sweeps(bot)
    _check(not bot.messenger.posts and not parent.spawn_late_reported_thread_ids,
           "a child whose thread is gone is not reported, and not marked as reported either")


def test_what_the_sweep_leaves_alone() -> None:
    print("\n[released waves that owe nothing]")
    bot, parent = _wave(2, minutes=config.ORCH_WAVE_TIMEOUT_MIN + 5)
    bot._store.get_instance("q-1").status = InstanceStatus.FAILED
    _chain(bot, paused="needs_input", session="s2")
    _sweeps(bot)
    _check(parent.spawn_wave_left == {"102": "paused"}
           and parent.spawn_wave_unresolved_thread_ids == ["101", "102"],
           "the release tells a child that failed from one that was not done")
    _forget(bot)
    _sweeps(bot)
    _lands(bot, "101")
    _check(not bot.messenger.posts, "a child that had failed is not told again")
    bot._store.put(_inst("q-9", "s1", InstanceStatus.COMPLETED, created=_ahead(1)))
    _sweeps(bot)
    _check(not bot.messenger.posts, "the sweep does not follow it either")
    _lands(bot, "101")
    _check(len(bot.messenger.posts) == 1 and "Late report" in bot.messenger.posts[-1].text,
           "a retry that does work is still told when it is done")
    _all_over(bot, "102", "s2")

    bot, parent = _released_early()
    parent.spawn_wave_left = None  # as the bot wrote it before this was kept
    _forget(bot)
    _all_over(bot)
    _sweeps(bot)
    _check(not bot.messenger.posts and not bot.resumes,
           "a wave released before the update starts nothing after it")

    bot, parent = _released_early()
    parent.created_at = _ago((LATE_REPORT_OWED_FOR + timedelta(hours=1)).total_seconds() / 60)
    _forget(bot)
    _all_over(bot)
    _sweeps(bot)
    _check(not bot.messenger.posts and parent.late_reports_owed() == [],
           "two weeks later nothing is owed any more")

    bot, parent = _released_early()
    parent.created_at = _ago(13 * 60)
    _forget(bot)
    _all_over(bot)
    _sweeps(bot)
    _check(len(bot.messenger.posts) == 1 and not bot.resumes
           and bot.messenger.posts[-1].buttons is not None,
           "after 12 hours the report comes with a button and wakes nobody")

    # The parent's thread is not there for now, for example right after a start.
    bot, parent = _released_early()
    _forget(bot)
    _all_over(bot)
    threads = bot._forums._threads
    held = threads.pop("100")
    _sweeps(bot)
    _check(not parent.spawn_late_reported_thread_ids, "without its thread nothing is used up")
    threads["100"] = held
    _sweeps(bot)
    _check(len(bot.messenger.posts) == 1, "the report comes once the thread is there again")


def test_a_helper_run_is_no_result() -> None:
    print("\n[a helper run in the child's session]")
    for origin in sorted(NOT_A_TURN, key=lambda o: o.value):
        bot, parent = _wave()
        bot._store.get_instance("q-1").summary = "THE RESULT"
        helper = _inst("q-h", "s1", InstanceStatus.FAILED, created=_ahead(1), summary="HELPER")
        helper.origin = origin
        bot._store.put(helper)
        child = orch._child_state(bot, "101")
        _lands(bot)
        _check(child.state == "completed" and child.inst.id == "q-1"
               and bot.resumes and "THE RESULT" in bot.resumes[0][1]
               and "HELPER" not in bot.resumes[0][1],
               f"a failed {origin.value} run is not taken for how the child ended")


# --- How it ended, read from what is there ----------------------------------


_CARD_TEXT = """Done.
```recap
HEADLINE: Login no longer drops the session
NOW:
- Sessions survive a deploy
- The token is refreshed before it expires
DECIDED:
- A failed refresh logs the user out. Rejected: retrying forever.
```
"""


class _Built:
    """A child that built something in a repository of its own, up to its commit step.
    Its first answer is run q-1, its steps are t-2 (which gave the branch its name) to
    t-5, and none of them is merged or discarded yet."""

    BRANCH = f"{config.BRANCH_PREFIX}/t-2"

    def __init__(self, main: str = "master") -> None:
        self.bot, self.parent = _wave(minutes=30)
        self.store, self.main = self.bot._store, main
        self.repo = Path(tempfile.mkdtemp(dir=_DIR, prefix="repo-"))
        self.git("init", "-q", "-b", main)
        self.git("config", "user.name", "T")
        self.git("config", "user.email", "t@example.com")
        self.git("commit", "-q", "--allow-empty", "-m", "begin")
        self.git("checkout", "-q", "-b", self.BRANCH)
        self.git("commit", "-q", "--allow-empty", "-m", "the work")
        self.git("checkout", "-q", main)
        self.write(self.store.get_instance("q-1"), "The plan.")
        for number, origin in enumerate(("build", "review_code", "verify", "commit"), start=2):
            self.step(f"t-{number}", origin, minutes_ago=20 - number)

    def git(self, *args: str, at: datetime | None = None) -> str:
        env = {**os.environ, **({"GIT_COMMITTER_DATE": at.isoformat()} if at else {})}
        return subprocess.run(["git", *args], cwd=self.repo, check=True, env=env,
                              capture_output=True, text=True).stdout.strip()

    def step(self, iid: str, origin: str, *, minutes_ago: float,
             status=InstanceStatus.COMPLETED, **fields) -> Instance:
        run = _inst(iid, "s1", status, created=_ago(minutes_ago))
        run.origin, run.channel_id, run.repo_path = InstanceOrigin(origin), "101", str(self.repo)
        run.branch, run.original_branch = self.BRANCH, self.main
        for name, value in fields.items():
            setattr(run, name, value)
        self.store.put(run)
        self.write(run, f"What {iid} said.")
        return run

    def write(self, run: Instance, text: str) -> None:
        path = _DIR / f"{self.repo.name}-{run.id}.md"
        path.write_text(text, encoding="utf-8")
        run.result_file = str(path)

    def drop_branch(self) -> None:
        """What a merge and a discard both do to it."""
        self.git("branch", "-q", "-D", self.BRANCH)
        for run in self.store.list_instances(all_=True):
            run.branch = run.worktree_path = None

    def merge(self, subject: str, *, minutes_ago: float = 0) -> None:
        at = datetime.now(timezone.utc) - timedelta(minutes=minutes_ago)
        self.git("merge", "-q", "--no-ff", "-m", subject, self.BRANCH, at=at)
        self.drop_branch()

    def by_hand(self, subject: str = "") -> None:
        """The branch goes without the bot, so its runs still carry the name."""
        if subject:
            self.git("merge", "-q", "--no-ff", "-m", subject, self.BRANCH)
        self.git("branch", "-q", "-D", self.BRANCH)

    def second_build(self, *, merged: bool = True) -> None:
        """A build after it with a branch of its own, t-7, merged by the bot or not yet."""
        branch = f"{config.BRANCH_PREFIX}/t-7"
        self.git("checkout", "-q", "-b", branch, self.main)
        self.git("commit", "-q", "--allow-empty", "-m", "more work")
        self.git("checkout", "-q", self.main)
        if merged:
            self.git("merge", "-q", "--no-ff", "-m", f"Merge {branch} ([t-8])", branch)
            self.git("branch", "-q", "-D", branch)
        left = None if merged else branch
        self.step("t-7", "build", minutes_ago=3, branch=left)
        self.step("t-8", "commit", minutes_ago=2, branch=left)

    def failed_merge(self, run: str = "t-5", branch: str = BRANCH) -> None:
        self.store.set_pending_merge(
            run, session_id="s1", channel_id="101", repo_name="r", message="conflict",
            branch=branch, target=self.main)

    def card(self, *, by: str = "t-5", **fields) -> None:
        """The end card, and the run that wrote its words."""
        self.store.put_recap("101", {
            "msg_id": "m", "posted_at": datetime.now(timezone.utc).timestamp(),
            "headline": "Login no longer drops the session", "open_items": [],
            "instance_id": "t-5", **fields})
        run = self.step("t-6", "recap", minutes_ago=1, parent_id=by)
        self.write(run, _CARD_TEXT)

    def ending(self, *, ended: bool = True):
        return asyncio.run(how_it_ended.of_thread(self.store, "101", "s1", ended=ended))


def _forget_the_build(work: _Built) -> None:
    for iid in ("t-2", "t-3"):
        del work.store._instances[iid]


_MERGED = "merged into {main} as {sha}"
_DISCARDED = "discarded: its branch is gone and {main} has no merge of it"
_GONE = "its branch claude-bot/t-2 is gone and {main} has no merge commit of it"
_WAITS = "its branch claude-bot/t-2 waits for the owner's Merge or Discard"
# What happened to the branch, and how the parent is told.
_BRANCH_ENDINGS = [
    ("merged by the bot", lambda w: w.merge("Merge claude-bot/t-2 ([t-5])"), _MERGED),
    ("merged by hand", lambda w: w.merge("Merge claude-bot/t-2"), _MERGED),
    ("merged on a run of its own under another branch name",
     lambda w: w.merge("Merge claude-bot/t-0 ([t-5])"), _MERGED),
    ("merged, and the build's own run is cleaned up",
     lambda w: (w.merge("Merge claude-bot/t-2 ([t-5])"), _forget_the_build(w)), _MERGED),
    ("discarded", _Built.drop_branch, _DISCARDED),
    ("discarded, next to the merge of another thread",
     lambda w: w.merge("Merge claude-bot/t-25 ([t-51])"), _DISCARDED),
    ("discarded, after the merge of an earlier build of its own",
     lambda w: w.merge("Merge claude-bot/t-2 ([t-5])", minutes_ago=600), _DISCARDED),
    ("still there", lambda w: None, _WAITS),
    ("still there without a commit",
     lambda w: w.git("branch", "-q", "-f", w.BRANCH, w.main),
     "its branch claude-bot/t-2 has nothing that {main} does not have"),
    ("to be merged at a set time",
     lambda w: w.store.set_scheduled_merge(
         "t-5", session_id="s1", channel_id="101", repo_name="r", branch=w.BRANCH,
         merge_at=_ahead(60)),
     "its branch claude-bot/t-2 is merged soon, unless the owner holds it"),
    ("a merge that failed", _Built.failed_merge,
     "its merge into {main} failed and waits for the owner"),
    ("a merge that failed and was then done by hand",
     lambda w: (w.failed_merge(), w.by_hand("Merge claude-bot/t-2")), _MERGED),
    ("merged and deleted by hand", lambda w: w.by_hand("Merge claude-bot/t-2"), _MERGED),
    ("merged by hand, with words of its own",
     lambda w: w.by_hand("Merge claude-bot/t-2: the login keeps its session"), _MERGED),
    ("merged by hand, with the words git gives it",
     lambda w: w.by_hand("Merge branch 'claude-bot/t-2'"), _MERGED),
    ("merged by hand, with git's words on another branch than master",
     lambda w: w.by_hand("Merge branch 'claude-bot/t-2' into main"), _MERGED),
    ("deleted by hand", _Built.by_hand, _GONE),
    ("deleted by hand, next to a merge of another thread by hand",
     lambda w: w.by_hand("Merge branch 'claude-bot/t-25'"), _GONE),
    ("a second build with a branch of its own", lambda w: w.second_build(merged=False),
     f"{_WAITS.replace('t-2', 't-7')}; {_WAITS}"),
    ("a second build with a branch of its own, after a failed merge that was done by hand",
     lambda w: (w.second_build(merged=False), w.failed_merge(),
                w.by_hand("Merge claude-bot/t-2")),
     _WAITS.replace("t-2", "t-7")),
    ("a second build whose merge failed too, after one that was done by hand",
     lambda w: (w.second_build(merged=False), w.failed_merge(),
                w.by_hand("Merge claude-bot/t-2"), w.failed_merge("t-8", "claude-bot/t-7")),
     "its merge into {main} failed and waits for the owner"),
    ("a second build that is merged, while the branch of the first still waits",
     _Built.second_build, f"{_MERGED}; {_WAITS}"),
    ("a second build that is merged, after one whose branch was deleted by hand",
     lambda w: (w.by_hand(), w.second_build()), _MERGED),
    ("a second build that failed before it had a branch, after one that still waits",
     lambda w: w.step("t-7", "build", minutes_ago=3, status=InstanceStatus.FAILED,
                      branch=None, original_branch=None),
     f"stopped at build; {_WAITS}"),
    ("a second build that failed before it had a branch, after one that was merged",
     lambda w: (w.merge("Merge claude-bot/t-2 ([t-5])"),
                w.step("t-7", "build", minutes_ago=3, status=InstanceStatus.FAILED,
                       branch=None, original_branch=None)),
     "stopped at build"),
    ("a target that git does not know",
     lambda w: (w.drop_branch(), w.git("branch", "-q", "-m", "trunk")),
     "git could not say whether its branch was merged into {main}"),
    ("a repository that is gone", lambda w: (w.drop_branch(), shutil.rmtree(w.repo)),
     "git could not say whether its branch was merged into {main}"),
    ("a repository that is gone, with the branch still on its runs",
     lambda w: shutil.rmtree(w.repo),
     "git could not say what became of its branch claude-bot/t-2"),
]


def test_how_the_branch_ended() -> None:
    print("\n[what became of a child's branch]")
    for what, happens, told in _BRANCH_ENDINGS:
        for main in ("master", "main") if _MERGED in told else ("master",):
            work = _Built(main)
            happens(work)
            sha = work.git("rev-parse", "--short", "HEAD") if work.repo.exists() else ""
            how = work.ending().how
            _check(how == told.format(main=main, sha=sha), f"{what} ({main}): {how}")

    bot, _ = _wave()
    ending = asyncio.run(how_it_ended.of_thread(bot._store, "101", "s1", ended=True))
    _check(ending == how_it_ended.Ending(), "a child that built nothing has no ending to tell")
    ending = asyncio.run(how_it_ended.of_thread(bot._store, "555", None, ended=True))
    _check(ending == how_it_ended.Ending(), "nor has one that never ran")


def test_how_the_chain_ended() -> None:
    print("\n[where a child's chain stopped, and its end card]")
    waits = "; its branch claude-bot/t-2 waits for the owner's Merge or Discard"
    failed, killed = InstanceStatus.FAILED, InstanceStatus.KILLED
    for origin, status, told in (
        ("verify", failed, "stopped at verify"),
        ("review_code", InstanceStatus.COMPLETED, "stopped after review code"),
        ("sensor_fix", killed, "stopped at sensor fix"),
        ("plan_check_apply", failed, "stopped at plan check"),
        ("commit", failed, "stopped at commit"),
        ("commit", InstanceStatus.COMPLETED, ""),
        ("direct", InstanceStatus.COMPLETED, ""),
    ):
        work = _Built()
        work.step("t-9", origin, minutes_ago=2, status=status)
        _check(work.ending().how == (told + waits).removeprefix("; "),
               f"last came {origin} ({status.value}): {told or 'nothing about a step'}")
        helper = work.step("t-10", "tldr", minutes_ago=1, status=failed)
        _check(work.ending().how == (told + waits).removeprefix("; "),
               f"last came {origin}: a {helper.origin.value} run after it changes nothing")

    work = _Built()
    work.merge("Merge claude-bot/t-2 ([t-5])")
    work.card(open_items=["Tick the box on the site"])
    ending = work.ending()
    _check(ending.how == f"merged into master as {work.git('rev-parse', '--short', 'HEAD')}",
           "with an end card nothing has stopped anywhere")
    _check(ending.card.splitlines() == [
        "Login no longer drops the session", "Sessions survive a deploy",
        "The token is refreshed before it expires",
        "Decided: A failed refresh logs the user out. Rejected: retrying forever.",
        "Still open, for the owner: Tick the box on the site"],
           f"the card's own words come along ({ending.card!r})")
    _check(work.ending(ended=False) == how_it_ended.Ending(files=ending.files),
           "while it is still at work only its reports are named")
    work = _Built()
    work.step("t-9", "verify", minutes_ago=2)
    work.card(by="t-9", instance_id="t-9")
    _check(work.ending().how == waits.removeprefix("; "),
           f"also when its last step is not a closing one ({work.ending().how})")

    work = _Built()
    work.card(by="t-3")
    _check(work.ending().card == "Login no longer drops the session",
           "the words of an earlier card do not go under a newer one")
    work.step("t-9", "build", minutes_ago=-1, status=failed)
    _check(work.ending().card == "" and work.ending().how.startswith("stopped at build"),
           "a card from before the last step says nothing about it")
    work = _Built()
    work.card()
    work.step("t-9", "direct", minutes_ago=-1)
    _check(work.ending().card.startswith("Login"), "a question after the card leaves it standing")


def test_the_reports_it_names() -> None:
    print("\n[the reports a parent is pointed at]")

    def names(work: _Built) -> list[tuple[str, str]]:
        return [(what, Path(path).name.removeprefix(f"{work.repo.name}-"))
                for what, path in work.ending().files]

    work = _Built()
    usual = [("First answer", "q-1.md"), ("Build", "t-2.md"), ("Final check", "t-4.md")]
    _check(names(work) == usual, f"the first answer, the build and its check ({names(work)})")
    work.card()
    _check(names(work) == usual, "the run that wrote the card is not one of them")
    work.step("t-7", "commit", minutes_ago=0.5, status=InstanceStatus.FAILED)
    _check(names(work) == [*usual, ("Last run", "t-7.md")],
           "a last step that went wrong is named too")
    work.step("t-8", "build", minutes_ago=0.4)
    _check(names(work) == [("First answer", "q-1.md"), ("Build", "t-8.md")],
           "the check of an earlier build is not that of the newest")
    Path(work.store.get_instance("t-8").result_file).unlink()
    _check(names(work) == [("First answer", "q-1.md")], "a report that is gone is not named")

    bot, _ = _wave()
    paths = {}
    for iid, minutes in (("q-1", 5), ("q-2", 4), ("q-3", 3)):
        run = bot._store.get_instance(iid) or _inst(iid, "s1", InstanceStatus.COMPLETED)
        run.created_at, paths[iid] = _ago(minutes), _DIR / f"chat-{iid}.md"
        paths[iid].write_text("x", encoding="utf-8")
        run.result_file = str(paths[iid])
        bot._store.put(run)
        ending = asyncio.run(how_it_ended.of_thread(bot._store, "101", "s1", ended=True))
        wanted = (("Full report", str(paths[iid])),)
        if iid != "q-1":
            wanted = (("First answer", str(paths["q-1"])), *wanted)
        _check(ending.files == wanted, f"without a build: the first and the last ({iid})")
    # The thread went on in a fresh session. Its first answer is still its first.
    first = bot._store.get_instance("q-1")
    first.session_id, first.channel_id = "s0", "101"
    ending = asyncio.run(how_it_ended.of_thread(bot._store, "101", "s1", ended=True))
    _check(ending.files == wanted, f"also when that was in an older session ({ending.files})")


def test_the_parent_hears_how_it_ended() -> None:
    print("\n[one message, with how the whole chain ended]")
    work = _Built()
    work.merge("Merge claude-bot/t-2 ([t-5])")
    work.card(open_items=["Tick the box"])
    _lands(work.bot)
    sha = work.git("rev-parse", "--short", "HEAD")
    post, prompt = work.bot.messenger.posts[-1].text, work.bot.resumes[0][1]
    _check(f"Merged into master as {sha}." in post and "Login no longer drops" in post,
           "the thread shows how it ended, in the words of the end card")
    lines = prompt.splitlines()
    _check(f"  How it ended: merged into master as {sha}" in lines
           and "  Its end card says: Login no longer drops the session" in lines
           and "  Still open, for the owner: Tick the box" in lines,
           "the parent reads the same, each line under its child")
    for what, iid in (("First answer", "q-1"), ("Build", "t-2"), ("Final check", "t-4")):
        path = work.store.get_instance(iid).result_file
        _check(f"  {what}: {path}" in lines, f"and is pointed at the report: {what}")
    _check("What t-5 said" not in prompt, "the commit step's own answer is not passed off as it")

    # The same words in a late report, and a wave with two endings.
    work = _Built()
    _chain(work.bot, "verify", paused="needs_input")
    work.parent.created_at = _ago(config.ORCH_WAVE_TIMEOUT_MIN + 5)
    _sweeps(work.bot)
    said = work.bot.messenger.posts[-1].text
    _check(work.parent.spawn_wave_released and "Merge or Discard" not in said,
           "how it ended is not told of a child that is still at it")
    _forget(work.bot)
    work.drop_branch()
    _all_over(work.bot)
    _sweeps(work.bot)
    _check("Late report" in work.bot.messenger.posts[-1].text
           and "Discarded: its branch is gone" in work.bot.messenger.posts[-1].text,
           "a late report says it as well")


def _threads_as_stored(work: _Built) -> None:
    """The clean-up reads the children's sessions from what the bot keeps on disk."""
    work.store.set_platform_state("discord", {"forum_projects": {"r": {"threads": {
        "100": {"session_id": "sp"}, "101": {"session_id": "s1"}}}}})


def test_what_the_message_names_is_kept() -> None:
    print("\n[the clean-up leaves what a report will name]")
    named = {"q-p", "q-1", "t-2", "t-4", "t-5", "t-6"}

    def cleaned(work: _Built) -> set[str]:
        """250 newer runs come in, and the bot cleans up. What is left of this wave?"""
        for number in range(260):
            work.store.put(_inst(f"n-{number}", f"other-{number}", InstanceStatus.COMPLETED,
                                 created=_ahead(10)))
        work.store.archive_old()
        left = {iid for iid in named | {"t-3"} if work.store.get_instance(iid)}
        files = {iid for iid in left - {"q-p"}
                 if Path(work.store.get_instance(iid).result_file).exists()}
        _check(files == left - {"q-p"}, "a run that is kept keeps its report")
        return left

    for what, minutes in (("open", 30), ("released, with a late report still owed",
                                         config.ORCH_WAVE_TIMEOUT_MIN + 5)):
        work = _Built()
        _threads_as_stored(work)
        work.card()
        work.parent.created_at = _ago(minutes)
        _chain(work.bot, "merge", paused="phantom_detected")
        _sweeps(work.bot)
        _check(work.parent.spawn_wave_released == (minutes > 30), f"the wave is {what}")
        left = cleaned(work)
        _check(left == named, f"{what}: the wave and all it will name stay ({sorted(left)})")
        _forget(work.bot)
        _all_over(work.bot)
        _sweeps(work.bot)
        _check(len(work.bot.resumes) == 1 and all(
            f"{iid}.md" in work.bot.resumes[0][1] for iid in ("q-1", "t-2", "t-4")),
               f"{what}: so the report can name them")
        _check(cleaned(work) == set(), f"{what}: once it is out they go like any other run")

    # Owed for two weeks, not for ever.
    work = _Built()
    _threads_as_stored(work)
    work.parent.created_at = _ago(config.ORCH_WAVE_TIMEOUT_MIN + 5)
    _chain(work.bot, "merge", paused="phantom_detected")
    _sweeps(work.bot)
    work.parent.finished_at = _ago((LATE_REPORT_OWED_FOR + timedelta(hours=1)).total_seconds() / 60)
    work.store.clear_autopilot_chain("s1")
    _check("t-2" not in cleaned(work), "after two weeks nothing is kept for it any more")


def test_resume_payload_retention() -> None:
    """Parked resume prompts expire by age instead of piling up forever (S2)."""
    print("\n-- resume payload retention --")
    now = datetime.now(timezone.utc)
    bot = FakeBot({}, [])
    fresh = orch.store_resume_payload(bot, "fresh prompt")
    payloads = orch._get_payloads(bot)
    payloads["old"] = {"prompt": "old prompt",
                       "at": (now - timedelta(days=orch._PAYLOAD_RETENTION_DAYS, hours=1)).isoformat()}
    payloads["legacy"] = "legacy prompt"  # written before entries had a timestamp
    payloads["naive"] = {"prompt": "naive prompt", "at": "2026-01-01T00:00:00"}

    bot._store.save()
    dropped = orch.prune_resume_payloads(bot, now=now)
    _check(dropped == 1, "prune drops exactly the entry past the retention")
    _check("old" not in payloads, "the expired entry is gone")
    _check(fresh in payloads, "an entry inside the retention is kept")
    _check(payloads.get("legacy") == {"prompt": "legacy prompt", "at": now.isoformat()},
           "a legacy string entry is stamped now, not dropped")
    _check(payloads.get("naive", {}).get("at") == now.isoformat(),
           "an entry with an unreadable timestamp is restamped, not dropped")
    _check(bot._store._dirty, "a prune defers its write to the auto-save")

    _check(orch.pop_resume_payload(bot, "legacy") == "legacy prompt",
           "a stamped legacy entry still pops its prompt")
    payloads["bare"] = "bare prompt"
    _check(orch.pop_resume_payload(bot, "bare") == "bare prompt",
           "an unstamped legacy entry still pops its prompt")
    _check(orch.pop_resume_payload(bot, fresh) == "fresh prompt",
           "a new entry pops its prompt")
    _check(orch.pop_resume_payload(bot, fresh) is None, "a popped entry is consumed")

    # The wave sweep is what runs it.
    payloads["old2"] = {"prompt": "x", "at": "2000-01-01T00:00:00+00:00"}
    asyncio.run(_sweep_and_drain(bot))
    _check("old2" not in payloads, "the stale-wave sweep prunes expired payloads")


def main() -> int:
    print("Orchestrator spawn-wave join regression test")
    test_live_child_holds_wave_open()
    test_late_child_report()
    test_still_to_come()
    test_a_chain_and_a_restart()
    test_other_threads_are_not_mine()
    test_what_is_not_still_to_come()
    test_clocks_stand_still_for_a_braked_timer()
    test_clocks_count_again_after_a_hold()
    test_the_turn_itself_still_has_the_thread()
    test_two_children_one_with_a_chain()
    test_a_first_turn_is_a_start()
    test_released_while_it_waits_for_the_owner()
    test_ended_without_a_word()
    test_what_the_sweep_leaves_alone()
    test_a_helper_run_is_no_result()
    test_how_the_branch_ended()
    test_how_the_chain_ended()
    test_the_reports_it_names()
    test_the_parent_hears_how_it_ended()
    test_what_the_message_names_is_kept()
    test_child_states()
    test_wave_seal()
    test_two_waves_on_one_parent()
    test_abandoned_wave_retired_silently()
    test_settled_wave_closed_without_callback()
    test_timeout_disabled()
    test_blocked_resume_cap()
    test_wave_join()
    test_blocked_child()
    test_timeout_sweep()
    test_archived_parent()
    test_reply_directive()
    test_resume_payload_retention()
    print()
    _check(not _COMPLAINTS.lines, f"no look at a wave went wrong {_COMPLAINTS.lines}")
    if _failures:
        print(f"{len(_failures)} FAILURE(S):")
        for f in _failures:
            print(f"  - {f}")
        return 1
    print("All checks passed.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
