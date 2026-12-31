"""Regression test for the pings of the own app (docs/design/app-server.md).

Pinned here: what is new in the inbox, kind by kind, and what is not; what each
device is told of it, once, and when; what a refusal, a restart, quiet hours and a
device that has the session open change about that.

The bot in it is invented (``_app_world.py``), on a clock that only moves when a
test moves it, and so is the push service (``_push_service.py``). Nothing leaves
this machine.

Run:  python scripts/test_app_pings.py             exit 0 = all pass
"""

from __future__ import annotations

import _bootstrap  # noqa: F401

import asyncio
import contextlib
import json
import shutil
import stat
import sys
import tempfile
import time
import traceback
from collections.abc import Callable
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from bot import config  # noqa: E402

TMP = Path(tempfile.mkdtemp(prefix="app_pings_"))
config.VAULT_DIR = TMP / "vault"
config.CLAUDE_ACCOUNTS = []

from _app_world import DAY, HOUR, MIN, Stage, iso  # noqa: E402
from _push_service import Browser, PushService  # noqa: E402

from bot import auto_update, vault  # noqa: E402
from bot.app_server import pings as pings_mod, push as push_mod  # noqa: E402
from bot.app_server.access import NEW_SECS, Access, Push  # noqa: E402
from bot.app_server.model import INBOX_FOR, NOTICES, World  # noqa: E402
from bot.app_server.pings import Pings  # noqa: E402
from bot.app_server.push import TEXT_BYTES, Pusher, Sent  # noqa: E402
from bot.claude.types import InstanceOrigin  # noqa: E402
from bot.discord import orchestrator  # noqa: E402
from bot.engine import notices, owner_marks, peer_questions, snooze, waiting  # noqa: E402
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


def notice(kind: str) -> Callable[[Stage, str], object]:
    """One more of these, about something else each time."""
    return lambda s, tid: s.notice(kind, f"n{s.now}", "It says <b>PRIVATE WORDS</b>.", name="Tides")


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
    "start_pick": start_pick, "notice_ask": notice("guest"), "notice_wrong": notice("schedule_failed"), "notice_news": notice("schedule_news"),
    # Late from a quarter of an hour on, and new by the time it had to go.
    "late_wait": lambda s, tid: _wake_anew(s, tid, -20 * MIN),
    "owner_wait": lambda s, tid: (answer(s, tid), _wake_anew(s, tid, 60 * DAY, asks_owner=True)),
}
LATER = (10.0, HOUR, 20 * HOUR)   # after the first look


async def test_kinds() -> None:
    print("\nEvery kind: the same while nothing happens, new when something does")
    known = {kind.name for kind in waiting.KINDS} | {"start_pick", "late_wait", "owner_wait", *waiting.NOTICE_OF.values()}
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
            check((place.asks is not None) == (place.group != "your_turn" and kind != "notice_news"), "  and whether it asks", place)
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


# --- What a device is told ----------------------------------------------------


class Phone:
    """A device that is paired, and the browser it has its pings in."""

    def __init__(self, bot: Bot, name: str) -> None:
        self.bot, self.name = bot, name
        self.browser: Browser | None = None

    @property
    def device(self):  # noqa: ANN201
        return next(d for d in self.bot.access.devices() if d.name == self.name)

    def on(self, says: str = "201", pings: str | None = None) -> None:
        self.browser = self.bot.service.browser(says)
        self.set(pings)

    def set(self, pings: str | None) -> None:
        self.bot.access.set_push(self.device.hash, Push(**self.browser.told()), pings)

    async def off(self) -> None:
        self.bot.access.turn_off(self.device.hash)
        await self.bot.pings.off(self.device.id)

    def sees(self, tid: str) -> None:
        """Its page got the session as it is now."""
        self.bot.pings.seen(self.device.hash, tid, self.bot.s.now)


class Bot:
    """The part of the bot that sends pings. ``go`` lets the time pass."""

    def __init__(self, s: Stage, service: PushService) -> None:
        self.s, self.service = s, service
        self.folder = Path(tempfile.mkdtemp(dir=TMP))
        self.file = self.folder / "pings.json"
        self.access = Access(self.folder / "devices.json", clock=lambda: s.now)
        self.pusher = Pusher(self.folder / "key.json", hosts=(service.host,), tls=service.trusts)
        self.ready, self.quiet = True, False
        self.away: set[str] = set()     # hashes of devices that are off the tailnet
        self.start()

    def start(self) -> None:
        """Also a restart: only the files are left."""
        self.s.sources.append(self.s.source())
        self.pings = Pings(self.access, self.s.sources[-1], self.pusher, self.file,
                           ready=lambda: self.ready, quiet=lambda: self.quiet, away=lambda device: device in self.away,
                           clock=lambda: self.s.now)

    def phone(self, name: str = "Phone", says: str = "201", pings: str | None = None) -> Phone:
        self.access._tries.clear()
        self.access.redeem(self.access.new_code(""), name, name)
        phone = Phone(self, name)
        phone.on(says, pings)
        return phone

    async def go(self, secs: float = 30, step: float = 10, each: Callable[[], object] = lambda: None) -> list[dict]:
        """Every ping that went out meanwhile, as the phone reads it."""
        before = len(self.service.pings)
        end = self.s.now + secs
        while self.s.now < end:
            self.s.now += step
            each()
            await self.pings.look()
        return self.read(before)

    def read(self, before: int) -> list[dict]:
        found = []
        for ping in self.service.pings[before:]:
            for phone in PHONES:
                if phone.browser and phone.browser.endpoint.endswith(ping.path):
                    found.append(json.loads(phone.browser.open(ping.body)) | {"for": phone.name})
        return found

    def kept(self) -> dict:
        return json.loads(self.file.read_text(encoding="utf-8"))["devices"]


PHONES: list[Phone] = []


def works(s: Stage, tid: str) -> None:
    s.live(s.run(tid, "running", ago=0, id="q-910"), tid, 0)


def rests(s: Stage) -> None:
    """That run never was."""
    s.runner.tracked_ids = frozenset()
    s.store._instances.pop("q-910")


@contextlib.asynccontextmanager
async def pinging(says: str = "201", pings: str | None = None):  # noqa: ANN201
    """A bot, a phone that turned pings on a while ago, and what stands there is dealt with."""
    PHONES.clear()
    service = PushService(Path(tempfile.mkdtemp(dir=TMP)))
    async with service.running():
        with stage() as s:
            bot = Bot(s, service)
            PHONES.append(bot.phone(says=says, pings=pings))
            yield s, bot, PHONES[0]


async def settled(bot: Bot) -> None:
    """Long enough after the start for a new answer to be told soon."""
    await bot.go(70)


def tags(sent: list[dict]) -> list[str]:
    return [ping["tag"] for ping in sent]


async def test_each_kind_is_told() -> None:
    print("\nA ping for every kind")
    # What a kind makes can hang together with what was made before, so each has a bot of its own.
    for kind, make in (*KINDS.items(), ("account", login_ends)):
        async with pinging() as (s, bot, _phone):
            tid = session(s)
            await settled(bot)
            make(s, tid)
            standing = (await world(s)).home()["inbox_places"]
            sent = await bot.go(90)
            check(len(sent) == 1 and tags(sent) == standing, f"{kind}: one", sent)
            if len(sent) == 1:
                ping = sent[0]
                check(ping["to"] == ("#/" if kind in NOTICES else f"#/thread/{tid}") and ping["title"] and ping["sound"] is True
                      and ping["open"] == standing and ping["v"] == 1 and ping["at"] <= s.now, "  it says where, and what stands there", ping)
            check(await bot.go(5 * MIN, 50) == [], "  and no second one")
            if kind.startswith("notice_"):
                check("PRIVATE" not in str(sent) and "Tides" in sent[0]["title"], "  whose it is, and never what somebody wrote", sent)
            if kind == "secret_request":
                check("SHOP_TOKEN" in str(sent), "  with the name of the key", sent)


async def test_what_is_new() -> None:
    print("\nOnce, and again when there is something new")
    async with pinging() as (s, bot, phone):
        tid, old = session(s, "Quay 1"), session(s, "Quay 2")
        answer(s, old)
        s.now += MIN
        check(await bot.go(3 * MIN) == [], "what stood there when it was turned on is not told")
        answer(s, tid, "Start with the three nearest.\nThen the rest.")
        check(await bot.go(10) == [], "an answer is not told the moment it is there")
        sent = await bot.go(10)
        check(tags(sent) == [tid] and sent[0]["title"] == "harbor \u00b7 Quay 1" and sent[0]["body"].startswith("Start with the three nearest."), "but ten seconds later", sent)
        check(set(sent[0]["open"]) == {tid, old} and sent[0]["at"] == s.now, "with everything that stands there", sent)
        check(await bot.go(20 * MIN, 50) == [], "and never again")
        answer(s, tid, "And the fourth.")
        sent = await bot.go()
        check(tags(sent) == [tid] and sent[0]["body"] == "And the fourth.", "the next answer in the same session is told as well", sent)
        works(s, tid)
        check(tid not in await places(s) and await bot.go(2 * MIN) == [], "not while it works")
        rests(s)
        check(tid in await places(s) and await bot.go(3 * MIN) == [], "one that comes back with what it had is not new")

    async with pinging() as (s, bot, _phone):
        tid = session(s)
        merge_held(s, tid)
        check(len(await bot.go(90)) == 0, "a merge that waits was there first")
        answer(s, tid, "The other one is done as well.")
        sent = await bot.go()
        check(tags(sent) == [tid] and sent[0]["body"] == "The other one is done as well.", "a new answer behind an older merge is told", sent)
        s.store._scheduled_merges.clear()
        s.git("harbor", "merge", "-q", f"claude-bot/t-{BUILDS}")
        check(await bot.go(3 * MIN) == [], "an older one that surfaces is not")

    async with pinging() as (s, bot, _phone):
        tid = session(s)
        await settled(bot)
        answer(s, tid)
        check(len(await bot.go()) == 1, "an answer")
        # It started to wait for the owner's yes with the time of its build, long ago.
        inst = s.run(tid, ago=HOUR, id="t-911", origin=InstanceOrigin.BUILD, **s.branch("harbor", "t-911", 0))
        s.store.set_pending_merge("t-911", session_id=inst.session_id, channel_id=tid, repo_name="harbor", message="", branch=inst.branch, target="master")
        s.store._pending_merges["t-911"]["created_at"] = iso(s.now - HOUR)
        sent = await bot.go()
        check(tags(sent) == [tid] and await bot.go(5 * MIN, 50) == [], "one that asks something now and did not is told, once, however old that is", sent)

    async with pinging() as (s, bot, _phone):
        head = session(s, "A calendar for a phone")
        one, two = (session(s, name, 4 * DAY, branched_from=head) for name in ("Weeks", "Months"))
        await settled(bot)
        answer(s, one)
        s.now += 1
        answer(s, two)
        check(tags(await bot.go()) == [one, two], "two of one family are told one by one")
        deploy(s)
        check(tags(await bot.go(90)) == ["deploy:harbor"], "a project that can be deployed")
        deploy(s, ref="c3")
        check(await bot.go(2 * MIN) == [], "a newer version of it is the same news")
        s.store.set_deploy_state("harbor", DeployState())
        check(await bot.go(30 * MIN, 50) == [], "gone")
        await bot.go(45 * MIN, 50)
        deploy(s, ref="d4")
        check(tags(await bot.go(90)) == ["deploy:harbor"], "and an hour later it is new")


async def test_no_ping() -> None:
    print("\nWhat is not told")
    async with pinging() as (s, bot, phone):
        checks, wake, parent, closed, chain, later = (session(s, f"Quay {n}") for n in range(6))
        await settled(bot)
        s.check(checks, "q-920", 0, "Still nothing.")
        for tid in (wake, parent, closed, chain, later):
            answer(s, tid, **({"id": "t-920", "origin": InstanceOrigin.BUILD} if tid == chain else {}))
        s.wake(wake, HOUR, "The paint has to dry")
        child = session(s, "Which slates", 0, parent_thread_id=parent)
        s.live(s.run(child, "running", ago=0), child, 0)
        s.track("chain:t-920")
        await bot.pings.look()
        owner_marks.put(s.store, closed, closed_at=s.now + 1)
        snooze.put_off(s.store, later, s.now + HOUR, now=s.now + 1)
        check(await bot.go(5 * MIN) == [], "a check with nothing new, one that waits, works or is between two steps, one that is closed or put off")

    async with pinging() as (s, bot, phone):
        tids = own, tapped, short = tuple(session(s, f"Quay {n}") for n in range(3))
        for tid in tids:
            answer(s, tid)
        for tid in tids:
            snooze.put_off(s.store, tid, s.now + 30 * MIN, now=s.now + 1)
        await settled(bot)
        snooze.take_back(s.store, tapped, now=s.now)
        snooze.come_back(s.store, short, now=s.now)
        check(await bot.go(5 * MIN) == [], "back from Later by a tap, or because the list was short")
        answer(s, tapped)
        check(tags(await bot.go()) == [tapped], "a new answer in one of those is")
        sent = await bot.go(26 * MIN)
        check(tags(sent) == [own], "and so is one that came back on its own time", sent)

    print("\nWhat it has on its screen")
    async with pinging() as (s, bot, phone):
        other = bot.phone("Other")
        PHONES.append(other)
        tid = session(s)
        await settled(bot)
        answer(s, tid)
        sent = await bot.go(each=lambda: phone.sees(tid))
        check([p["for"] for p in sent] == ["Other"], "the device that has the session open needs no ping, another one does", sent)
        check(await bot.go(2 * MIN) == [], "also not once it is closed")
        phone.sees(tid)
        answer(s, tid, "And the fourth.")
        check(len(await bot.go()) == 2, "one that was open before the answer came is told")
        s.now += 1
        answer(s, tid, "And the fifth.")
        sent = await bot.go(each=lambda: phone.sees(other.name))
        check(len(sent) == 2, "and so is one that has another session open")


async def test_setting() -> None:
    print("\nOnly what asks something")
    async with pinging(pings="asks") as (s, bot, phone):
        other = bot.phone("Other")
        PHONES.append(other)
        done, asks = session(s, "Quay 1"), session(s, "Quay 2")
        await settled(bot)
        answer(s, done)
        check([p["for"] for p in await bot.go()] == ["Other"], "a finished turn is for the one that wants everything")
        answer(s, asks, needs_input=True)
        check(sorted(p["for"] for p in await bot.go()) == ["Other", "Phone"], "a question is for both")
        account(s, "")
        check(sorted(p["for"] for p in await bot.go(90)) == ["Other", "Phone"], "and so is a notice")
        phone.set("all")
        check(await bot.go(3 * MIN) == [], "wanting everything from now on does not bring what was before that")
        answer(s, done)
        check(len(await bot.go()) == 2, "but what comes after it")
        phone.set(None)
        check(phone.device.pings == "all", "and a page that does not say leaves it as it is")

        print("\nOff")
        await phone.off()
        answer(s, done)
        check([p["for"] for p in await bot.go()] == ["Other"] and set(bot.kept()) == {other.device.id}, "off is off, and nothing of it is kept", bot.kept().keys())
        phone.on()
        check(await bot.go(3 * MIN) == [], "on again: nothing of what came meanwhile")
        answer(s, asks)
        check(len(await bot.go()) == 2, "and then as before")
        bot.access.forget("Other")
        await bot.go(10)
        check(set(bot.kept()) == {phone.device.id}, "one that was forgotten leaves nothing behind")


async def test_many() -> None:
    print("\nMany at once")
    async with pinging() as (s, bot, _phone):
        tids = [session(s, f"Quay {n}") for n in range(5)]
        await settled(bot)
        for tid in tids[:3]:
            answer(s, tid)
        check(sorted(tags(await bot.go())) == sorted(tids[:3]), "three are three")
        tids = [session(s, f"Quay {n}") for n in range(5)]
        for n, tid in enumerate(tids):
            s.now += 0.1
            answer(s, tid, f"Answer {n}")
        sent = await bot.go()
        check(tags(sent) == ["inbox"] and sent[0]["title"] == "5 new in the Inbox" and sent[0]["to"] == "#/" and sorted(sent[0]["places"]) == sorted(tids), "five are one that says how many", sent)
        check(sent[0]["body"].splitlines() == ["harbor \u00b7 Quay 4", "harbor \u00b7 Quay 3", "harbor \u00b7 Quay 2", "and 2 more"], "and which came last", sent[0]["body"])
        check(await bot.go(3 * MIN) == [], "and each of them is told by that")
        head = session(s, "A calendar for a phone")
        family = [session(s, f"Weeks {n}", 4 * DAY, branched_from=head) for n in range(4)]
        for tid in family:
            answer(s, tid)
        check(sorted(tags(await bot.go())) == sorted(family), "a family counts as one")

    print("\nWhat fits")
    small = {"v": 1, "title": "A", "body": "B", "open": ["9" * 20] * 20, "places": ["9" * 20] * 4}
    check(pings_mod._fitting(small) == small, "what fits stays whole")
    big = pings_mod._fitting(small | {"open": ["9" * 20] * 200})
    check("open" not in big and big["places"] == small["places"], "a long list is left out and never cut", big)
    long = pings_mod._fitting(small | {"body": "\U0001f600" * 900})
    check(len(json.dumps(long, ensure_ascii=False, separators=(",", ":")).encode()) <= TEXT_BYTES and long["body"], "and then the text gets shorter")
    cut = pings_mod._fitting(small | {"body": "\U0001f600" * 900}, pings_mod.TURN_ON)
    check(push_mod.fits(cut) and cut["body"].endswith("\U0001f600\n" + pings_mod.TURN_ON), "and what the last line says stays", cut["body"][-60:])


async def test_sound() -> None:
    print("\nSound")
    async with pinging() as (s, bot, _phone):
        tid = session(s)
        await settled(bot)
        run = answer(s, tid)
        check([p["sound"] for p in await bot.go()] == [True], "an answer sounds")
        s.store.put_choice_offer(tid, {"instance_id": run.id, "msg_id": "41", "labels": ["Red", "White"], "repo": "harbor", "offered_at": s.now})
        sent = await bot.go()
        check([p["sound"] for p in sent] == [False], "the buttons under it a moment later do not", sent)
        answer(s, tid)
        check([p["sound"] for p in await bot.go()] == [True], "the next turn does")


async def test_settling() -> None:
    print("\nHow long it has to stand there")
    async with pinging() as (s, bot, _phone):
        parent = session(s)
        await settled(bot)
        answer(s, parent)
        child = session(s, "Which slates", 0, parent_thread_id=parent)
        works(s, child)
        check(await bot.go(5 * MIN) == [], "a parent that waits for a child")
        rests(s)
        check(await bot.go(50) == [], "nothing in the gap between the child's end and its own next turn")
        check(tags(await bot.go(30)) == [parent], "without a next turn its old answer is told after a minute")

    async with pinging() as (s, bot, _phone):
        tid = session(s)
        await settled(bot)
        sent = []
        for n in range(6):
            answer(s, tid, f"Step {n}")
            sent += await bot.go(10)
            works(s, tid)
            sent += await bot.go(10)
            rests(s)
        check(sent == [], "nothing between the steps of something that goes on", sent)


async def test_restarts() -> None:
    print("\nA restart")
    async with pinging() as (s, bot, phone):
        tid, late, down = (session(s, f"Quay {n}") for n in range(3))
        account(s, "")
        await settled(bot)
        answer(s, tid)
        check(len(await bot.go()) == 1, "told")
        answer(s, late)
        await bot.pings.look()
        s.now += 5 * MIN
        answer(s, down)
        s.now += 5 * MIN
        bot.start()
        bot.ready = False
        check(await bot.go(3 * MIN) == [], "nothing before the bot knows its sessions")
        bot.ready = True
        check(await bot.go(50) == [], "nor in the first minute after that")
        sent = await bot.go(30)
        check(sorted(tags(sent)) == sorted([late, down]), "then what came shortly before it and during it, and nothing twice", sent)
        bot.start()
        check(await bot.go(3 * MIN) == [], "after another one nothing")
        kept = bot.file.read_bytes()
        if sys.platform != "win32":
            check(stat.S_IMODE(bot.file.stat().st_mode) == 0o600, "the file is for this user only")
        check(b"Quay" not in kept and b"nearest" not in kept and phone.browser.endpoint.encode() not in kept and phone.device.hash.encode() not in kept, "and holds ids and times only")
        at = bot.file.stat().st_mtime_ns
        await bot.go(5 * MIN)
        check(bot.file.stat().st_mtime_ns == at, "it is written when something changed, and not at every look")

        print("\nA version back and forward")
        # The old one leaves the file alone, and knows nothing of the setting.
        answer(s, tid)
        s.now += HOUR
        bot.start()
        sent = await bot.go(90)
        check(tags(sent) == [tid], "what came meanwhile once, and nothing twice", sent)

        print("\nA file that is gone or damaged")
        for broken in (None, "{", "[]", '{"version":1,"devices":{"x":5}}', '{"version":1,"devices":{"x":{"held":false,"marks":{"y":[1]}}}}'):
            if broken is None:
                bot.file.unlink()
            else:
                bot.file.write_text(broken, encoding="utf-8")
            answer(s, tid)
            bot.start()
            check(await bot.go(90) == [], f"what stands there counts as told ({str(broken)[:20]})")
            answer(s, tid)
            check(tags(await bot.go()) == [tid], "  and what comes next is told")

        print("\nA disk that refuses")
        real = pings_mod.atomic_write_json

        def full(*_args: object, **_more: object) -> None:
            raise OSError(28, "No space left on device")

        async def go_on(secs: float) -> list[dict]:
            """Like the loop, which goes on after a look that failed."""
            before = len(bot.service.pings)
            for _ in range(int(secs / 10)):
                with contextlib.suppress(OSError):
                    await bot.go(10)
            return bot.read(before)

        pings_mod.atomic_write_json = full
        try:
            sent = []
            for tid_ in (tid, late):
                answer(s, tid_)
                sent += await go_on(3 * MIN)
            check(tags(sent) == [tid, late], "each is told, and once", sent)
        finally:
            pings_mod.atomic_write_json = real
        await bot.go(10)
        bot.start()
        check(await bot.go(3 * MIN) == [], "and written down once the disk takes it again")

        print("\nA stop in the middle")
        phone.on("slow")
        await bot.go(10)
        answer(s, tid)
        before = len(bot.service.pings)
        bot.pings.start()
        for _ in range(500):
            if len(bot.service.pings) > before:
                break
            await asyncio.sleep(0.01)
        check(len(bot.service.pings) == before + 1, "the push service has it and says nothing")
        began = time.monotonic()
        await bot.pings.stop()
        check(time.monotonic() - began < pings_mod.STOP_SECS + 0.5, "the stop does not wait for it")
        phone.browser.endpoint = phone.browser.endpoint.replace("/slow/", "/201/")
        phone.set(None)
        bot.start()
        check(tags(await bot.go(90)) == [tid], "and it is still due")


async def test_long_standing() -> None:
    print("\nWhat stands there for days")
    async with pinging() as (s, bot, _phone):
        lost = "90000000000000001"
        await settled(bot)
        account(s, "")
        update_ready(s, "")
        open_items(s, lost)
        check(len(await bot.go(90)) == 3, "an account, an update and one whose thread is gone: one each")
        again = []
        for _ in range(int(6 * DAY / (6 * HOUR))):
            s.now += 6 * HOUR       # the PC slept
            again += await bot.go(2 * MIN, 50)
        check("account:/somewhere/main" in (await places(s)) and again == [], "for six days no second one", again)
        bot.start()
        check(await bot.go(3 * HOUR, 50) == [], "nor after a restart, once pruning is on again")
        check("account:/somewhere/main" in next(iter(bot.kept().values()))["marks"], "its mark is still there")

    print("\nWhat is gone for a while")
    async with pinging() as (s, bot, phone):
        tid = session(s)
        await settled(bot)
        account(s, "")
        await bot.go(90)
        alert = s.store._account_alerts.pop("/somewhere/main")

        def marks() -> dict:
            return bot.kept()[phone.device.id]["marks"]

        await bot.go(2 * HOUR, 50)
        check("account:/somewhere/main" in marks(), "its mark stays")
        s.store._account_alerts["/somewhere/main"] = alert
        check(await bot.go(3 * MIN) == [] and marks()["account:/somewhere/main"][2] is None, "back with the same moment it is not new")
        s.store._account_alerts.clear()
        await bot.go(20)
        s.now += INBOX_FOR + 2 * DAY
        await bot.go(50 * MIN, 50)
        check("account:/somewhere/main" in marks(), "not dropped in the hour after a gap, however long it was gone")
        await bot.go(20 * MIN, 50)
        check("account:/somewhere/main" not in marks(), "and then it is", marks())
        assert tid


async def test_quiet() -> None:
    print("\nQuiet hours")
    async with pinging() as (s, bot, _phone):
        one, two, three = (session(s, f"Quay {n}") for n in range(3))
        await settled(bot)
        bot.quiet = True
        for tid in (one, two, three):
            answer(s, tid)
        check(await bot.go(10 * MIN, 50) == [], "nothing goes out")
        owner_marks.put(s.store, three, closed_at=s.now)
        bot.start()
        await bot.go(2 * MIN)
        bot.quiet = False
        sent = await bot.go()
        check(tags(sent) == ["inbox"] and sent[0]["title"] == "2 new in the Inbox", "after it one that says how many are left, also after a restart", sent)
        check(await bot.go(3 * MIN) == [], "and that was it")
        bot.quiet = True
        answer(s, one, "And the fourth.")
        await bot.go()
        bot.quiet = False
        sent = await bot.go()
        check(tags(sent) == [one] and sent[0]["body"] == "And the fourth.", "exactly one comes as itself", sent)
        bot.quiet = True
        answer(s, one)
        await bot.go()
        owner_marks.put(s.store, one, closed_at=s.now)
        bot.quiet = False
        check(await bot.go(3 * MIN) == [], "none left is none")
        answer(s, two)
        s.now += 1
        answer(s, three)
        check(sorted(tags(await bot.go())) == sorted([two, three]), "and by day two are two again")

    async with pinging() as (s, bot, _phone):
        one, two = (session(s, f"Quay {n}") for n in range(2))
        await settled(bot)
        bot.quiet = True
        for tid in (one, two):
            answer(s, tid)
        s.notice("schedule_failed", "a", "It failed.", name="Tides")
        check(await bot.go(5 * MIN, 50) == [], "something that went wrong waits for the morning")
        came = [s.notice("device", "d1", "Tablet came in."), s.notice("guest", "g1", "Robin came in.")]
        sent = await bot.go(5 * MIN, 50)
        check(sorted(tags(sent)) == sorted(came) and all(p["sound"] for p in sent), "a device or guest that came in does not, each once and by itself", sent)
        check(await bot.go(HOUR, 50) == [], "and that was it for the night")
        bot.quiet = False
        sent = await bot.go()
        check(tags(sent) == ["inbox"] and sent[0]["title"] == "3 new in the Inbox", "the morning still says what is left", sent)
        check(await bot.go(3 * MIN) == [], "once")


async def test_notices() -> None:
    print("\nThe same notice again")
    async with pinging() as (s, bot, _phone):
        await settled(bot)

        def fails(level: int = 0) -> str:
            return s.notice("monitor_down", "tides", "No answer.", name="tides", level=level)

        key, sent = "", []
        for _ in range(100):
            key = fails()
            sent += await bot.go(MIN)
        check(tags(sent) == [key], "a monitor that fails a hundred times is one notice and one ping", tags(sent))
        with mock.patch.object(notices, "time", SimpleNamespace(time=lambda: s.now)):
            [one] = notices.read(s.store).values()
            check(one.count == 100, "which says how often", one)
            notices.got_it(s.store, key)
        await bot.go(3 * MIN)
        fails()
        check(tags(await bot.go()) == [key], "after Got it the next one is new")
        # It comes and goes.
        sent = []
        for _ in range(10):
            with mock.patch.object(notices, "time", SimpleNamespace(time=lambda: s.now)):
                notices.clear(s.store, "monitor_down", "tides")
            await bot.go(3 * MIN)
            fails()
            sent += await bot.go(3 * MIN)
        check(sent == [], "one that comes and goes does not ping every time", tags(sent))
        fails(level=2)
        check(tags(await bot.go()) == [key], "but it does when it got worse")

    async with pinging(pings="asks") as (s, bot, _phone):
        await settled(bot)
        s.notice("brake_off", "", "Work goes on.")
        check(await bot.go() == [], "only what asks: a change is not told")
        both = [s.notice("schedule_failed", "a", "It failed."), s.notice("protection", "io", "It is off.")]
        check(sorted(tags(await bot.go(3 * MIN))) == sorted(both), "but what went wrong is, and what asks")



async def test_refusals() -> None:
    print("\nNobody there")
    async with pinging() as (s, bot, phone):
        tid, other = session(s, "Quay 1"), session(s, "Quay 2")
        await settled(bot)
        real, tried = bot.pusher.send, []

        async def away(*_args: object, **_more: object):  # noqa: ANN202
            tried.append(s.now)
            return Sent("unreachable")

        bot.pusher.send = away
        answer(s, tid)
        await bot.go(3 * HOUR)
        gaps = [round(b - a) for a, b in zip(tried, tried[1:])]
        check(gaps[:5] == [30, 120, 600, 1800, 3600], "tried again after longer and longer, and then every hour", gaps)
        answer(s, other)
        await bot.go(5 * MIN)
        owner_marks.put(s.store, tid, closed_at=s.now)
        bot.pusher.send = real
        sent = await bot.go(HOUR + 10)
        check(tags(sent) == [other], "what is still open is told when it works again, and what was dealt with is not", sent)

    print("\nRefused")
    async with pinging("403") as (s, bot, phone):
        tid = session(s)
        await settled(bot)
        answer(s, tid)
        before = len(bot.service.pings)
        await bot.go(4 * HOUR, 50)
        check(len(bot.service.pings) - before == 5, "tried again four times and no more", len(bot.service.pings) - before)
        answer(s, tid)
        await bot.go(2 * HOUR, 50)
        check(len(bot.service.pings) - before == 6, "and once for the next one that is new", len(bot.service.pings) - before)
        phone.on()
        sent = await bot.go()
        check(tags(sent) == [tid], "a new address is not held up by that", sent)

    print("\nGone")
    async with pinging("410") as (s, bot, phone):
        tid = session(s)
        await settled(bot)
        answer(s, tid)
        await bot.go()
        check(phone.device.push is None, "an address that is gone turns them off")
        await bot.go(10)
        check(bot.kept() == {}, "and takes the marks along")
        phone.on("410")
        await bot.go(10)
        answer(s, tid)
        await bot.go(20)
        check(phone.device.push is not None, "that is not believed of a fresh one")
        await bot.go(NEW_SECS + 30)
        check(phone.device.push is None, "but a minute later")

    print("\nA device that does not answer")
    async with pinging("slow") as (s, bot, _phone):
        other = bot.phone("Other")
        PHONES.append(other)
        tid = session(s)
        await settled(bot)
        answer(s, tid)
        whole, push_mod.SEND_SECS = push_mod.SEND_SECS, 0.3
        try:
            sent = await bot.go(20)
        finally:
            push_mod.SEND_SECS = whole
        check("Other" in [p["for"] for p in sent], "holds up no other", sent)


async def test_away() -> None:
    print("\nA device that is off the tailnet")
    async with pinging() as (s, bot, phone):
        other = bot.phone("Tablet")
        PHONES.append(other)
        await settled(bot)
        bot.away = {phone.device.hash}
        before, tid = len(bot.service.pings), session(s)
        answer(s, tid)
        told = {ping["for"]: ping["body"] for ping in await bot.go()}
        check(told["Phone"] == told["Tablet"] + "\nTurn on Tailscale to open this", "it says what to do, under what it says anyway", told)
        check({len(ping.body) for ping in bot.service.pings[before:]} == {2151}, "and is as large as every other one")


async def test_what_leaves() -> None:
    print("\nWhat leaves the house")
    async with pinging() as (s, bot, _phone):
        tid = session(s)
        await settled(bot)
        answer(s, tid)
        before = len(bot.service.pings)
        await bot.go()
        [ping] = bot.service.pings[before:]
        check(ping.headers["ttl"] == str(12 * 3600) and "topic" not in ping.headers, "it waits 12 hours for a phone that is off, and has no topic", ping.headers)
        check(len(ping.body) == 2151, "it has the size of every other one", len(ping.body))

        async def fetched() -> list:
            fetched.times += 1
            return []

        fetched.times = 0
        s.read_usage = fetched
        s.sources[-1].stop()
        bot.start()
        await bot.go(HOUR, 50)
        check(fetched.times == 0, "the looks fetch no usage figures")
        await s.sources[-1].ask(lambda w: None)
        check(fetched.times == 1, "a page does")


# --- Every test ---------------------------------------------------------------

TESTS = [test_kinds, test_places, test_each_kind_is_told, test_notices, test_what_is_new, test_no_ping, test_setting, test_many,
         test_sound, test_settling, test_restarts, test_long_standing, test_quiet, test_refusals, test_away,
         test_what_leaves]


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
