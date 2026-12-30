"""Regression test for the pings of the own app (docs/design/app-server.md).

Pinned here: what is new in the inbox, kind by kind, and what is not.

The bot in it is invented (``_app_world.py``), on a frozen clock.

Run:  python scripts/test_app_pings.py             exit 0 = all pass
"""

from __future__ import annotations

import _bootstrap  # noqa: F401

import asyncio
import contextlib
import shutil
import sys
import tempfile
import traceback
from collections.abc import Callable
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from bot import config  # noqa: E402

TMP = Path(tempfile.mkdtemp(prefix="app_pings_"))
config.VAULT_DIR = TMP / "vault"
config.CLAUDE_ACCOUNTS = []

from _app_world import DAY, HOUR, MIN, Stage, iso  # noqa: E402

from bot import auto_update, vault  # noqa: E402
from bot.app_server.model import NOTICES, World  # noqa: E402
from bot.claude.types import InstanceOrigin  # noqa: E402
from bot.discord import orchestrator  # noqa: E402
from bot.engine import owner_marks, peer_questions, snooze, waiting  # noqa: E402
from bot.store.records import DeployState  # noqa: E402

NOW = 1_800_000_000.0
FAILS: list[str] = []


def check(cond: object, label: str, detail: object = "") -> None:
    print(f"  {'PASS' if cond else 'FAIL'}  {label}")
    if not cond:
        if detail != "":
            print(f"        {detail!r}"[:1500])
        FAILS.append(label)


@contextlib.contextmanager
def stage():
    s = Stage(Path(tempfile.mkdtemp(dir=TMP)), NOW)
    s.sources = []
    s.project("harbor", "Berth planning for a small harbor.")
    s.git("harbor", "init", "-q", "-b", "master")
    s.git("harbor", "commit", "-q", "--allow-empty", "-m", "Start", ago=60 * DAY)
    try:
        yield s
    finally:
        for source in s.sources:
            source.stop()
        s.close()


async def world(s: Stage) -> World:
    s.sources.append(s.source())
    return await s.sources[-1].ask(lambda w: w)


async def places(s: Stage) -> dict:
    return {place.id: place for place in (await world(s)).places()}


def session(s: Stage, topic: str = "Which harbors come first", ago: float = 5 * DAY, **fields: object) -> str:
    return s.thread("harbor", topic, ago, **fields)


def answer(s: Stage, tid: str, said: str = "Start with the three nearest.", **fields: object):  # noqa: ANN201
    """A turn that ends now."""
    s.info(tid)[1].last_turn_at = s.now
    return s.run(tid, ago=0, summary=said, **fields)


# --- What is new, kind by kind ------------------------------------------------

BUILDS = 0


def _built(s: Stage, tid: str):  # noqa: ANN202
    global BUILDS
    BUILDS += 1
    name = f"t-{BUILDS}"
    return s.run(tid, ago=0, id=name, origin=InstanceOrigin.BUILD, **s.branch("harbor", name, 0))


def merge_failed(s: Stage, tid: str) -> None:
    inst = _built(s, tid)
    s.store.set_pending_merge(inst.id, session_id=inst.session_id, channel_id=tid, repo_name="harbor", message="",
                              branch=inst.branch, target="master")
    s.store._pending_merges[inst.id]["created_at"] = iso(s.now)   # the store has the real clock


def merge_held(s: Stage, tid: str) -> None:
    inst = _built(s, tid)
    s.store.set_scheduled_merge(inst.id, session_id=inst.session_id, channel_id=tid, repo_name="harbor",
                                branch=inst.branch, merge_at=iso(s.now + HOUR))
    s.store.hold_scheduled_merge(inst.id)
    s.store._scheduled_merges[inst.id]["created_at"] = iso(s.now)


def chain_paused(s: Stage, tid: str) -> None:
    inst = s.run(tid, ago=0, origin=InstanceOrigin.BUILD)
    s.store.set_autopilot_chain(inst.session_id, ["verify", "merge"])
    s.store.set_autopilot_chain_status(inst.session_id, "paused", reason="failed")
    s.store._autopilot_chain_meta[inst.session_id]["updated_at"] = iso(s.now)


def secret_request(s: Stage, tid: str) -> None:
    token = vault.add_request(f"SHOP_TOKEN_{int(s.now)}", "harbor", tid, s.info(tid)[1].session_id, reason="to read the prices")
    with vault._lock:
        kept = vault._read_unlocked()
        kept["requests"][token] |= {"msg_id": "90", "created_at": s.now}
        vault._write_unlocked(kept)


def update_ready(s: Stage, _tid: str) -> None:
    own = s.folder / "own"
    if not own.exists():
        own.mkdir()
        s.git("own", "init", "-q", "-b", "master")
        s.git("own", "commit", "-q", "--allow-empty", "-m", "Start")
        config.CHECKOUT_ROOT = own
    newer = s.git("own", "commit-tree", "-p", "HEAD", "-m", f"A louder bell {s.now}", "HEAD^{tree}").strip()
    auto_update._record_carded(s.store, newer, ["c1a2b3c A louder bell"])
    s.store.set_platform_state(auto_update._STATE_KEY, s.store.get_platform_state(auto_update._STATE_KEY) | {"carded_at": s.now})


def peer_run_once(s: Stage, _tid: str) -> None:
    s.store.peer_put_received({"id": f"pq{int(s.now)}", "status": peer_questions.CARDED, "created_at": s.now, "repo": "harbor",
                               "text": "How long is the quay?", "card_message_id": "91"})


def deploy(s: Stage, _tid: str = "", ref: str = "") -> None:
    s.store.set_deploy_config("harbor", {"command": "make install", "approved": True})
    s.store.set_deploy_state("harbor", DeployState(
        boot_ref="a1", current_ref=ref or f"b{int(s.now)}", pending_sessions=["s1"], pending_changes=["Less noise"]))


def account(s: Stage, _tid: str) -> None:
    s.store._account_alerts["/somewhere/main"] = {"reason": "signed_out", "since": iso(s.now)}


def login_ends(s: Stage, _tid: str) -> None:
    s.store._login_expiry_warnings["/somewhere/main"] = iso(s.now + 3 * DAY)


def resume_parent(s: Stage, tid: str) -> None:
    s.store.set_platform_state("discord", {orchestrator._PAYLOAD_KEY: {
        f"r{int(s.now)}": {"thread_id": tid, "prompt": "Both are done.", "at": iso(s.now), "msg_id": "92"}}})


def choice_pick(s: Stage, tid: str) -> None:
    s.store.put_choice_offer(tid, {"instance_id": "q-1", "msg_id": "41", "labels": ["Red", "White"], "repo": "harbor",
                                   "offered_at": s.now})


def open_items(s: Stage, tid: str) -> None:
    s.store.put_recap(tid, {"repo": "harbor", "headline": "It is live", "open_items": ["Add the weights"], "posted_at": s.now})


def start_pick(s: Stage, tid: str) -> None:
    config.USAGE_QUEUE_FILE.unlink(missing_ok=True)
    s.held(tid, f"p{int(s.now)}", 0, "Yes, all of it", until=30 * DAY, status="awaiting_choice")


def _wake_anew(s: Stage, tid: str, until: float, **fields: object) -> None:
    for watch in s.store.list_watches():
        if watch.channel_id == tid:
            s.store.delete_watch(watch.id)
    s.wake(tid, until, "Your login at the glass shop", **fields)


KINDS: dict[str, Callable[[Stage, str], object]] = {
    "secret_request": secret_request, "update_ready": update_ready, "peer_run_once": peer_run_once, "deploy": deploy,
    "account": account, "choice_pick": choice_pick, "question": lambda s, tid: answer(s, tid, needs_input=True),
    "chain_paused": chain_paused, "resume_parent": resume_parent, "merge_failed": merge_failed, "merge_held": merge_held,
    "failed_run": lambda s, tid: s.run(tid, "failed", ago=0, error="The folder is empty."),
    "manual_recovery": lambda s, tid: s.run(tid, "failed", ago=0, manual_recovery_needed=True, manual_recovery_reason="Look first"),
    "ready_to_merge": _built, "open_items": open_items,
    "decided_away": lambda s, tid: answer(s, tid, decided_away=True), "your_turn": answer,
    "start_pick": start_pick,
    # Late from a quarter of an hour on, and new by the time it had to go.
    "late_wait": lambda s, tid: _wake_anew(s, tid, -20 * MIN),
    "owner_wait": lambda s, tid: (answer(s, tid), _wake_anew(s, tid, 60 * DAY, asks_owner=True)),
}
LATER = (10.0, HOUR, 20 * HOUR)   # after the first look


async def test_kinds() -> None:
    print("\nEvery kind: the same while nothing happens, new when something does")
    known = {kind.name for kind in waiting.KINDS} | {"start_pick", "late_wait", "owner_wait"}
    check(set(KINDS) == known, "every kind there is, is here", set(KINDS) ^ known)
    for kind, make in (*KINDS.items(), ("account", login_ends)):
        label = "account, its login ends" if make is login_ends else kind
        with stage() as s:
            tid = session(s)
            make(s, tid)
            first = await places(s)
            check(len(first) == 1, f"{label}: it stands there", first)
            if len(first) != 1:
                continue
            (id_, place), = first.items()
            check(place.newest.item.kind == kind and place.id == (id_ if kind in NOTICES else tid)
                  and (place.thread_id is None) == (kind in NOTICES), "  as what it is", place)
            check((place.asks is not None) == (place.group != "your_turn"), "  and whether it asks", place)
            if kind != "deploy":
                check(place.newest.at is not None and (place.newest.at <= NOW or make is login_ends), "  since when", place.newest.at)
            same = []
            for secs in LATER:
                s.now = NOW + secs
                same.append((await places(s)).get(id_))
            check([p and (p.newest.at, p.asks and p.asks.at) for p in same] == [(place.newest.at, place.asks and place.asks.at)] * 3,
                  "  it stays the same one", same)
            make(s, tid)
            after = await places(s)
            # A notice of another version, question or date is a place of its own. A deploy stays the one its project has.
            fresh = [p for p in after.values() if p.id != id_ or (p.newest.at or 0) > (place.newest.at or 0)]
            check(not fresh if kind == "deploy" else len(fresh) == 1, "  and the next one is new" if kind != "deploy" else "  a newer version is the same one", after)

    with stage() as s:
        tid = session(s)
        s.info(tid)[1].last_turn_at = None
        _wake_anew(s, tid, 60 * DAY, asks_owner=True)
        seen = [(await places(s))[tid].newest.at]
        s.now += HOUR
        check([(await places(s))[tid].newest.at] == seen, "a wait for the owner without any time is not new at every look", seen)


async def test_places() -> None:
    print("\nWhat hides behind something more urgent")
    with stage() as s:
        tid = session(s)
        merge_held(s, tid)
        s.now += HOUR
        before = (await places(s))[tid]
        answer(s, tid, "The other one is done as well.")
        s.now += MIN
        w = await world(s)
        place, = w.places()
        check(w.home()["waiting"][0]["kind"] == "merge_held" and place.newest.at == NOW + HOUR > before.newest.at,
              "a new answer behind an older merge is news", place)
        check(place.newest.item.kind == "your_turn" and place.asks.item.kind == "merge_held" and place.asks.at == NOW, "and what asks is still the merge")
        check(w.told(place.newest) == ("harbor \u00b7 Which harbors come first", "The other one is done as well."), "what it says is the answer", w.told(place.newest))
        s.store._scheduled_merges.clear()
        # Its branch is not merged, so it asks to be.
        s.git("harbor", "merge", "-q", "claude-bot/t-" + str(BUILDS))
        after = (await places(s))[tid]
        check(after.newest.at == place.newest.at and after.asks is None and after.group == "your_turn", "an old one that surfaces is not", after)

    print("\nBack from Later")
    with stage() as s:
        own, tapped, short, news = (session(s, f"Quay {n}", (9 - n) * DAY) for n in range(4))
        for tid in (own, tapped, short, news):
            answer(s, tid)
        s.now += MIN
        for tid in (own, tapped, short, news):
            snooze.put_off(s.store, tid, NOW + HOUR, now=s.now)
        check(await places(s) == {}, "what is put off does not stand there")
        s.now = NOW + 10 * MIN
        snooze.take_back(s.store, tapped, now=s.now)
        snooze.come_back(s.store, short, now=s.now)
        answer(s, news)
        found = await places(s)
        check(set(found) == {tapped, short, news}, "back by a tap, by the short list and by an answer", found)
        check(all(found[t].dealt_until == s.now and found[t].newest.at == NOW for t in (tapped, short)), "the first two are no news", found)
        check(found[news].dealt_until is None and found[news].newest.at == s.now, "the third is", found[news])
        s.now += MIN
        answer(s, tapped)
        found = await places(s)
        check(found[tapped].newest.at == s.now > NOW + 10 * MIN, "and so is a new answer in one that came back", found[tapped])
        s.now = NOW + HOUR + MIN
        found = await places(s)
        check(found[own].newest.at == NOW + HOUR and found[own].dealt_until is None, "back on its own time is news, from then on", found[own])
        s.now += 3 * HOUR
        check((await places(s))[own] == found[own], "and the same one hours later")
    with stage() as s:
        tid = session(s)
        answer(s, tid)
        s.now += MIN
        snooze.put_off(s.store, tid, NOW + HOUR, now=s.now)
        s.now += 10.0
        snooze.take_back(s.store, tid, now=s.now)
        place = (await places(s))[tid]
        check(place.newest.at == NOW, "an Undo within the minute leaves nothing behind", place)

    print("\nWho stands there")
    with stage() as s:
        head = session(s, "A calendar for a phone")
        one, two = (session(s, name, 4 * DAY, branched_from=head) for name in ("Weeks", "Months"))
        for tid in (one, two):
            answer(s, tid)
        w = await world(s)
        check({p.id for p in w.places()} == {one, two} and {p.root for p in w.places()} == {head} and w.home()["inbox"] == 1,
              "two of one family are two places, and one in the count", w.places())
        deploy(s)
        account(s, "")
        w = await world(s)
        check(w.home()["inbox"] == 1 and set(w.home()["inbox_places"]) == {one, two, "deploy:harbor", "account:/somewhere/main"},
              "notices stand there and do not count", w.home()["inbox_places"])
    with stage() as s:
        tid = session(s)
        answer(s, tid)
        before = await places(s)
        s.check(tid, "q-900", 0, "Still nothing.")
        check(await places(s) == before, "a check that found nothing new changes nothing", before)
        s.live(s.run(tid, "running", ago=1, id="q-901"), tid, 1)
        check(await places(s) == {}, "one that works does not stand there")
    with stage() as s:
        for tid in (wake := session(s, "Paint the door"), parent := session(s, "A new roof"), closed := session(s, "Names on the map"),
                    chain := session(s, "Tides"), old := session(s, "The tide table")):
            answer(s, tid, **({"id": "t-900", "origin": InstanceOrigin.BUILD} if tid == chain else {}))
        s.now += MIN
        s.wake(wake, HOUR, "The paint has to dry")
        child = session(s, "Which slates", 0, parent_thread_id=parent)
        s.live(s.run(child, "running", ago=0), child, 0)
        owner_marks.put(s.store, closed, closed_at=s.now)
        s.track("chain:t-900")
        check(set(await places(s)) == {old}, "nor does one that goes on by itself, that waits for others, that is closed or between two steps of a chain", await places(s))
        s.now += 3 * DAY
        check(old not in await places(s), "or that answered more than two days ago")
    with stage() as s:
        account(s, "")
        update_ready(s, "")
        open_items(s, "90000000000000001")
        first = await places(s)
        check(len(first) == 3 and all(p.group == "notice" and p.newest == p.asks for p in first.values()), "one whose thread is gone is a notice", first)
        s.now += 5 * DAY
        later = await places(s)
        check({k: v.newest.at for k, v in later.items() if k in first} == {k: v.newest.at for k, v in first.items() if k in later} and "account:/somewhere/main" in later,
              "a notice stays for as long as it lasts, with the same time", later)


# --- Every test ---------------------------------------------------------------

TESTS = [test_kinds, test_places]


def main() -> int:
    for test in TESTS:
        try:
            asyncio.run(test())
        except Exception:
            traceback.print_exc()
            FAILS.append(f"{test.__name__} raised")
    shutil.rmtree(TMP, ignore_errors=True)
    print(f"\nFAIL: {len(FAILS)} failure(s)" if FAILS else "\nAll checks passed.")
    for label in FAILS:
        print(f"  - {label}")
    return 1 if FAILS else 0


if __name__ == "__main__":
    raise SystemExit(main())
