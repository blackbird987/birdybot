#!/usr/bin/env python3
"""Regression test: the startup forum reconcile, phase by phase.

``ForumManager.reconcile_forums`` was one 230-line function. It is now a fixed
sequence of named phases, and two rules have to survive the split:

  * the phases run in the same order as before (validate and publish the
    map, normalize threads, ensure repo posts, drop legacy verify boards,
    migrate archive channels, ensure personal posts);
  * a hidden repo is skipped only by the phase that *creates* posts in its
    forum. Legacy cleanup and auto-follow still run on it, because they
    repair state that must be right whenever the forum comes back.

Following the pinned threads is not one of the phases: it can take minutes when
Discord limits it, and startup waits for the reconcile. ``on_ready`` starts it
afterwards, in the background and once per process.

Also pinned: a sleeping thread keeps its sleep marker when its name is
normalized, and auto-follow skips unset ids and re-reads personal forums.

Run:  python scripts/test_reconcile_forums.py
"""

from __future__ import annotations

import _bootstrap  # noqa: F401  -- relaunches under .venv if deps are missing

import asyncio
import logging
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import discord  # noqa: E402

from bot.discord import channels, forums, spawn_colors  # noqa: E402
from bot.discord.access import AccessConfig, UserAccess  # noqa: E402
from bot.discord.forums import ForumManager, ForumProject  # noqa: E402
from bot.discord.startup import StartupMixin  # noqa: E402
from bot.engine import waiting  # noqa: E402

FAILS: list[str] = []


def check(cond: bool, label: str) -> None:
    print(f"  {'PASS' if cond else 'FAIL'}  {label}")
    if not cond:
        FAILS.append(label)


class _Store:
    def __init__(self, dormant: set[str] | None = None) -> None:
        self.dormant = dormant or set()

    def is_repo_dormant(self, name: str) -> bool:
        return name in self.dormant

    def list_instances(self):  # noqa: ANN201
        return []

    def get_platform_state(self, name: str) -> dict:
        return {}


def _manager(store: _Store, client=None) -> ForumManager:  # noqa: ANN001
    fm = ForumManager(client or MagicMock(), store, guild_id=1, category_id=2)
    fm.save_forum_map = lambda: None
    return fm


async def _arm_phase_order() -> None:
    print("phases run in order")
    category = MagicMock(spec=discord.CategoryChannel)
    guild = MagicMock()
    guild.get_channel.return_value = category
    client = MagicMock()
    client.get_guild.return_value = guild
    fm = _manager(_Store(), client)
    calls: list[str] = []

    def rec(name, result=None):  # noqa: ANN001, ANN202
        async def a(*_a, **_k):  # noqa: ANN002, ANN003
            calls.append(name)
        def s(*_a, **_k):  # noqa: ANN002, ANN003
            calls.append(name)
            return result
        return s if result is not None else a

    fm._validated_projects = rec("validate", {})
    for name in ("_normalize_forum_threads", "_ensure_repo_posts",
                 "_drop_legacy_verify_boards", "_migrate_archive_channels",
                 "_ensure_user_posts", "_auto_follow_pinned"):
        setattr(fm, name, rec(name))
    await fm.reconcile_forums()
    check(calls == ["validate", "_normalize_forum_threads", "_ensure_repo_posts",
                    "_drop_legacy_verify_boards", "_migrate_archive_channels",
                    "_ensure_user_posts"],
          f"order, and following threads is not in it (got {calls})")

    calls.clear()
    client.get_guild.return_value = None
    await fm.reconcile_forums()
    check(calls == [], "no guild: nothing runs")


async def _arm_ready_before_follow() -> None:
    print("the bot is ready while threads are still being followed")
    calls: list[str] = []
    release = asyncio.Event()
    fm = _manager(_Store())

    async def reconcile_phase(*_a, **_k):  # noqa: ANN002, ANN003, ANN202
        calls.append("phase")

    async def nothing(*_a, **_k):  # noqa: ANN002, ANN003, ANN202
        return None

    async def slow_follow() -> None:
        calls.append("follow")
        await release.wait()
        raise RuntimeError("follow boom")

    guild = MagicMock()
    guild.get_channel.return_value = MagicMock(spec=discord.CategoryChannel)
    fm._client.get_guild.return_value = guild
    fm.load_forum_map = lambda: None
    fm._validated_projects = lambda *_a: {}
    for name in ("_normalize_forum_threads", "_ensure_repo_posts",
                 "_drop_legacy_verify_boards", "_migrate_archive_channels",
                 "_ensure_user_posts"):
        setattr(fm, name, reconcile_phase)
    fm.reconcile_user_forum_permissions = nothing
    fm._auto_follow_pinned = slow_follow

    class _Bot(StartupMixin):
        user = "bot"
        _voice_enabled = True
        _category_name = ""
        _monitor_started = True
        _control_rooms_cleaned = _guest_buttons_stripped = True
        _forum_pins_reconciled = _limit_titles_repaired = _leftover_holds_checked = True
        _reconcile_guest_roles = _warmup_then_refresh_lobby = _startup_worktree_cleanup = nothing
        _start_usage_notifier = lambda self: None  # noqa: E731

        def __init__(self) -> None:
            self._forums = fm
            self._ready_event = asyncio.Event()
            self._dashboard = MagicMock()
            running = SimpleNamespace(done=lambda: False)
            self._periodic_refresh_task = self._usage_queue_task = self._image_sweep_task = running

    bot = _Bot()
    errors: list[str] = []

    class _Capture(logging.Handler):
        def emit(self, record) -> None:  # noqa: ANN001
            errors.append(record.getMessage() + str(record.exc_info and record.exc_info[1]))

    capture = _Capture(level=logging.ERROR)
    logger = logging.getLogger("bot.discord.startup")
    logger.addHandler(capture)
    start = asyncio.create_task(bot.on_ready())
    try:
        await asyncio.wait({start}, timeout=2)
        await asyncio.sleep(0.01)
        check(bot._ready_event.is_set(), "ready is set while the follow pass still runs")
        check(calls == ["phase"] * 5 + ["follow"], f"it starts after the reconcile (got {calls})")
        if start.done():
            await bot.on_ready()
            await asyncio.sleep(0.01)
        check(calls.count("follow") == 1, "a reconnect does not start a second pass")
        release.set()
        await asyncio.sleep(0.01)
        check(any("follow boom" in e for e in errors), f"a failure in it is logged (got {errors})")
    finally:
        start.cancel()
        await asyncio.gather(start, return_exceptions=True)
        logger.removeHandler(capture)
        waiting.set_listener(None)


async def _arm_changes_during_follow() -> None:
    print("a forum made, or access granted, during the follow pass")
    fm = _manager(_Store())
    fm._forum_projects = {
        n: ForumProject(repo_name=n, forum_channel_id=n, control_thread_id=n) for n in ("1", "2")}
    followed: list[str] = []

    async def fetch(tid):  # noqa: ANN001, ANN202
        return SimpleNamespace(id=tid)

    async def follow(_ch, repo) -> None:  # noqa: ANN001
        followed.append(repo)
        fm._forum_projects.setdefault("new", ForumProject(repo_name="new", forum_channel_id="9"))

    # load_access_config hands out one cached object, and /access grant adds to it.
    cfg = AccessConfig(users={
        u: UserAccess(user_id=u, display_name=u, archive_thread_id=u) for u in ("71", "72")})

    async def follow_user(_ch, uid) -> None:  # noqa: ANN001
        followed.append(uid)
        cfg.users.setdefault("73", UserAccess(user_id="73", display_name="new"))

    async def no_sleep(_s) -> None:  # noqa: ANN001
        return None

    fm._fetch_thread, fm._auto_follow_thread = fetch, follow
    fm._auto_follow_user_thread = follow_user
    orig_cfg, orig_sleep = forums.load_access_config, forums.asyncio.sleep
    forums.load_access_config = lambda: cfg
    forums.asyncio.sleep = no_sleep
    error = None
    try:
        await fm._auto_follow_pinned()
    except RuntimeError as exc:
        error = exc
    finally:
        forums.load_access_config, forums.asyncio.sleep = orig_cfg, orig_sleep
    check(error is None and followed == ["1", "2", "71", "72"],
          f"the pass goes on (got {followed}, {error})")


async def _arm_hidden_repos() -> None:
    print("hidden repos: posts skipped, repair still runs")
    fm = _manager(_Store(dormant={"parked"}))
    fm._forum_projects = {
        "live": ForumProject(repo_name="live", forum_channel_id="10"),
        "parked": ForumProject(repo_name="parked", forum_channel_id="20"),
    }
    created: list[tuple[str, str]] = []

    async def control(name):  # noqa: ANN001
        created.append(("control", name))

    async def archive(name):  # noqa: ANN001
        created.append(("archive", name))

    fm.ensure_control_post = control
    fm.ensure_archive_thread = archive
    await fm._ensure_repo_posts()
    check(created == [("control", "live"), ("archive", "live")],
          f"only the live repo got posts, control before archive (got {created})")

    # Legacy verify board cleanup still runs on the hidden repo.
    fm._forum_projects["parked"].legacy_verify_thread_id = "99"
    deleted: list[int] = []
    thread = MagicMock(spec=discord.Thread)

    async def delete():
        deleted.append(99)
    thread.delete = delete

    async def fetch(cid):  # noqa: ANN001
        return thread
    fm._client.fetch_channel = fetch
    await fm._drop_legacy_verify_boards()
    check(deleted == [99], "legacy board in a hidden forum is deleted")
    check(fm._forum_projects["parked"].legacy_verify_thread_id is None,
          "legacy id cleared")

    # Auto-follow still runs on the hidden repo.
    fm._forum_projects["parked"].control_thread_id = "21"
    followed: list[tuple[str, str]] = []

    async def fetch_thread(tid):  # noqa: ANN001
        return SimpleNamespace(id=tid)

    async def follow(ch, repo):  # noqa: ANN001
        followed.append((repo, str(ch.id)))

    fm._fetch_thread = fetch_thread
    fm._auto_follow_thread = follow
    orig_cfg, orig_sleep = forums.load_access_config, forums.asyncio.sleep
    forums.load_access_config = lambda: AccessConfig()

    async def no_sleep(_s):  # noqa: ANN001
        return None
    forums.asyncio.sleep = no_sleep
    try:
        await fm._auto_follow_pinned()
    finally:
        forums.load_access_config, forums.asyncio.sleep = orig_cfg, orig_sleep
    check(followed == [("parked", "21")], f"hidden control room followed (got {followed})")


async def _arm_auto_follow() -> None:
    print("auto-follow batches")
    fm = _manager(_Store())
    fm._forum_projects = {
        "a": ForumProject(repo_name="a", forum_channel_id="1",
                          control_thread_id="11", archive_thread_id="12"),
        "b": ForumProject(repo_name="b", forum_channel_id="2"),
    }
    fm._forum_projects["a"].monitor_thread_id = "13"
    followed: list[tuple[str, str]] = []
    sleeps: list[float] = []

    async def fetch_thread(tid):  # noqa: ANN001
        return None if tid == 12 else SimpleNamespace(id=tid)

    async def follow(ch, repo):  # noqa: ANN001
        followed.append((repo, str(ch.id)))

    async def follow_user(ch, uid):  # noqa: ANN001
        followed.append((f"user:{uid}", str(ch.id)))

    async def sleep(s):  # noqa: ANN001
        sleeps.append(s)

    fm._fetch_thread = fetch_thread
    fm._auto_follow_thread = follow
    fm._auto_follow_user_thread = follow_user
    cfg = AccessConfig(users={
        "u1": UserAccess(user_id="u1", display_name="U", control_thread_id="31",
                         archive_thread_id="32"),
    })
    orig_cfg, orig_sleep = forums.load_access_config, forums.asyncio.sleep
    forums.load_access_config = lambda: cfg
    forums.asyncio.sleep = sleep
    try:
        await fm._auto_follow_pinned()
    finally:
        forums.load_access_config, forums.asyncio.sleep = orig_cfg, orig_sleep
    check(followed == [("a", "11"), ("a", "13"), ("user:u1", "31"), ("user:u1", "32")],
          f"followed the fetchable threads (got {followed})")
    check(sleeps == [0.5, 0.5], f"one sleep per non-empty batch (got {sleeps})")


async def _arm_thread_names() -> None:
    print("thread name normalization")
    fm = _manager(_Store())
    proj = ForumProject(repo_name="r", forum_channel_id="1")
    edits: list[str] = []

    class _Thread:
        def __init__(self, name: str) -> None:
            self.id = 5
            self.name = name

        async def edit(self, name=None, **_k):  # noqa: ANN001, ANN003
            edits.append(name)
            self.name = name

    async def compose(tid, base, p, store):  # noqa: ANN001
        return base

    orig = spawn_colors.compose_name
    spawn_colors.compose_name = compose
    try:
        sleeping = channels.build_sleeping_thread_name("fix the thing")
        t = _Thread(sleeping)
        changed = await fm._normalize_thread_name(t, proj)
        check(not changed and edits == [], "an already-clean sleeping name is left alone")
        check(channels.parse_thread_name(t.name)[0], "sleep marker kept")

        t = _Thread("repo│fix the thing")
        await fm._normalize_thread_name(t, proj)
        check(edits and edits[0] == "fix the thing", f"legacy prefix stripped (got {edits})")
        check(t.name == channels.build_thread_name("fix the thing"),
              f"result is the current awake form (got {t.name!r})")
    finally:
        spawn_colors.compose_name = orig


async def main() -> int:
    await _arm_phase_order()
    await _arm_ready_before_follow()
    await _arm_changes_during_follow()
    await _arm_hidden_repos()
    await _arm_auto_follow()
    await _arm_thread_names()
    print()
    if FAILS:
        print(f"FAILED: {len(FAILS)}")
        for f in FAILS:
            print(f"  - {f}")
        return 1
    print("All checks passed.")
    return 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
