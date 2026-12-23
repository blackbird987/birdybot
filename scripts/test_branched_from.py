#!/usr/bin/env python3
"""Harness for ``ThreadInfo.branched_from``: where a branched thread came from.

The Branch button writes it, and the own app will read it
(docs/design/own-app.md). It is apart from ``parent_thread_id`` on purpose,
because that one means "spawned". Pinned here:

  * it survives a save and a load, an old state file without it loads as None,
    and a thread without it saves no key;
  * the real Branch handler sets it to the thread the button was tapped in,
    and it is on disk before the first message in the new thread;
  * a branched thread still shows in "Your turn", where a spawned one does not.

Run:  python scripts/test_branched_from.py
"""

from __future__ import annotations

import _bootstrap  # noqa: F401  -- relaunches under .venv if deps are missing

import asyncio
import json
import sys
import tempfile
import time
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from bot import config  # noqa: E402
from bot.claude.session_fork import encode_project_path  # noqa: E402
from bot.claude.types import InstanceType  # noqa: E402
from bot.discord import channels, interactions  # noqa: E402
from bot.discord.forums import ForumManager, ForumProject, ThreadInfo  # noqa: E402
from bot.engine import waiting  # noqa: E402
from bot.store.state import StateStore  # noqa: E402

FAILS: list[str] = []
SOURCE = "111"
BRANCH = "222"


def check(cond: bool, label: str) -> None:
    print(f"  {'PASS' if cond else 'FAIL'}  {label}")
    if not cond:
        FAILS.append(label)


def test_round_trip() -> None:
    print("Save and load")
    info = ThreadInfo(thread_id=BRANCH, origin="branch", branched_from=SOURCE)
    back = ThreadInfo.from_dict(json.loads(json.dumps(info.to_dict())))
    check(back.branched_from == SOURCE, "it survives a save and a load")
    check(back.parent_thread_id is None, "and does not turn into a spawn parent")

    plain = ThreadInfo(thread_id=BRANCH).to_dict()
    check("branched_from" not in plain, "a thread that is no branch saves no key")
    check(ThreadInfo.from_dict(plain).branched_from is None,
          "an old record without the key loads as None")


async def _branch(folder: Path) -> tuple[ForumManager, StateStore, list]:
    """Tap Branch in SOURCE, through the real handler, fork and forum map."""
    store = StateStore(folder / "state.json", folder / "results")
    repo = folder / "repo"
    repo.mkdir()
    store.add_repo("a", str(repo))
    forums = ForumManager(None, store, guild_id=1)
    forums._forum_projects["a"] = ForumProject(
        repo_name="a", forum_channel_id="9",
        threads={SOURCE: ThreadInfo(thread_id=SOURCE, session_id="s-1", topic="Source")},
    )

    inst = store.create_instance(InstanceType.QUERY, "Fix the tide table")
    inst.session_id, inst.repo_name, inst.repo_path = "s-1", "a", str(repo)
    store.update_instance(inst)
    projects = folder / "projects"
    sessions = projects / encode_project_path(str(repo))
    sessions.mkdir(parents=True)
    (sessions / "s-1.jsonl").write_text("".join(json.dumps(r) + "\n" for r in (
        {"uuid": "u1", "parentUuid": None, "type": "user", "sessionId": "s-1"},
        {"uuid": "u2", "parentUuid": "u1", "type": "assistant", "sessionId": "s-1"},
    )))

    seen: list = []

    async def send_text(channel_id, text, silent=False):  # noqa: ANN001, ANN202
        saved = json.loads((folder / "state.json").read_text())
        threads = saved["platform_state"]["discord"]["forum_projects"]["a"]["threads"]
        seen.append((channel_id, text, threads[BRANCH]))

    async def nothing(*a, **k):  # noqa: ANN002, ANN003, ANN202
        return None

    bot = SimpleNamespace(
        _store=store, _forums=forums, _send_redirect=nothing,
        _ctx=lambda channel_id, **k: SimpleNamespace(
            channel_id=channel_id, store=store, messenger=SimpleNamespace(send_text=send_text)),
    )
    tap = SimpleNamespace(
        channel_id=int(SOURCE), message=SimpleNamespace(id=5),
        user=SimpleNamespace(id=7, display_name="Owner"),
        followup=SimpleNamespace(send=nothing),
    )
    post = mock.AsyncMock(return_value=(SimpleNamespace(id=int(BRANCH)), None))
    with mock.patch.object(config, "CLAUDE_PROJECTS_DIR", projects), \
            mock.patch.object(config, "DATA_DIR", folder), \
            mock.patch.object(channels, "create_forum_post", post), \
            mock.patch.object(ForumManager, "get_or_create_forum",
                              mock.AsyncMock(return_value=SimpleNamespace(id=9))), \
            mock.patch.object(ForumManager, "wake_repo_if_dormant", nothing), \
            mock.patch.object(ForumManager, "_auto_follow_thread", nothing):
        await interactions._handle_branch(bot, tap, inst.id, SimpleNamespace(is_owner=True))
        await asyncio.sleep(0)
    return forums, store, seen


def test_handler(folder: Path) -> None:
    print("The Branch button")
    forums, store, seen = asyncio.run(_branch(folder))
    info = forums.forum_projects["a"].threads.get(BRANCH)
    check(info is not None and info.origin == "branch", "the tap made a branched thread")
    if info is None:
        return
    check(info.branched_from == SOURCE, "it knows the thread it was branched from")
    check(info.parent_thread_id is None and info.spawn_depth == 0,
          "it is not a spawned child")
    check(info.session_id not in (None, "s-1"), "it runs on its own copy of the session")
    check(bool(seen) and seen[0][0] == BRANCH
          and seen[0][2].get("branched_from") == SOURCE,
          "the link was on disk before the first message in the new thread")

    fresh = ForumManager(None, StateStore(folder / "state.json", folder / "results"), guild_id=1)
    fresh.load_forum_map()
    check(fresh.forum_projects["a"].threads[BRANCH].branched_from == SOURCE,
          "it is still there after a restart")

    print("Needs you")
    now = time.time()
    info.last_turn_at = now - 60

    def turns() -> list:
        found = waiting.collect(store, forums.forum_projects, now=now)
        return [i.thread_id for i in found if i.kind == "your_turn"]

    check(turns() == [BRANCH], 'a branched thread shows in "Your turn"')
    info.parent_thread_id = SOURCE
    check(turns() == [], "a spawned one does not, so the two must stay apart")


def main() -> int:
    test_round_trip()
    with tempfile.TemporaryDirectory(prefix="branched-from-") as tmp:
        test_handler(Path(tmp))
    print()
    if FAILS:
        print(f"{len(FAILS)} FAILED:")
        for f in FAILS:
            print(f"  - {f}")
        return 1
    print("All passed.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
