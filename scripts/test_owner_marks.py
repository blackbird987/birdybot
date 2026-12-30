"""What the owner decided about a session: closed, pinned, named.

    python scripts/test_owner_marks.py

1. The marks: who writes them, what they do to a broken state, and that they go
   with their thread (``bot/engine/owner_marks.py``).
2. A close by the owner, with and without an end card, by Close, Merge or Discard,
   and never by the bot or a guest. The moment is the tap.
3. When a turn counts as ended: before a Close tapped right after the answer.
4. The previous release reads and writes the state with the marks still whole. It
   runs that release from its tag, on a made-up state in a scratch folder.

No live bot, no Discord, no real state.
"""

from __future__ import annotations

import asyncio
import json
import os
import subprocess
import sys
import tempfile
import time
import traceback
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
for _key in ("DISCORD_BOT_TOKEN", "DISCORD_GUILD_ID", "DISCORD_LOBBY_CHANNEL_ID", "DISCORD_USER_ID"):
    os.environ.setdefault(_key, "1")
os.environ.pop("BOT_REBOOT_REQUEST", None)

from bot.claude.types import Instance, InstanceOrigin, InstanceStatus, InstanceType  # noqa: E402
from bot.discord.forums import ForumManager, ForumProject, ThreadInfo  # noqa: E402
from bot.engine import owner_marks, recap, snooze, waiting  # noqa: E402
from bot.engine.branch_actions import _finish_branch_action  # noqa: E402
from bot.platform.base import RequestContext  # noqa: E402
from bot.store.state import StateStore  # noqa: E402

# The last release without this module. A state the marks are in has to survive it.
BEFORE = "v0.102.72"
T, OTHER, SID = "900000000000000001", "900000000000000002", "sess-1"
FAILS: list[str] = []


def check(ok: object, label: str, detail: object = "") -> None:
    print(f"  {'PASS' if ok else 'FAIL'}  {label}{'' if ok else f'  {detail}'}")
    if not ok:
        FAILS.append(label)


def iso(at: float) -> str:
    return datetime.fromtimestamp(at, timezone.utc).isoformat()


class Messenger:
    def __init__(self) -> None:
        self.closed: list[str] = []

    async def close_conversation(self, cid, *, skip_mention=False):  # noqa: ANN001
        self.closed.append(cid)

    async def send_text(self, *_a, **_kw):  # noqa: ANN002, ANN003
        return "1"

    async def edit_text(self, *_a, **_kw):  # noqa: ANN002, ANN003
        return True

    async def strip_button_rows(self, *_a, **_kw):  # noqa: ANN002, ANN003
        return None

    def escape(self, text: str) -> str:
        return text


class World:
    """One session thread, answered a minute ago, in a real state store."""

    def __init__(self, tmp: Path, *, origin: InstanceOrigin = InstanceOrigin.DIRECT, **run) -> None:  # noqa: ANN003
        self.now = time.time()
        self.path = tmp / "state.json"
        self.store = StateStore(self.path, tmp / "results")
        self.store.add_repo("harbor", str(tmp))
        info = ThreadInfo(thread_id=T, session_id=SID, topic="Tide table")
        info.last_human_at = self.now - 300
        self.project = ForumProject("harbor", "700", threads={T: info, OTHER: ThreadInfo(thread_id=OTHER)})
        self.manager = ForumManager.__new__(ForumManager)
        self.manager._store, self.manager._forum_projects = self.store, {"harbor": self.project}
        self.run = self.turn(60, origin=origin, **run)
        self.manager.note_turn_finished(T)
        self.messenger = Messenger()

    def turn(self, ago: float, status: str = "completed", **fields) -> Instance:  # noqa: ANN003
        run = Instance(id=f"q-{int(ago * 10)}", name=None, instance_type=InstanceType.QUERY, prompt="p",
                       repo_name="harbor", repo_path="/nowhere",
                       status=InstanceStatus(status), session_id=SID)
        run.created_at, run.finished_at = iso(self.now - ago - 5), iso(self.now - ago)
        for key, value in fields.items():
            setattr(run, key, value)
        self.store.update_instance(run)
        return run

    def ctx(self, *, owner: bool = True) -> RequestContext:
        return RequestContext(messenger=self.messenger, channel_id=T, platform="discord", store=self.store,
                              runner=None, session_id=SID, repo_name="harbor", user_id="1", is_owner=owner)

    @property
    def info(self) -> ThreadInfo:
        return self.project.threads[T]

    @property
    def closed_at(self) -> float | None:
        return owner_marks.of(self.store, T).closed_at

    def asks(self) -> list[str]:
        self.manager.save_forum_map()
        return [i.kind for i in waiting.collect(self.store, self.manager._forum_projects) if i.thread_id == T]


def test_marks(tmp: Path) -> None:
    print("\nThe marks")
    w = World(tmp)
    s = w.store
    check(owner_marks.read(s) == {} and owner_marks.of(s, T) == owner_marks.NONE == owner_marks.of(s, None), "none at first")
    owner_marks.put(s, T, closed_at=5.0, name="Tides")
    owner_marks.put(s, T, pinned_at=7.0)
    check(owner_marks.of(s, T) == owner_marks.Marks(5.0, 7.0, "Tides"), "one is added without losing another", owner_marks.of(s, T))
    owner_marks.put(s, T, closed_at=None, pinned_at=None, name=None)
    check(owner_marks.read(s) == {}, "a thread without marks leaves nothing behind")

    s.get_platform_state("discord")[owner_marks.KEY] = {T: "x", OTHER: {"closed_at": True, "name": " ", "pinned_at": "3"}}
    check(set(owner_marks.read(s).values()) == {owner_marks.NONE}, "what is not a mark is none")
    s.get_platform_state("discord")[owner_marks.KEY] = []
    check(owner_marks.read(s) == {}, "nor is a list")

    owner_marks.put(s, T, closed_at=5.0)
    owner_marks.put(s, OTHER, closed_at=6.0)
    w.manager.save_forum_map()
    check(owner_marks.of(s, T).closed_at == 5.0, "saving the threads leaves them alone")
    s.save(wait=True)
    again = StateStore(w.path, tmp / "results")
    check(owner_marks.read(again) == owner_marks.read(s) != {}, "they survive a restart")

    async def gone(_tid):  # noqa: ANN001, ANN202
        return None
    w.manager._fetch_thread = gone
    asyncio.run(w.manager.discard_session_thread(T))
    check(set(owner_marks.read(s)) == {OTHER}, "and go with their thread")

    is_closed = owner_marks.is_closed
    check(is_closed(5.0, 5.0, None) and not is_closed(5.0, 4.0, 5.1) and not is_closed(None), "closed until anything newer")


def test_close(tmp: Path) -> None:
    print("\nA close by the owner")
    for name, run in (("an answer", {}), ("a question", {"needs_input": True}),
                      ("a failure", {"status": "failed", "error": "boom"})):
        w = World(tmp / name.replace(" ", ""))
        w.store._instances.clear()
        w.turn(60, **run)
        before = w.asks()
        asyncio.run(recap.on_close_tap(w.ctx(), "q-600", None))
        check(before and w.asks() == [], f"{name}, without an end card, leaves the list", (before, w.asks()))
        check(w.messenger.closed == [T], "and the thread closes")
        w.turn(-5)
        w.manager.note_turn_finished(T)
        check(w.asks() == ["your_turn"], "a new answer brings the session back, and only that", w.asks())

    w = World(tmp / "card")
    w.store.put_recap(T, {"open_items": ["Look at it"], "posted_at": w.now - 50, "repo": "harbor", "msg_id": "5"})
    check("open_items" in w.asks(), "an end card with something open is in the list", w.asks())
    asyncio.run(recap.on_close_tap(w.ctx(), "q-600", "5", at=w.now - 20))
    check(w.asks() == [] and w.closed_at == round(w.now - 20, 3) and w.store.get_recap(T)["closed_at"] == w.now - 20,
          "a close with its own moment keeps that moment", (w.asks(), w.closed_at))

    w = World(tmp / "guest")
    asyncio.run(recap.on_close_tap(w.ctx(owner=False), "q-600", None))
    check(w.closed_at is None and w.asks() == ["your_turn"], "a guest's close is not the owner's")
    asyncio.run(recap.close_thread(w.store, w.messenger, T))
    check(w.closed_at is None and w.messenger.closed == [T, T], "nor is the bot's")


def test_branch(tmp: Path) -> None:
    print("\nMerge and Discard")

    def finish(name: str, *, owner: bool = True, card: dict | None = None, **kw):  # noqa: ANN003, ANN202
        w = World(tmp / name, **{k: kw.pop(k) for k in ("needs_input",) if k in kw})
        w.run.branch = kw.pop("branch", None)
        w.store.update_instance(w.run)
        if card:
            w.store.put_recap(T, card | {"posted_at": w.now - 50, "msg_id": "5"})
        offer = kw.pop("offer", None)
        if offer:
            w.store._choice_offers[T] = {"instance_id": w.run.id, "msg_id": "9", "labels": ["A", "B"], "offered_at": w.now - 50}
        asyncio.run(_finish_branch_action(w.ctx(owner=owner), w.run, "Merged", None, at=w.now - 30, **kw))
        return w

    w = finish("gone")
    check(w.closed_at == round(w.now - 30, 3) and w.asks() == [], "with the branch gone it is a close, at the tap", w.closed_at)
    check(finish("kept", branch="claude-bot/t-1").closed_at is None, "not when the branch is still there")
    check(finish("blocked", keep_open=True).closed_at is None, "not when the merge must not ship")
    check(finish("guest", owner=False).closed_at is None, "not by a guest")
    check(finish("items", card={"open_items": ["Look at it"]}).closed_at is None, "not with something open on the end card")
    check(finish("question", needs_input=True).closed_at is None, "not with a question that stands")
    check(finish("choice", offer=True).closed_at is None, "not with a choice that stands")

    w = World(tmp / "auto")
    asyncio.run(_finish_branch_action(w.ctx(), w.run, "Merged", None))
    check(w.closed_at is None, "a merge nobody tapped is no close")
    w = World(tmp / "oncard")
    asyncio.run(recap.branch_resolved(w.ctx(), at=w.now - 30))
    check(w.closed_at == round(w.now - 30, 3) and w.messenger.closed == [T], "from an end card the same")


def test_turn_end(tmp: Path) -> None:
    print("\nWhen a turn ended")
    w = World(tmp)
    end = round(w.now - 60, 3)
    check(w.info.last_turn_at == end, "is when its run ended, not when the thread is tidied up", w.info.last_turn_at)
    asyncio.run(recap.on_close_tap(w.ctx(), "q-600", None, at=w.now - 59))
    w.manager.note_turn_finished(T)
    check(w.asks() == [] and w.info.last_turn_at == end, "so a Close right after the answer stays closed")
    w.info.last_human_at = w.now - 10
    w.manager.note_turn_finished(T)
    check(w.info.last_turn_at >= w.now, "a turn without a run ends now")
    w.info.session_id = None
    w.manager.note_turn_finished(T, now=w.now + 9)
    check(w.info.last_turn_at == round(w.now + 9, 3), "and a given moment is kept")


OLDER = """
import json, sys
from pathlib import Path
from bot.discord.forums import ForumProject
from bot.store.state import StateStore
path = Path(sys.argv[1])
store = StateStore(path, path.parent / "results")
state = store.get_platform_state("discord")
state["forum_projects"] = {k: ForumProject.from_dict(v).to_dict() for k, v in state["forum_projects"].items()}
store.set_platform_state("discord", state)
for tid, record in store.list_snoozes().items():
    store.put_snooze(tid, dict(record), now=0)
store.set_alias("older", "was here")
store.save(wait=True)
"""


def test_previous_version(tmp: Path) -> None:
    print(f"\nThe release before ({BEFORE}) on a state with the marks")
    tar = subprocess.run(["git", "-C", str(ROOT), "archive", BEFORE, "bot"], capture_output=True, check=False)
    if tar.returncode:
        check(False, f"needs the tag {BEFORE} (git fetch --tags)", tar.stderr.decode()[:200])
        return
    code, data = tmp / "code", tmp / "data"
    code.mkdir(parents=True)
    data.mkdir()
    subprocess.run(["tar", "-x", "-C", str(code)], input=tar.stdout, check=True)
    w = World(data)
    w.manager.save_forum_map()
    fill(w)
    w.store.save(wait=True)
    before = json.loads(w.path.read_text())
    ran = subprocess.run([sys.executable, "-c", OLDER, str(w.path)], cwd=code, capture_output=True, text=True,
                         env=os.environ | {"PYTHONPATH": str(code), "BOT_SCRATCH_DATA_DIR": str(data)}, check=False)
    check(ran.returncode == 0, "starts on it", ran.stderr[-600:])
    after = json.loads(w.path.read_text())
    check(after["snoozes"] == before["snoozes"] and after["snoozes"][T]["short"] is True, "with what is put off until the list is short", after["snoozes"])
    check(after["aliases"].get("older") == "was here", "and wrote it")
    check(after["platform_state"]["discord"][owner_marks.KEY] == before["platform_state"]["discord"][owner_marks.KEY] != {},
          "every mark is whole", after["platform_state"]["discord"].keys())
    again = StateStore(w.path, data / "results")
    check(owner_marks.read(again) == owner_marks.read(w.store), "and this version reads them as they were")
    check(owner_marks.closings(again) == owner_marks.closings(w.store) != {}, "with the closes that wait out their minute")


def fill(w: World) -> None:
    """Everything this version keeps that the one before does not know."""
    owner_marks.put(w.store, T, closed_at=w.now, pinned_at=w.now - 5, name="Tides", name_due=w.now)
    owner_marks.put(w.store, OTHER, pinned_at=w.now - 9)
    owner_marks.put_closing(w.store, "close-0000000001", {
        "at": w.now, "due": w.now + 60, "state": "waiting", "threads": {T: w.now - 50, OTHER: None}, "left": [T, OTHER],
        "stayed": [], "confirmed": [T]})
    snooze.put_off(w.store, T, snooze.latest(w.now), now=w.now, short=True)


TESTS = [test_marks, test_close, test_branch, test_turn_end, test_previous_version]


def main() -> int:
    for test in TESTS:
        with tempfile.TemporaryDirectory(prefix="owner-marks-") as tmp:
            try:
                test(Path(tmp))
            except Exception:
                traceback.print_exc()
                check(False, f"{test.__name__} ran to its end")
    print(f"\n{'All checks passed.' if not FAILS else f'FAILED: {len(FAILS)}'}")
    for name in FAILS:
        print(f"  - {name}")
    return 1 if FAILS else 0


if __name__ == "__main__":
    sys.exit(main())
