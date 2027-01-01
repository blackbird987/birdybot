"""Forum-based session management: ForumProject, ThreadInfo, ForumManager.

Owns all forum/thread data structures, lookups, creation, sync, and
history population. ClaudeBot delegates forum operations through
ForumManager's public interface.
"""

from __future__ import annotations

import asyncio
import enum
import logging
import re
import secrets
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Awaitable, Callable, Mapping

import discord

from bot import config, secret_detect, vault
from bot import test_webhook_gate as webhook_gate
from bot.procutil import run_capture
from bot.discord import channels
from bot.discord import mirror
from bot.discord import thread_names
from bot.discord import access as access_mod
from bot.discord.access import load_access_config
from bot.discord.titles import is_limit_message_title, read_ai_title
from bot.engine import fresh_start, owner_marks, owner_words, repo_desc
from bot.engine import sessions as sessions_mod
from bot.platform.base import RequestContext
from bot.platform.recording import goes_later, one_event, send_line
from bot.platform.redact import redact_secrets
from bot.textutil import parse_iso_utc, without_directives

if TYPE_CHECKING:
    from bot.claude.types import Instance
    from bot.discord.adapter import DiscordMessenger
    from bot.platform.formatting import FinalizeInfo
    from bot.store.state import StateStore

log = logging.getLogger(__name__)

# Thread names a control room may still be carrying from an older version.
# Includes the current name so a thread that already matches is recognised
# (and then skipped) rather than renamed to itself on every refresh.
_LEGACY_CONTROL_ROOM_NAMES = ("Control Center", "Control Room")

# How many Control Rooms may redraw at once. Each refresh used to fire one
# unbounded task per room, which put 30-odd PATCHes on the wire together and
# accounted for nearly all of the bot's global rate-limit hits.
CONTROL_REFRESH_CONCURRENCY = 2


def control_digest(embed: discord.Embed, view: discord.ui.View | None) -> str:
    """A stable digest of what an embed and its buttons would show."""
    import hashlib
    import json
    payload = {
        "embed": embed.to_dict(),
        "components": view.to_components() if view is not None else [],
    }
    raw = json.dumps(payload, sort_keys=True, default=str)
    return hashlib.sha256(raw.encode()).hexdigest()

# Gap between renames when repairing old titles, so a batch of them stays well
# clear of Discord's limit on channel edits.
REPAIR_TITLE_PACE_SECS = 1.0

# For putting an old post back to sleep after a rename that did not go through.
BACK_TO_SLEEP_SECS = 20

# How much of a thread a briefing reads, by whether it is for a resumed session:
# messages and bytes. That one reads more because its caps per message are wider
# too. Discord gives at most 100 messages per call.
_PRIME_LIMITS = {True: (100, 128 * 1024), False: (50, 64 * 1024)}
# Ours and not quoted, so it stands outside the fences.
PRIME_INCOMPLETE = ("(Discord could not be asked, so this comes from the bot's own record "
                    "and may be incomplete.)")


# --- Data structures ---


@dataclass
class ThreadInfo:
    thread_id: str
    session_id: str | None = None
    origin: str = "bot"           # "bot" or "cli"
    topic: str = ""
    _synced_msg_count: int = 0
    _title_generated: bool = False
    # Per-thread settings (None = inherit global default)
    mode: str | None = None
    context: str | None = None        # None=inherit, ""=cleared, str=set
    verbose_level: int | None = None
    effort: str | None = None         # None=inherit, "low"/"medium"/"high"/"xhigh"/"max"
    # Model pin for this thread (/model). None=never set, ""=explicitly back
    # to default routing, str=a --model name. Never validated against a list
    # of known models -- see formatting.normalize_model for why.
    model: str | None = None
    # User who created this thread (None = owner)
    user_id: str | None = None
    user_name: str | None = None
    # All users who interacted with this thread (for close mentions)
    user_ids: set[str] = field(default_factory=set)
    # [BOT_CMD: /spawn] — depth of this thread in a spawn chain. 0 = top-level
    # (user opened it directly); 1 = created by a spawn directive. The directive
    # handler caps recursion at depth 1, so spawned threads can't fan out further.
    spawn_depth: int = 0
    # Orchestrator loop: if this thread was created by a /spawn directive, points
    # back at the parent so the child can ping the parent on finalize. Set when
    # the child thread is created; never changes after.
    parent_thread_id: str | None = None
    # The thread whose Branch button made this one (docs/design/own-app.md).
    # Not parent_thread_id: that one means "spawned", so the branch would drop
    # out of "Needs you" and could join a spawn wave. The bot itself does not
    # read it, it is recorded for the own app.
    branched_from: str | None = None
    # Orchestrator wave cap: count of children this thread has spawned in the
    # current orchestration run. Resets to 0 when the user types a fresh message
    # (every other entry path: replay/schedule/autopilot/callback_resume/
    # wave_resume/spawn_dispatch, leaves it intact so the cap survives across the loop).
    spawn_wave_count: int = 0
    # Spawn-color slot index (0..6). Stamped on every family member by
    # spawn_colors helpers. Lets the family self-heal after state loss and
    # keeps the historical color visible after the slot has been released.
    color_slot: int | None = None
    # Self-wake runaway guard: consecutive turns that requested a wake on this
    # thread. check_wake_request bumps it on every turn that requests a wake (a
    # [BOT_CMD: /wake] directive or the legacy file; regardless of source — the
    # first is usually the human-initiated turn) and resets it to 0 on any turn
    # that doesn't (genuine completion or a plain reply). Caps a never-completing
    # poll loop at config.MAX_CONSEC_WAKES.
    wake_count: int = 0
    # Unattended-turn nudge guard: consecutive auto-nudges sent to an unattended
    # turn (cooldown retry / self-wake fire) that dead-ended without a wake or a
    # [TURN_COMPLETE] marker. check_wake_request bumps it per nudge and resets on
    # any turn that ends cleanly (marker present, a wake scheduled, or a human
    # reply). Caps the re-nudge loop at config.MAX_CONSEC_NUDGES.
    nudge_count: int = 0
    # "Needs you" (bot/engine/waiting.py): when the bot's last turn here
    # finished and when a person last wrote or tapped here (epoch seconds).
    # A turn newer than the last human message is the owner's turn.
    last_turn_at: float | None = None
    last_human_at: float | None = None
    # Epoch seconds. When a start that the weekly brake or a usage limit kept back
    # in this thread was let go, from which its spawn wave's clocks count, and when
    # one the brake held was cancelled, which settles a held child as killed.
    brake_released_at: float | None = None
    held_cancelled_at: float | None = None

    def to_dict(self) -> dict:
        d = {
            "thread_id": self.thread_id,
            "session_id": self.session_id,
            "origin": self.origin,
            "topic": self.topic,
            "_synced_msg_count": self._synced_msg_count,
            "_title_generated": self._title_generated,
        }
        if self.mode is not None:
            d["mode"] = self.mode
        if self.context is not None:
            d["context"] = self.context
        if self.verbose_level is not None:
            d["verbose_level"] = self.verbose_level
        if self.effort is not None:
            d["effort"] = self.effort
        if self.model is not None:
            d["model"] = self.model
        if self.user_id is not None:
            d["user_id"] = self.user_id
        if self.user_name is not None:
            d["user_name"] = self.user_name
        if self.user_ids:
            d["user_ids"] = sorted(self.user_ids)
        if self.spawn_depth:
            d["spawn_depth"] = self.spawn_depth
        if self.parent_thread_id:
            d["parent_thread_id"] = self.parent_thread_id
        if self.branched_from:
            d["branched_from"] = self.branched_from
        if self.spawn_wave_count:
            d["spawn_wave_count"] = self.spawn_wave_count
        if self.color_slot is not None:
            d["color_slot"] = self.color_slot
        if self.wake_count:
            d["wake_count"] = self.wake_count
        if self.nudge_count:
            d["nudge_count"] = self.nudge_count
        if self.last_turn_at is not None:
            d["last_turn_at"] = self.last_turn_at
        if self.last_human_at is not None:
            d["last_human_at"] = self.last_human_at
        if self.brake_released_at is not None:
            d["brake_released_at"] = self.brake_released_at
        if self.held_cancelled_at is not None:
            d["held_cancelled_at"] = self.held_cancelled_at
        return d

    @classmethod
    def from_dict(cls, data: dict) -> ThreadInfo:
        return cls(
            thread_id=data["thread_id"],
            session_id=data.get("session_id"),
            origin=data.get("origin", "bot"),
            topic=data.get("topic", ""),
            _synced_msg_count=data.get("_synced_msg_count", 0),
            _title_generated=data.get("_title_generated", False),
            mode=data.get("mode"),
            context=data.get("context"),
            verbose_level=data.get("verbose_level"),
            effort=data.get("effort"),
            model=data.get("model"),
            user_id=data.get("user_id"),
            user_name=data.get("user_name"),
            user_ids=set(data.get("user_ids", [])),
            spawn_depth=data.get("spawn_depth", 0),
            parent_thread_id=data.get("parent_thread_id"),
            branched_from=data.get("branched_from"),
            spawn_wave_count=data.get("spawn_wave_count", 0),
            color_slot=data.get("color_slot"),
            wake_count=data.get("wake_count", 0),
            nudge_count=data.get("nudge_count", 0),
            last_turn_at=data.get("last_turn_at"),
            last_human_at=data.get("last_human_at"),
            brake_released_at=data.get("brake_released_at"),
            held_cancelled_at=data.get("held_cancelled_at"),
        )


class RebindResult(enum.Enum):
    """Outcome of a session-rebind attempt on a thread.

    State mutation is sync (returns this enum); the user-visible message on
    rejection is dispatched by the async wrapper in attach_session_callbacks.
    """
    ACCEPTED = "accepted"
    NOOP_SAME_SESSION = "noop_same_session"
    REJECTED_REPO_MISMATCH = "rejected_repo_mismatch"
    REJECTED_NO_REPO = "rejected_no_repo"
    UNKNOWN_THREAD = "unknown_thread"


@dataclass
class ForumProject:
    repo_name: str
    forum_channel_id: str
    threads: dict[str, ThreadInfo] = field(default_factory=dict)
    control_thread_id: str | None = None
    control_message_id: str | None = None
    archive_thread_id: str | None = None
    archive_migrated: bool = False
    # Legacy — kept only for migration from text channel to forum thread
    archive_channel_id: str | None = None
    monitor_thread_id: str | None = None
    # Legacy Verify Board thread id — loaded from old state.json entries so
    # reconcile can delete the pinned thread, never re-serialized. The stored
    # verify_items list is intentionally dropped on load (feature removed).
    legacy_verify_thread_id: str | None = None

    @property
    def post_ids(self) -> set[str]:
        """The threads in this forum that are the bot's own posts, not sessions."""
        return {tid for tid in (self.control_thread_id, self.archive_thread_id,
                                self.monitor_thread_id) if tid}

    def to_dict(self) -> dict:
        d = {
            "repo_name": self.repo_name,
            "forum_channel_id": self.forum_channel_id,
            "threads": {k: v.to_dict() for k, v in self.threads.items()},
        }
        if self.control_thread_id:
            d["control_thread_id"] = self.control_thread_id
        if self.control_message_id:
            d["control_message_id"] = self.control_message_id
        if self.archive_thread_id:
            d["archive_thread_id"] = self.archive_thread_id
        if self.archive_migrated:
            d["archive_migrated"] = self.archive_migrated
        if self.archive_channel_id:
            d["archive_channel_id"] = self.archive_channel_id
        if self.monitor_thread_id:
            d["monitor_thread_id"] = self.monitor_thread_id
        return d

    @classmethod
    def from_dict(cls, data: dict) -> ForumProject:
        threads = {
            k: ThreadInfo.from_dict(v)
            for k, v in data.get("threads", {}).items()
        }
        return cls(
            repo_name=data["repo_name"],
            forum_channel_id=data.get("forum_channel_id", ""),
            threads=threads,
            control_thread_id=data.get("control_thread_id"),
            control_message_id=data.get("control_message_id"),
            archive_thread_id=data.get("archive_thread_id"),
            archive_migrated=data.get("archive_migrated", False),
            archive_channel_id=data.get("archive_channel_id"),
            monitor_thread_id=data.get("monitor_thread_id"),
            legacy_verify_thread_id=data.get("verify_board_thread_id"),
        )


class ForumManager:
    """Manages forum projects, threads, and session mappings.

    Dependencies: discord.Client (for channel ops), StateStore (for
    persistence and repo list), guild/category IDs. Does NOT hold a
    reference to ClaudeBot.
    """

    def __init__(
        self,
        client: discord.Client,
        store: StateStore,
        guild_id: int,
        category_id: int | None = None,
        discord_user_id: int | None = None,
    ) -> None:
        self._client = client
        self._store = store
        self._guild_id = guild_id
        self._category_id = category_id
        self._discord_user_id = discord_user_id

        self._forum_projects: dict[str, ForumProject] = {}
        self._forum_lock = asyncio.Lock()
        self._gone_forum_ids: frozenset[str] = frozenset()   # found by the last reconcile
        self._thread_lock = asyncio.Lock()
        # In-memory set of user forum control room thread IDs (O(1) skip check)
        self._user_control_thread_ids: set[str] = set()
        # In-memory set of archive channel IDs (O(1) skip check)
        self._archive_channel_ids: set[int] = set()
        # Cache: repo_path -> has git remote (remotes rarely change at runtime)
        self._remote_cache: dict[str, bool] = {}
        # Per-thread cached priming digest (raw user text — kept in-memory only,
        # never serialized to state.json; cleared on session rebind or failed run).
        self._prime_cache: dict[str, str] = {}
        # Threads whose current message the secret door deleted: priming's "drop
        # the newest user message" would otherwise drop an earlier one.
        self.current_message_gone: set[str] = set()
        # Control Room redraws: digest of what each message last showed (by
        # message id, set only after a successful edit) so an unchanged
        # render costs no request, and a cap on how many edit at once so a
        # sweep of every room cannot burst into Discord's global rate limit
        # (docs/design/ark-refresh.md).
        self._control_digests: dict[str, str] = {}
        self._control_sem = asyncio.Semaphore(CONTROL_REFRESH_CONCURRENCY)

    @property
    def forum_projects(self) -> dict[str, ForumProject]:
        return self._forum_projects

    @property
    def user_control_thread_ids(self) -> set[str]:
        return self._user_control_thread_ids

    @property
    def archive_channel_ids(self) -> set[int]:
        return self._archive_channel_ids

    @property
    def category_id(self) -> int | None:
        return self._category_id

    @category_id.setter
    def category_id(self, value: int | None) -> None:
        self._category_id = value

    # --- Auto-Follow Helpers ---

    async def _auto_follow_thread(self, thread: discord.Thread, repo_name: str) -> None:
        """Add owner + users granted this repo to a thread so they auto-follow."""
        uids = [str(self._discord_user_id)] if self._discord_user_id else []
        cfg = load_access_config()
        uids += [uid for uid, ua in cfg.users.items()
                 if ua.global_access or repo_name in ua.repos]
        await self._add_followers(thread, uids)

    async def _auto_follow_user_thread(self, thread: discord.Thread, user_id: str) -> None:
        """Add specific user + owner to a personal forum thread."""
        uids = [user_id]
        if self._discord_user_id:
            uids.append(str(self._discord_user_id))
        await self._add_followers(thread, uids)

    async def _add_followers(self, thread: discord.Thread, user_ids: list[str]) -> None:
        """Add these guild members to a thread, concurrently.

        An id that is not a member (or not a number) is skipped, and
        add_user is a no-op for someone already in the thread.
        """
        guild = self._client.get_guild(self._guild_id)
        if not guild:
            return
        targets: list[discord.Member] = []
        for uid in user_ids:
            try:
                member = guild.get_member(int(uid))
            except (ValueError, TypeError):
                continue
            if member and member not in targets:
                targets.append(member)
        if not targets:
            return
        results = await asyncio.gather(
            *(thread.add_user(m) for m in targets),
            return_exceptions=True,
        )
        for m, r in zip(targets, results):
            if isinstance(r, Exception):
                log.debug("Failed to auto-follow user %s to thread %s: %s", m.id, thread.id, r)

    # --- Forum-Session Mapping ---

    def load_forum_map(self) -> None:
        """Load forum->project mapping from platform_state."""
        state = self._store.get_platform_state("discord")
        raw = state.get("forum_projects", {})
        self._forum_projects = {
            k: ForumProject.from_dict(v) for k, v in raw.items()
        }
        self._archive_channel_ids = set()
        for p in self._forum_projects.values():
            if p.archive_thread_id:
                self._archive_channel_ids.add(int(p.archive_thread_id))
            if p.archive_channel_id:
                self._archive_channel_ids.add(int(p.archive_channel_id))
        log.info("Loaded %d forum projects", len(self._forum_projects))

    def save_forum_map(self, *, persist: bool = True) -> None:
        """Persist forum->project mapping to platform_state."""
        state = self._store.get_platform_state("discord")
        state["forum_projects"] = {k: v.to_dict() for k, v in self._forum_projects.items()}
        self._store.set_platform_state("discord", state, persist=persist)

    def note_turn_finished(self, thread_id: str, now: float | None = None) -> None:
        """Stamp a session thread's last finished turn, for "Your turn".

        With the moment its run ended, not the moment we got here: the card is
        up before this, and a Close tapped in between has to count as later
        (docs/design/needs-you.md). Without a run since the last word of a person
        (a typed command, a turn that broke before it had one) it is now.

        Marked dirty, not saved: the 60s auto-save covers it, and a stamp
        lost to a crash only drops one thread from that line.
        """
        lookup = self.thread_to_project(str(thread_id))
        if lookup is None:
            return
        proj, info = lookup
        if str(thread_id) in proj.post_ids:
            return
        if now is None:
            ended = self._last_run_ended(info)
            if ended is None or ended < (info.last_human_at or 0):
                now = time.time()
            else:
                now = max(ended, info.last_turn_at or 0)
        info.last_turn_at = round(now, 3)
        self.save_forum_map(persist=False)

    def take_back_quiet_turn(self, thread_id: str) -> None:
        """A check that found nothing new can have had an earlier try that a usage limit
        or a restart ended, and that one was stamped. Put the moment before it back."""
        lookup = self.thread_to_project(str(thread_id))
        if lookup is None or not lookup[1].session_id or not lookup[1].last_turn_at:
            return
        info = lookup[1]
        now = fresh_start.current(self._store)
        quiet = {round(e.timestamp(), 3) for i in self._store.list_instances(all_=True)
                 if now(i.session_id) == info.session_id and i.nothing_new and (e := parse_iso_utc(i.finished_at))}
        if info.last_turn_at in quiet and (before := self._last_run_ended(info)):
            info.last_turn_at = round(before, 3)
            self.save_forum_map(persist=False)

    def _last_run_ended(self, info: ThreadInfo) -> float | None:
        if not info.session_id:
            return None
        now = fresh_start.current(self._store)
        ends = (parse_iso_utc(i.finished_at) for i in self._store.list_instances(all_=True)
                if now(i.session_id) == info.session_id and i.finished_at and not i.nothing_new)
        return max((e.timestamp() for e in ends if e), default=None)

    def session_to_thread(self, session_id: str) -> tuple[str, ThreadInfo] | None:
        """Reverse lookup: find thread for a session_id. Returns (thread_id, info).

        Also for one the thread was in before it started fresh."""
        session_id = fresh_start.current(self._store)(session_id)
        for proj in self._forum_projects.values():
            for tid, info in proj.threads.items():
                if info.session_id == session_id:
                    return tid, info
        return None

    def thread_to_project(self, thread_id: str) -> tuple[ForumProject, ThreadInfo] | None:
        """Find project + thread info for a thread_id."""
        for proj in self._forum_projects.values():
            info = proj.threads.get(thread_id)
            if info:
                return proj, info
        return None

    def forum_by_channel_id(self, forum_id: str) -> ForumProject | None:
        """Find project by forum channel ID."""
        for proj in self._forum_projects.values():
            if proj.forum_channel_id == forum_id:
                return proj
        return None

    def repo_for_channel(self, channel_id: str, channel=None) -> str | None:
        """Which repo a channel belongs to, for any channel in a repo forum.

        Three inputs resolve, in cost order: a *session* thread we recorded, a
        repo's forum channel itself, and any other thread whose parent is one
        of those forums. The third is the one that matters — a command typed
        in the Control Room, the post that actually displays the blurb, is in
        a thread `thread_to_project` never recorded.

        Pass `channel` when the caller already holds the object. The Control
        Room auto-archives like any forum post, and discord.py evicts an
        archived thread from its cache, so `get_channel` returns None for
        precisely the case this exists for; an interaction's own `channel` is
        built from the gateway payload and is there either way.
        """
        lookup = self.thread_to_project(channel_id)
        if lookup:
            return lookup[0].repo_name
        proj = self.forum_by_channel_id(channel_id)
        if proj:
            return proj.repo_name
        if channel is None:
            try:
                channel = self._client.get_channel(int(channel_id))
            except (TypeError, ValueError):
                return None
        parent_id = getattr(channel, "parent_id", None)
        if parent_id:
            proj = self.forum_by_channel_id(str(parent_id))
            if proj:
                return proj.repo_name
        return None

    def is_user_forum(self, forum_id: str) -> tuple[str, str] | None:
        """Check if a forum is a user's personal forum. Returns (user_id, user_name) or None."""
        cfg = load_access_config()
        for uid, ua in cfg.users.items():
            if ua.forum_channel_id == forum_id:
                return uid, ua.display_name
        return None

    def user_forum_thread_to_repo(self, thread: discord.Thread) -> str | None:
        """Resolve repo name from a thread's tags in a user's personal forum."""
        repos = self._store.list_repos()
        for tag in thread.applied_tags:
            if tag.name in repos:
                return tag.name
        return None

    # --- Forum Provisioning ---

    async def ensure_user_forum(
        self, user_id: int, display_name: str, repo_names: list[str],
    ) -> discord.ForumChannel | None:
        """Create or get a personal forum channel for a granted user."""
        guild = self._client.get_guild(self._guild_id)
        if not guild or not self._category_id:
            return None
        category = guild.get_channel(self._category_id)
        if not category or not isinstance(category, discord.CategoryChannel):
            return None

        forum = await channels.ensure_user_forum(
            guild, category, guild.me, user_id,
            display_name, repo_names,
            owner_id=self._discord_user_id,
        )

        # Create welcome post if not already done
        if forum:
            cfg = load_access_config()
            ua = cfg.users.get(str(user_id))
            if ua and not ua.welcome_posted:
                try:
                    welcome_thread, _ = await channels.create_user_welcome_post(
                        forum, display_name, repo_names, buttons=ua.buttons,
                    )
                    ua.welcome_posted = True
                    access_mod.save_access_config(cfg)
                except Exception:
                    log.warning("Failed to create welcome post in forum %s for user %s, will retry next startup",
                                forum.id, user_id, exc_info=True)
                    welcome_thread = None
                if welcome_thread:
                    try:
                        await self._auto_follow_user_thread(welcome_thread, str(user_id))
                    except Exception:
                        log.warning("Failed to auto-follow welcome thread %s for user %s", welcome_thread.id, user_id)
            # Create control room post
            try:
                await self.ensure_user_control_post(str(user_id), forum)
            except Exception:
                log.warning("Failed to create control room in forum %s for user %s",
                            forum.id, user_id, exc_info=True)

        return forum

    async def reconcile_user_forum_permissions(self) -> int:
        """Bring every granted user's forum overwrite up to date.

        Runs on startup so a permission added to GUEST_FORUM_ALLOWS reaches
        forums that already exist. Idempotent: no API call when nothing is
        missing. Returns how many forums were changed.
        """
        guild = self._client.get_guild(self._guild_id)
        if not guild:
            return 0
        changed = 0
        for uid, ua in load_access_config().users.items():
            if not ua.forum_channel_id:
                continue
            forum = guild.get_channel(int(ua.forum_channel_id))
            if not isinstance(forum, discord.ForumChannel):
                continue
            try:
                if await channels.reconcile_guest_overwrite(forum, guild, int(uid)):
                    changed += 1
            except Exception:
                log.warning("Failed to reconcile permissions on forum %s for user %s",
                            forum.id, uid, exc_info=True)
        return changed

    async def sync_user_forum_tags(self, user_id: str) -> None:
        """Sync a user's forum tags to match their current access grants."""
        cfg = load_access_config()
        ua = cfg.users.get(user_id)
        if not ua or not ua.forum_channel_id:
            return
        guild = self._client.get_guild(self._guild_id)
        if not guild:
            return
        forum = guild.get_channel(int(ua.forum_channel_id))
        if not forum or not isinstance(forum, discord.ForumChannel):
            return
        repo_names = list(ua.repos.keys())
        await channels.sync_user_forum_tags(forum, repo_names)

    async def get_or_create_forum(self, repo_name: str) -> discord.ForumChannel | None:
        """Get or create a forum channel for a repo.

        Lock discipline: ``_forum_lock`` is held across the Discord create
        call so concurrent callers for the same repo can't both create
        duplicate forums. Forum creation is once-per-repo so the
        contention is sparse; safety-first beats throughput here.
        """
        guild = self._client.get_guild(self._guild_id)
        if not guild or not self._category_id:
            return None
        category = guild.get_channel(self._category_id)
        if not category or not isinstance(category, discord.CategoryChannel):
            return None

        async with self._forum_lock:
            # Double-check after acquiring lock
            if repo_name in self._forum_projects:
                existing = self._forum_projects[repo_name]
                if existing.forum_channel_id:
                    forum = guild.get_channel(int(existing.forum_channel_id))
                    if forum and isinstance(forum, discord.ForumChannel):
                        return forum
                    log.warning("Forum %s for repo %s was deleted, recreating", existing.forum_channel_id, repo_name)

            forum = await channels.ensure_forum(guild, category, repo_name)
            if repo_name not in self._forum_projects:
                self._forum_projects[repo_name] = ForumProject(
                    repo_name=repo_name,
                    forum_channel_id=str(forum.id),
                )
            else:
                self._forum_projects[repo_name].forum_channel_id = str(forum.id)
            self.save_forum_map()
            return forum

    async def _archive_category(self) -> "discord.CategoryChannel | None":
        """The category that parks hidden repo forums, created on demand."""
        guild = self._client.get_guild(self._guild_id)
        if not guild or not guild.me or not self._category_id:
            return None
        base = guild.get_channel(self._category_id)
        if not base or not isinstance(base, discord.CategoryChannel):
            return None
        return await channels.ensure_archive_category(
            guild, base, guild.me, owner_id=self._discord_user_id,
        )

    async def _move_repo_forum(self, repo_name: str, hidden: bool) -> str:
        """Move a repo's forum between the main and the archive category.

        Nothing is ever deleted here: the forum, its threads and its pinned
        posts survive the move untouched. Returns a short human-readable
        description of what happened, for logging and for the reply.
        """
        proj = self._forum_projects.get(repo_name)
        if proj is None or not proj.forum_channel_id:
            return "no forum was registered"

        guild = self._client.get_guild(self._guild_id)
        channel = guild.get_channel(int(proj.forum_channel_id)) if guild else None
        if channel is None:
            return "no forum channel found"

        # Resolving the target and moving into it happen under one lock:
        # hiding several repos at once resolves the archive category several
        # times, and ensure_archive_category scans-then-creates, so two
        # concurrent hides would otherwise each create their own category.
        try:
            async with self._forum_lock:
                if hidden:
                    target = await self._archive_category()
                else:
                    target = (guild.get_channel(self._category_id)
                              if self._category_id else None)
                    if target is not None and not isinstance(
                            target, discord.CategoryChannel):
                        target = None
                if target is None:
                    return "could not resolve the target category"
                if channel.category_id == target.id:
                    return "forum was already there"
                # sync_permissions is deliberately NOT set. A repo forum can
                # carry its own overwrites -- a per-repo access grant is one
                # extra entry on the forum itself, not on the category -- and
                # syncing would overwrite the forum's list with the archive
                # category's, silently revoking that guest. Unhiding would
                # then sync to the main category and still not restore it.
                # The move alone is the mechanism; the forum keeps the
                # private overwrites it was created with either way.
                await channel.edit(category=target)
        except discord.HTTPException as exc:
            log.warning("Could not move forum for %s: %s", repo_name, exc)
            return f"moving the forum channel failed: {exc}"
        except Exception as exc:
            log.warning("Could not move forum for %s", repo_name, exc_info=True)
            return f"moving the forum channel failed: {exc}"

        log.info("Moved forum %s for repo %s into %s",
                 proj.forum_channel_id, repo_name, target.name)
        return f"forum moved to {target.name}"

    async def wake_repo_if_dormant(
        self, repo_name: str, notify_channel_id: str | None = None,
    ) -> bool:
        """Un-hide a repo the moment real work starts in it.

        Hiding parks a forum out of the sidebar, so a self-wake firing (or a
        spawn landing) inside a hidden repo would post its result somewhere
        the user has stopped looking. Work is the strongest possible signal
        that the repo is not dormant after all, so it retrieves itself.

        Called from all four ways something reaches a forum:
        ``get_or_create_session_thread`` (a new thread), the forum-message
        route in ``bot.py`` (the user typing in an existing one),
        ``_replay_to_thread`` (every unattended resume), and ``_replay_chain``
        (a /chain the weekly brake held). Adding a fifth without calling
        this parks work where nobody will see it.

        Returns True if the repo was hidden and has now been brought back.
        """
        if not repo_name or repo_name == "_default":
            return False
        if not self._store.is_repo_dormant(repo_name):
            return False
        self._store.set_repo_dormant(repo_name, False)
        try:
            await self.unhide_repo_forum(repo_name)
        except Exception:
            log.warning("Could not un-park forum for woken repo %s",
                        repo_name, exc_info=True)
        log.info("Repo %s un-hidden, work started in it", repo_name)
        if notify_channel_id:
            try:
                ch = self._client.get_channel(int(notify_channel_id))
                if isinstance(ch, (discord.TextChannel, discord.Thread)):
                    await send_line(
                        ch,
                        f"-# `{repo_name}` was hidden; un-hiding it, work "
                        f"just started here.")
            except Exception:
                log.debug("Could not post un-hide notice", exc_info=True)
        return True

    async def hide_repo_forum(self, repo_name: str) -> str:
        """Park a repo's forum in the archive category (nothing is deleted)."""
        return await self._move_repo_forum(repo_name, hidden=True)

    async def unhide_repo_forum(self, repo_name: str) -> str:
        """Bring a hidden repo's forum back into the main category."""
        return await self._move_repo_forum(repo_name, hidden=False)

    async def get_or_create_session_thread(
        self, repo_name: str, session_id: str | None, topic: str,
        origin: str = "bot",
        forum_channel_id: str | None = None,
        user_id: str | None = None,
        user_name: str | None = None,
        name_override: str | None = None,
        settings: Mapping[str, str | None] | None = None,
    ) -> discord.Thread | None:
        """Find existing thread for session, or create a new one in the repo's forum.

        If forum_channel_id is provided, create the thread in that forum (personal
        user forum) instead of the repo's default forum. When name_override is
        given, it replaces the sanitized topic-derived thread name (used by
        /spawn to inject a color prefix at create-time). ``settings`` is the
        mode, effort and model a new thread starts with, by name.
        """
        # A run in a hidden repo un-hides it. This has to sit above the
        # already-has-a-thread early return below: a resumed session in a
        # hidden repo is exactly the case that would otherwise keep posting
        # into a parked forum nobody is looking at.
        try:
            await self.wake_repo_if_dormant(repo_name)
        except Exception:
            log.debug("Wake-on-work check failed for %s", repo_name, exc_info=True)

        # Check if session already has a thread
        if session_id:
            result = self.session_to_thread(session_id)
            if result:
                tid, info = result
                ch = self._client.get_channel(int(tid))
                if ch and isinstance(ch, discord.Thread):
                    return ch
                try:
                    ch = await self._client.fetch_channel(int(tid))
                    if isinstance(ch, discord.Thread):
                        return ch
                except (discord.NotFound, discord.Forbidden):
                    pass
                # Thread gone — remove stale mapping
                for proj in self._forum_projects.values():
                    proj.threads.pop(tid, None)
                owner_marks.forget(self._store, tid)
                fresh_start.forget(self._store, tid)

        # Resolve the target forum
        if forum_channel_id:
            guild = self._client.get_guild(self._guild_id)
            forum = guild.get_channel(int(forum_channel_id)) if guild else None
            if not forum or not isinstance(forum, discord.ForumChannel):
                log.warning("Personal forum %s not found, falling back to repo forum", forum_channel_id)
                forum = await self.get_or_create_forum(repo_name)
        else:
            forum = await self.get_or_create_forum(repo_name)
        if not forum:
            return None

        thread = None
        own = dict(settings or {})
        # Hold _thread_lock across the Discord create call. Two messages
        # arriving concurrently for the same session_id would otherwise both
        # create real Discord threads and orphan one of them. Serializing
        # creates is cheap (per-user pace) and the safety guarantee matters
        # more than the marginal contention.
        async with self._thread_lock:
            # Double-check after lock (another message may have created it)
            if session_id:
                result = self.session_to_thread(session_id)
                if result:
                    tid, _ = result
                    try:
                        ch = await self._client.fetch_channel(int(tid))
                        if isinstance(ch, discord.Thread):
                            return ch  # existing thread — no follow needed
                    except (discord.NotFound, discord.Forbidden):
                        pass

            if name_override:
                thread_name = name_override[:100]
            else:
                thread_name = channels.build_channel_name(topic) if topic != "new-session" else "new-session"
            thread, _msg = await channels.create_forum_post(
                forum, thread_name, origin=origin,
                topic_preview=topic,
                current_mode=own.get("mode") or self._store.mode,
                current_effort=own.get("effort") or self._store.effort,
                controls=not access_mod.buttons_disabled_for(load_access_config(), user_id, forum.id),
            )

            # Apply repo tag in personal forums
            if forum_channel_id:
                tag_map = {t.name: t for t in forum.available_tags}
                repo_tag = tag_map.get(repo_name)
                if repo_tag:
                    try:
                        await thread.edit(applied_tags=[repo_tag])
                    except Exception:
                        log.warning("Failed to apply repo tag %s to thread %s", repo_name, thread.id)

            # Store mapping
            proj = self._forum_projects.get(repo_name)
            if proj:
                proj.threads[str(thread.id)] = ThreadInfo(
                    thread_id=str(thread.id),
                    session_id=session_id,
                    origin=origin,
                    topic=topic,
                    user_id=user_id,
                    user_name=user_name,
                    **own,
                )
                self.save_forum_map()
            else:
                log.warning("No ForumProject for repo %s — thread %s created but unmapped", repo_name, thread.id)

        # Auto-follow outside the lock — don't block other session creation
        if thread:
            try:
                if forum_channel_id and user_id:
                    await self._auto_follow_user_thread(thread, str(user_id))
                else:
                    await self._auto_follow_thread(thread, repo_name)
            except Exception:
                log.warning("Failed to auto-follow session thread %s", thread.id)

        return thread

    async def discard_session_thread(self, thread_id: str) -> None:
        """Remove a thread that was made for a session which never began.
        Never raises: the caller is on its way out with the reason."""
        for proj in self._forum_projects.values():
            if proj.threads.pop(thread_id, None) is not None:
                owner_marks.forget(self._store, thread_id)
                fresh_start.forget(self._store, thread_id)
                self.save_forum_map()
        try:
            thread = await self._fetch_thread(int(thread_id))
            if thread is not None:
                await thread.delete()
        except Exception as exc:
            log.warning("Could not delete the empty thread %s (%s)", thread_id, type(exc).__name__)

    # --- Thread Sync ---

    async def sync_single_thread(self, thread_id: str, messenger: DiscordMessenger) -> None:
        """Refresh a single session thread: pull latest CLI messages."""
        lookup = self.thread_to_project(thread_id)
        if not lookup:
            return
        proj, info = lookup
        session_id = info.session_id
        repo_name = proj.repo_name
        if not session_id:
            return

        ch = await self._get_or_fetch(int(thread_id))
        if ch is None:
            return
        if not isinstance(ch, (discord.TextChannel, discord.Thread)):
            return

        # Check if there's a newer CLI session for this repo
        if repo_name and repo_name != "_default":
            repo_path = self._store.list_repos().get(repo_name, "")
            if repo_path:
                latest = await asyncio.to_thread(
                    sessions_mod.find_latest_session_for_repo, repo_path,
                )
                if latest and latest["id"] != session_id and info.origin == "cli":
                    info.session_id = latest["id"]
                    info.origin = "cli"
                    info._synced_msg_count = 0
                    self.save_forum_map()
                    log.info("Single-sync updated thread %s to session %s", thread_id, latest["id"][:12])
                    session_id = latest["id"]

        await self.populate_thread_history(ch, session_id, thread_id, messenger=messenger)
        log.info("Single-sync refreshed thread %s", thread_id)

    async def reconcile_forums(self) -> None:
        """Validate forum channels on startup. Clean stale mappings.

        Runs as a fixed sequence of phases. Hidden repos are skipped only by
        the two that *create or redraw* something in a forum that was
        deliberately parked (``_ensure_repo_posts`` here, and
        ``_pin_scopes`` in the pin pass). The rest -- thread-name
        normalization, stale-tag clearing, legacy verify cleanup, archive
        migration -- deliberately still run on hidden repos: they repair
        state that must be correct whenever the forum comes back, and
        skipping them would leave a woken repo subtly stale. So does
        ``_auto_follow_pinned``, which on_ready starts afterwards.

        The bot counts as ready only once this returns, so nothing that can
        take minutes belongs here.
        """
        guild = self._client.get_guild(self._guild_id)
        if not guild or not self._category_id:
            return
        if getattr(guild, "unavailable", False) is True:
            log.warning("The server is not available, so its forums are not looked at")
            return
        category = guild.get_channel(self._category_id)
        if not category or not isinstance(category, discord.CategoryChannel):
            return

        self._gone_forum_ids = await self._find_gone_forums(guild)
        # Made and published under the lock, without an await between: the app can
        # have added or changed a project since the map was loaded.
        async with self._forum_lock:
            valid_projects = self._validated_projects(guild, category)
            if valid_projects != self._forum_projects:
                self._forum_projects = valid_projects
                self.save_forum_map()

        await self._normalize_forum_threads(guild, valid_projects)
        await self._ensure_repo_posts()
        await self._drop_legacy_verify_boards()
        await self._migrate_archive_channels(guild)
        await self._ensure_user_posts()

    async def _find_gone_forums(self, guild: discord.Guild) -> frozenset[str]:
        """Mapped forums that Discord itself says do not exist.

        One that is missing from the cache proves nothing, and dropping a project
        takes its conversations out of every list.
        """
        gone = set()
        for proj in list(self._forum_projects.values()):
            fid = proj.forum_channel_id
            if not fid or isinstance(guild.get_channel(int(fid)), discord.ForumChannel):
                continue
            try:
                found = await self._client.fetch_channel(int(fid))
            except discord.NotFound:
                gone.add(fid)
            except Exception as exc:
                log.warning("Forum %s could not be looked up (%s), so it stays",
                            fid, type(exc).__name__)
            else:
                if not isinstance(found, discord.ForumChannel):
                    gone.add(fid)
        return frozenset(gone)

    def _validated_projects(
        self, guild: discord.Guild, category: discord.CategoryChannel,
    ) -> dict[str, ForumProject]:
        """The forum map minus forums that are gone, plus unmapped forums
        found in the category (personal forums excepted)."""
        valid_projects: dict[str, ForumProject] = {}
        for repo_name, proj in self._forum_projects.items():
            if proj.forum_channel_id not in self._gone_forum_ids:
                valid_projects[repo_name] = proj
            else:
                log.info("Removed stale forum mapping for repo %s (forum %s gone)", repo_name, proj.forum_channel_id)

        user_forum_ids = {
            ua.forum_channel_id for ua in load_access_config().users.values()
            if ua.forum_channel_id
        }
        for ch in category.channels:
            if not isinstance(ch, discord.ForumChannel):
                continue
            if str(ch.id) in user_forum_ids:
                continue
            if not self.forum_by_channel_id(str(ch.id)):
                repo_name = ch.name
                if repo_name not in valid_projects:
                    valid_projects[repo_name] = ForumProject(
                        repo_name=repo_name,
                        forum_channel_id=str(ch.id),
                    )
                    log.info("Discovered unmapped forum %s (%s)", ch.id, ch.name)
        return valid_projects

    async def _normalize_forum_threads(
        self, guild: discord.Guild, projects: dict[str, ForumProject],
    ) -> None:
        """Clean up thread names and clear stale "active" tags."""
        from bot.claude.types import InstanceStatus
        running_sessions = {
            i.session_id for i in self._store.list_instances()
            if i.status == InstanceStatus.RUNNING and i.session_id
        }
        for proj in projects.values():
            if not proj.forum_channel_id:
                continue
            forum = guild.get_channel(int(proj.forum_channel_id))
            if not forum or not isinstance(forum, discord.ForumChannel):
                continue
            active_tag = {t.name: t for t in forum.available_tags}.get("active")
            normalized_count = 0
            for thread in forum.threads:
                if await self._normalize_thread_name(thread, proj):
                    normalized_count += 1
                if active_tag and active_tag in thread.applied_tags:
                    info = proj.threads.get(str(thread.id))
                    if not info or info.session_id not in running_sessions:
                        new_tags = [t for t in thread.applied_tags if t != active_tag]
                        try:
                            await thread.edit(applied_tags=new_tags[:5])
                            log.info("Cleared stale active tag: %s", thread.id)
                        except Exception:
                            log.debug("Failed to clear stale active tag", exc_info=True)
            if normalized_count:
                log.info(
                    "Normalized %d thread name(s) for forum %s",
                    normalized_count,
                    proj.repo_name,
                )

    async def _normalize_thread_name(
        self, thread: discord.Thread, proj: ForumProject,
    ) -> bool:
        """Rewrite one thread's name into the current form. True if the
        normalized name was applied."""
        # Legacy migration: strip "repo│" prefix
        if "\u2502" in thread.name:
            new_name = thread.name.split("\u2502", 1)[1].strip()
            if new_name:
                old_name = thread.name
                try:
                    await thread.edit(name=new_name[:100])
                    log.info("Renamed thread %s: %s -> %s", thread.id, old_name, new_name)
                except Exception:
                    log.debug("Failed to rename thread %s", thread.id, exc_info=True)
        # Legacy migration: strip old emoji prefixes AND normalize
        # stacked spawn-color + 💤 prefixes into the single-emoji form.
        # parse_thread_name now returns a bare topic, so we must
        # re-apply the active family color (or sleep marker) on rebuild,
        # otherwise this would strip live spawn colors every boot.
        is_sleeping, topic = channels.parse_thread_name(thread.name)
        clean_name = await thread_names.compose(
            self._store, proj, str(thread.id), topic, sleeping=is_sleeping,
        )
        if clean_name == thread.name:
            return False
        try:
            thread_names.count_edit(str(thread.id))
            await thread.edit(name=clean_name)
            log.info("Normalized thread name: %s", thread.id)
            return True
        except Exception:
            log.debug("Failed to normalize thread name", exc_info=True)
            return False

    async def _ensure_repo_posts(self) -> None:
        """Create a missing control room, then a missing archive thread, in
        every repo forum that is not hidden."""
        for repo_name, proj in self._forum_projects.items():
            if self._store.is_repo_dormant(repo_name):
                continue
            if proj.forum_channel_id and not proj.control_thread_id:
                try:
                    await self.ensure_control_post(repo_name)
                except Exception:
                    log.debug("Failed to create control room for %s", repo_name, exc_info=True)

        for repo_name, proj in self._forum_projects.items():
            if self._store.is_repo_dormant(repo_name):
                continue
            if proj.forum_channel_id and not proj.archive_thread_id:
                try:
                    await self.ensure_archive_thread(repo_name)
                except Exception:
                    log.debug("Failed to create archive thread for %s",
                              repo_name, exc_info=True)

    async def _drop_legacy_verify_boards(self) -> None:
        """Verify Board removal cleanup: delete the legacy pinned board thread
        in each forum, then persist so the stored ids and items drop out of
        state.json (to_dict no longer serializes them). Best-effort: a failed
        delete just leaves an orphaned pinned thread to remove by hand."""
        legacy_boards = False
        for repo_name, proj in self._forum_projects.items():
            if not proj.legacy_verify_thread_id:
                continue
            legacy_boards = True
            try:
                ch = await self._client.fetch_channel(
                    int(proj.legacy_verify_thread_id))
                if isinstance(ch, discord.Thread):
                    await ch.delete()
                    log.info("Deleted legacy verify-board thread for %s",
                             repo_name)
            except discord.NotFound:
                pass
            except Exception:
                log.warning("Could not delete legacy verify-board thread "
                            "for %s", repo_name, exc_info=True)
            proj.legacy_verify_thread_id = None
        if legacy_boards:
            self.save_forum_map()

    async def _migrate_archive_channels(self, guild: discord.Guild) -> None:
        """Migrate old archive text channels into forum threads."""
        for repo_name, proj in self._forum_projects.items():
            if proj.archive_channel_id and proj.archive_thread_id and not proj.archive_migrated:
                async with self._forum_lock:
                    await self._migrate_archive_channel(repo_name, proj, guild)

    async def _ensure_user_posts(self) -> None:
        """Record personal control rooms and archives, creating any missing."""
        cfg = load_access_config()
        for uid, ua in cfg.users.items():
            if not ua.control_room:
                if ua.control_thread_id:
                    await self.retire_user_control_room(uid)
                continue
            if ua.control_thread_id:
                self._user_control_thread_ids.add(ua.control_thread_id)
            elif ua.forum_channel_id:
                try:
                    await self.ensure_user_control_post(uid)
                except Exception:
                    log.debug("Failed to create control room for user %s", uid, exc_info=True)

        for uid, ua in cfg.users.items():
            if ua.forum_channel_id and not ua.archive_thread_id:
                try:
                    await self.ensure_user_archive_thread(uid)
                except Exception:
                    log.debug("Failed to create archive for user %s", uid, exc_info=True)
            elif ua.archive_thread_id:
                self._archive_channel_ids.add(int(ua.archive_thread_id))

    async def _auto_follow_pinned(self) -> None:
        """Auto-follow every pinned thread, batched per forum with a 0.5s
        sleep between batches.

        Discord limits these adds, and a full pass has taken over a minute, so
        nothing may wait for it.
        """
        async def follow_batch(thread_ids, follow) -> None:  # noqa: ANN001
            tasks = []
            for tid in thread_ids:
                if not tid:
                    continue
                ch = await self._fetch_thread(int(tid))
                if ch is not None:
                    tasks.append(follow(ch))
            if tasks:
                await asyncio.gather(*tasks, return_exceptions=True)
                await asyncio.sleep(0.5)

        # Copies: a forum or a guest can be added while this waits on Discord.
        for repo_name, proj in list(self._forum_projects.items()):
            await follow_batch(
                sorted(proj.post_ids),
                lambda ch, r=repo_name: self._auto_follow_thread(ch, r),
            )
        # Re-read: _ensure_user_posts may have just created archives.
        for uid, ua in list(load_access_config().users.items()):
            await follow_batch(
                (ua.control_thread_id if ua.control_room else None, ua.archive_thread_id),
                lambda ch, u=uid: self._auto_follow_user_thread(ch, u),
            )

    # --- Forum pins ---

    async def reconcile_forum_pins(self) -> None:
        """Make the Control Room the one pinned post in every forum.

        A forum channel has a single pin slot. The archive and monitor posts
        used to pin themselves right after creation, racing the control room
        for that slot — whichever landed last won, and nothing ever
        re-checked. This unpins everything else first, then pins the control
        room, so the outcome is the same whether Discord replaces an existing
        pin or rejects the second one.

        An already-correct forum issues no edits, so this is cheap to run on
        every startup.
        """
        for forum, control_id, tracked_ids in self._pin_scopes():
            try:
                await self._reconcile_forum_pin(forum, control_id, tracked_ids)
            except Exception:
                log.warning("Pin reconcile failed for forum %s", forum.id, exc_info=True)

    def _pin_scopes(self) -> list[tuple[discord.ForumChannel, int | None, set[int]]]:
        """(forum, control thread id, other bot-owned thread ids) per forum."""
        scopes: list[tuple[discord.ForumChannel, int | None, set[int]]] = []

        # One unparseable id must not cost the whole sweep — this runs as a
        # fire-and-forget task, where a raised ValueError just disappears.
        for proj in list(self._forum_projects.values()):
            # A hidden repo's forum is parked out of sight; repairing its pin
            # slot is API calls spent on a sidebar nobody is looking at.
            if self._store.is_repo_dormant(proj.repo_name):
                continue
            try:
                self._add_pin_scope(
                    scopes, proj.forum_channel_id, proj.control_thread_id,
                    (proj.archive_thread_id, proj.monitor_thread_id,
                     proj.legacy_verify_thread_id),
                )
            except Exception:
                log.debug("Skipping pin scope for repo %s", proj.repo_name, exc_info=True)

        try:
            cfg = load_access_config()
        except Exception:
            log.debug("Could not load access config for pin reconcile", exc_info=True)
            return scopes
        for ua in cfg.users.values():
            try:
                self._add_pin_scope(
                    scopes, ua.forum_channel_id,
                    ua.control_thread_id if ua.control_room else None,
                    (ua.archive_thread_id,),
                )
            except Exception:
                log.debug("Skipping pin scope for user forum", exc_info=True)

        return scopes

    def _add_pin_scope(
        self,
        scopes: list[tuple[discord.ForumChannel, int | None, set[int]]],
        forum_id: str | None,
        control_id: str | None,
        other_ids: tuple[str | None, ...],
    ) -> None:
        """Resolve one forum's ids and append its scope, if it is a live forum."""
        if not forum_id:
            return
        forum = self._client.get_channel(int(forum_id))
        if not isinstance(forum, discord.ForumChannel):
            return
        scopes.append((
            forum,
            int(control_id) if control_id else None,
            {int(t) for t in other_ids if t},
        ))

    async def _reconcile_forum_pin(
        self,
        forum: discord.ForumChannel,
        control_id: int | None,
        tracked_ids: set[int],
    ) -> None:
        """Unpin every post in *forum* except the control room, then pin it."""
        candidates: dict[int, discord.Thread] = {
            t.id: t for t in forum.threads if isinstance(t, discord.Thread)
        }
        wanted = set(tracked_ids)
        if control_id:
            wanted.add(control_id)
        for tid in wanted - set(candidates):
            th = await self._fetch_thread(tid)
            if th is not None:
                candidates[th.id] = th

        changed = False
        for th in list(candidates.values()):
            if th.id == control_id or not th.flags.pinned:
                continue
            try:
                await self._set_thread_pin(th, False)
                changed = True
                log.info("Unpinned %r (%s) in forum %s — Control Room owns the pin",
                         th.name, th.id, forum.name)
            except Exception:
                log.warning("Could not unpin %r in forum %s",
                            th.name, forum.name, exc_info=True)

        control = candidates.get(control_id) if control_id else None
        if control is not None and not control.flags.pinned:
            try:
                await self._set_thread_pin(control, True)
                changed = True
                log.info("Pinned Control Room %s in forum %s", control.id, forum.name)
            except Exception:
                log.warning("Could not pin Control Room in forum %s",
                            forum.name, exc_info=True)

        if changed:
            # Channel edits are rate-limited — pace the repaired forums.
            await asyncio.sleep(0.5)

    async def _set_thread_pin(self, thread: discord.Thread, pinned: bool) -> None:
        """Pin or unpin a forum post, waking it first if it fell asleep.

        Discord rejects every field but `archived` on an archived thread
        (error 50083), so a post that auto-archived has to be woken in its own
        request before its pin state can change. That applies to *unpinning*
        too: a sleeping post that still holds the slot would otherwise keep it
        forever and the control room could never take it. Waking it is the
        lesser evil — Discord will auto-archive it again.
        """
        if thread.archived:
            thread = await thread.edit(archived=False)
        await thread.edit(pinned=pinned)

    async def _fetch_thread(self, thread_id: int) -> discord.Thread | None:
        """Resolve a thread id from cache, falling back to a REST fetch."""
        ch = self._client.get_channel(thread_id)
        if ch is None:
            try:
                ch = await self._client.fetch_channel(thread_id)
            except Exception:
                return None
        return ch if isinstance(ch, discord.Thread) else None

    async def _get_or_fetch(self, channel_id: int):
        """A channel from cache, else REST; None when it is gone or hidden.

        Cache first, because discord.py drops an archived thread from its
        cache and only the fetch finds it. Unlike ``_fetch_thread`` a
        transient HTTP error is raised, not read as "gone".
        """
        ch = self._client.get_channel(channel_id)
        if ch:
            return ch
        try:
            return await self._client.fetch_channel(channel_id)
        except (discord.NotFound, discord.Forbidden):
            return None

    # --- Limit message titles ---

    async def repair_limit_titles(self, name_editing: set[str]) -> None:
        """Rename threads whose saved title is a usage limit message.

        The naming call used to take the CLI's error answer for a title. Each
        thread gets its session's own title, without spending a model call on
        it, or goes back to new-session so a later turn can name it. A fixed
        topic stops matching, so this does nothing once they are all done. It
        lives in the bot because the autosave would overwrite a script's edits.
        ``name_editing`` is the bot's guard against racing another rename.
        """
        counts = {"renamed": 0, "kept": 0, "gone": 0, "skipped": 0}
        for proj in list(self._forum_projects.values()):
            for tid, info in list(proj.threads.items()):
                if not is_limit_message_title(info.topic):
                    continue
                try:
                    outcome = await self._repair_limit_title(tid, proj, info, name_editing)
                except Exception:
                    # Left matching, so the next boot has another go.
                    log.warning("Could not repair the title of thread %s", tid, exc_info=True)
                    outcome = "skipped"
                counts[outcome] += 1
                if outcome == "renamed":
                    # Thread name edits are harshly rate-limited.
                    await asyncio.sleep(REPAIR_TITLE_PACE_SECS)
        if counts["renamed"] or counts["kept"] or counts["gone"]:
            self.save_forum_map()
        if any(counts.values()):
            log.info(
                "Limit message titles: %d renamed, %d kept their name, %d thread(s) gone, %d skipped",
                counts["renamed"], counts["kept"], counts["gone"], counts["skipped"],
            )

    async def _repair_limit_title(
        self, tid: str, proj: ForumProject, info: ThreadInfo, name_editing: set[str],
    ) -> str:
        """Fix one thread. Returns "renamed", "kept", "gone" or "skipped"."""
        title = (
            await asyncio.to_thread(read_ai_title, info.session_id)
            if info.session_id else None
        )

        def settle(topic: str) -> None:
            info.topic = owner_marks.of(self._store, tid).name or topic
            info._title_generated = info.topic != "new-session"

        # A thread that is gone can never be renamed, so its saved topic is what
        # has to change, or it costs a fetch on every boot from here on.
        try:
            thread = self._client.get_channel(int(tid)) or await self._client.fetch_channel(int(tid))
        except discord.NotFound:
            settle(title or "new-session")
            return "gone"
        if not isinstance(thread, discord.Thread):
            settle(title or "new-session")
            return "gone"

        is_sleeping, live_name = channels.parse_thread_name(thread.name)
        # Renamed since, by hand or by a repair that died before saving: the name is
        # fine, only the saved title is wrong.
        if not is_limit_message_title(live_name):
            settle(live_name)
            return "kept"

        if tid in name_editing:
            return "skipped"
        name_editing.add(tid)
        try:
            base = channels.build_title_name(title) if title else "new-session"
            new_name = await thread_names.compose(self._store, proj, tid, base, sleeping=is_sleeping)
            thread_names.count_edit(tid)
            try:
                await self._rename_thread_keeping_sleep(thread, new_name)
            except discord.NotFound:
                settle(title or "new-session")
                return "gone"
        finally:
            name_editing.discard(tid)
        settle(title or "new-session")
        return "renamed"

    async def _rename_thread_keeping_sleep(self, thread: discord.Thread, name: str) -> None:
        """Rename a post, leaving it archived if it was.

        Discord rejects a rename on an archived thread (error 50083), so it is
        woken in its own request and goes back to sleep in the rename's.
        """
        if not thread.archived:
            await thread.edit(name=name)
            return
        thread = await thread.edit(archived=False)
        try:
            await thread.edit(name=name, archived=True)
        except discord.NotFound:
            raise
        except BaseException:
            # Do not leave an old post awake in the sidebar over a failed rename,
            # nor over one that was given up on, which is a CancelledError.
            try:
                async with asyncio.timeout(BACK_TO_SLEEP_SECS):
                    await thread.edit(archived=True)
            except Exception:
                log.debug("Could not put thread %s back to sleep", thread.id, exc_info=True)
            raise

    # --- Archive Thread ---

    async def ensure_archive_thread(self, repo_name: str) -> discord.Thread | None:
        """Get or create the archive thread inside a repo's forum."""
        proj = self._forum_projects.get(repo_name)
        if not proj or not proj.forum_channel_id:
            return None

        existing, deleted = await self._existing_archive_thread(proj.archive_thread_id, repo_name)
        if existing:
            return existing
        if deleted:
            proj.archive_thread_id = None

        thread = await self._create_archive_thread(proj.forum_channel_id, repo_name)
        if not thread:
            return None
        proj.archive_thread_id = str(thread.id)
        self.save_forum_map()
        await self._auto_follow_thread(thread, repo_name)
        return thread

    async def ensure_user_archive_thread(self, user_id: str) -> discord.Thread | None:
        """Get or create an archive thread in a user's personal forum."""
        cfg = load_access_config()
        ua = cfg.users.get(user_id)
        if not ua or not ua.forum_channel_id:
            return None

        existing, deleted = await self._existing_archive_thread(
            ua.archive_thread_id, f"user {ua.display_name}",
        )
        if existing:
            return existing
        if deleted:
            ua.archive_thread_id = None
            access_mod.save_access_config(cfg)

        thread = await self._create_archive_thread(ua.forum_channel_id, ua.display_name)
        if not thread:
            return None
        ua.archive_thread_id = str(thread.id)
        access_mod.save_access_config(cfg)
        await self._auto_follow_user_thread(thread, user_id)
        return thread

    async def _existing_archive_thread(
        self, thread_id: str | None, label: str,
    ) -> tuple[discord.Thread | None, bool]:
        """The stored archive thread, woken if asleep, and whether it was deleted.

        Only a NotFound counts as deleted, and the caller then clears the id
        it stored. Either way no thread back means the caller makes a new post.
        """
        if not thread_id:
            return None, False
        try:
            ch = await self._client.fetch_channel(int(thread_id))
            if isinstance(ch, discord.Thread):
                if ch.archived:
                    await ch.edit(archived=False)
                return ch, False
        except discord.NotFound:
            log.info("Archive thread %s for %s was deleted, recreating", thread_id, label)
            self._archive_channel_ids.discard(int(thread_id))
            return None, True
        return None, False

    async def _create_archive_thread(self, forum_channel_id: str, name: str) -> discord.Thread | None:
        """A new archive post in a forum, registered as an archive channel."""
        forum = self._client.get_channel(int(forum_channel_id))
        if not forum or not isinstance(forum, discord.ForumChannel):
            return None
        thread, _ = await channels.create_archive_post(forum, name)
        self._archive_channel_ids.add(thread.id)
        return thread

    async def _migrate_archive_channel(
        self, repo_name: str, proj: ForumProject, guild: discord.Guild,
    ) -> None:
        """Migrate old archive text channel messages into the new forum thread.

        Called under _forum_lock. Copies all messages, deletes old channel on
        success, keeps it on failure.
        """
        old_ch = guild.get_channel(int(proj.archive_channel_id))
        if not old_ch or not isinstance(old_ch, discord.TextChannel):
            # Channel already gone — just mark migrated
            self._archive_channel_ids.discard(int(proj.archive_channel_id))
            proj.archive_channel_id = None
            proj.archive_migrated = True
            self.save_forum_map()
            log.info("Archive channel for %s already deleted, marking migrated",
                     repo_name)
            return

        try:
            archive_thread = await self._client.fetch_channel(int(proj.archive_thread_id))
        except Exception:
            log.warning("Cannot fetch archive thread for %s, skipping migration", repo_name)
            proj.archive_migrated = True
            self.save_forum_map()
            return

        try:
            messages = [m async for m in old_ch.history(limit=None, oldest_first=True)]
            for m in messages:
                if m.content:
                    await archive_thread.send(m.content)
                    await asyncio.sleep(0.5)
            await old_ch.delete(reason="Migrated to forum archive thread")
            self._archive_channel_ids.discard(int(proj.archive_channel_id))
            proj.archive_channel_id = None
            log.info("Migrated %d archive messages for %s, deleted old channel",
                     len(messages), repo_name)
        except Exception:
            log.warning("Archive migration failed for %s, keeping old channel",
                        repo_name, exc_info=True)

        proj.archive_migrated = True
        self.save_forum_map()

    async def post_archive_entry(self, channel_id: str) -> None:
        """Post a session summary + link to the archive thread.

        The summary is chosen by ``pick_archive_summary`` and the line built by
        ``format_archive_entry``; this only finds where it goes and posts it.
        """
        proj_info = self.thread_to_project(channel_id)
        if not proj_info:
            return
        proj, info = proj_info
        if not info.session_id:
            return

        now = fresh_start.current(self._store)
        candidates = [
            i for i in self._store.list_instances()
            if now(i.session_id) == info.session_id and i.summary and not i.nothing_new
        ]
        summary, inst, finalize_info = pick_archive_summary(candidates, info.topic)
        msg = redact_secrets(format_archive_entry(channel_id, summary, inst, finalize_info))

        archive_thread = await self.ensure_archive_thread(proj.repo_name)

        # Collect archive targets: repo archive + personal forum archive if applicable
        targets: list[discord.Thread] = []
        if archive_thread:
            targets.append(archive_thread)

        # Check if thread is in a personal forum — also post to that user's archive
        thread_ch = self._client.get_channel(int(channel_id))
        if thread_ch and isinstance(thread_ch, discord.Thread) and thread_ch.parent:
            user_info = self.is_user_forum(str(thread_ch.parent_id))
            if user_info:
                try:
                    personal_archive = await self.ensure_user_archive_thread(user_info[0])
                    if personal_archive and personal_archive not in targets:
                        targets.append(personal_archive)
                except Exception:
                    log.debug("Failed to get personal archive for user %s", user_info[0], exc_info=True)

        for target in targets:
            try:
                await target.send(msg)
            except discord.HTTPException:
                try:
                    await target.edit(archived=False)
                    await target.send(msg)
                except Exception:
                    log.debug("Failed to post archive entry to thread %s for session %s",
                              target.id, channel_id, exc_info=True)

    async def sync_cli_sessions(self, count: int) -> tuple[list[discord.Thread], list]:
        """Scan CLI sessions and create/populate forum threads.

        Returns (created_threads, populated_channels).
        """
        count = max(1, min(count, 15))
        raw_sessions = await asyncio.to_thread(
            sessions_mod.scan_sessions, count * 3, self._store.list_repos(),
        )
        seen_projects: set[str] = set()
        session_list = []
        for s in raw_sessions:
            proj = s["project"]
            if proj not in seen_projects:
                seen_projects.add(proj)
                session_list.append(s)
            if len(session_list) >= count:
                break

        created: list[discord.Thread] = []
        populated: list = []
        updated_threads: set[str] = set()
        for s in session_list:
            session_id = s["id"]
            repo_name = s.get("project") or "_default"

            existing = self.session_to_thread(session_id)
            if existing:
                tid, info = existing
                if tid in updated_threads:
                    continue
                updated_threads.add(tid)
                ch = await self._get_or_fetch(int(tid))
                if ch and isinstance(ch, (discord.TextChannel, discord.Thread)):
                    await self.populate_thread_history(ch, session_id, tid)
                    populated.append(ch)
                continue

            log.info("Sync creating thread for session %s repo=%s", session_id[:12], repo_name)
            thread = await self.get_or_create_session_thread(
                repo_name, session_id, s["topic"], origin="cli",
            )
            if thread:
                created.append(thread)
                await self.populate_thread_history(thread, session_id, str(thread.id))

        return created, populated

    # --- Control Room ---

    async def _get_repo_branch(self, repo_path: str) -> str | None:
        """Get the current git branch for a repo path (non-blocking)."""
        if not repo_path:
            return None
        try:
            result = await asyncio.to_thread(run_capture, 
                ["git", "rev-parse", "--abbrev-ref", "HEAD"], cwd=repo_path,
            )
            return result.stdout.strip() if result.returncode == 0 else None
        except Exception:
            return None

    async def _has_git_remote(self, repo_path: str) -> bool:
        """Check if the repo has any git remotes configured (cached)."""
        if not repo_path:
            return False
        if repo_path in self._remote_cache:
            return self._remote_cache[repo_path]
        try:
            result = await asyncio.to_thread(run_capture, ["git", "remote"], cwd=repo_path)
            has = result.returncode == 0 and bool(result.stdout.strip())
        except Exception:
            has = False
        self._remote_cache[repo_path] = has
        return has

    async def ensure_control_post(self, repo_name: str) -> None:
        """Ensure a control room post exists in the repo's forum.

        Called after get_or_create_forum() returns, outside the forum lock.
        Idempotent — checks control_thread_id before creating.
        """
        proj = self._forum_projects.get(repo_name)
        if not proj or proj.control_thread_id:
            return

        forum = self._client.get_channel(int(proj.forum_channel_id)) if proj.forum_channel_id else None
        if not forum or not isinstance(forum, discord.ForumChannel):
            return

        repos = self._store.list_repos()
        repo_path = repos.get(repo_name, "")
        branch = await self._get_repo_branch(repo_path)
        has_remote = await self._has_git_remote(repo_path)
        blurb = await repo_desc.refresh_repo_description(
            self._store, repo_name, repo_path,
        )

        thread, msg = await channels.create_repo_control_post(
            forum, repo_name, repo_path, branch, has_remote=has_remote,
            description=blurb,
        )
        proj.control_thread_id = str(thread.id)
        proj.control_message_id = str(msg.id)
        self.save_forum_map()
        await self._auto_follow_thread(thread, repo_name)
        log.info("Created control room for repo %s (thread=%s)", repo_name, thread.id)

    async def ensure_user_control_post(
        self, user_id: str,
        forum: discord.ForumChannel | None = None,
    ) -> None:
        """Ensure a control room post exists in a user's personal forum."""
        cfg = load_access_config()
        ua = cfg.users.get(user_id)
        if not ua or ua.control_thread_id or not ua.control_room:
            return

        if not forum:
            if not ua.forum_channel_id:
                return
            forum = self._client.get_channel(int(ua.forum_channel_id))
        if not forum or not isinstance(forum, discord.ForumChannel):
            return

        repo_names = list(ua.repos.keys())

        thread, msg = await channels.create_user_control_post(
            forum, ua.display_name, repo_names, buttons=ua.buttons,
        )
        ua.control_thread_id = str(thread.id)
        ua.control_message_id = str(msg.id)
        access_mod.save_access_config(cfg)
        self._user_control_thread_ids.add(str(thread.id))
        await self._auto_follow_user_thread(thread, user_id)
        log.info("Created control room for user %s (thread=%s)", ua.display_name, thread.id)

    async def retire_user_control_room(self, user_id: str) -> bool:
        """Delete a user's control room thread and forget its ids.

        For a guest whose entry says ``control_room: false``. A thread that is
        already gone counts as deleted. Any other failure keeps the ids (and
        the skip entry, so nobody chats in it) and the next startup tries
        again; clearing them then would leave the post behind for good.
        Returns True when the user has no control room left.
        """
        cfg = load_access_config()
        ua = cfg.users.get(user_id)
        if not ua:
            return True
        tid = ua.control_thread_id
        if not tid:
            return True
        try:
            thread = await self._client.fetch_channel(int(tid))
            # The id is ours, but never delete anything that is not a thread.
            if isinstance(thread, discord.Thread):
                await thread.delete()
        except discord.NotFound:
            pass
        except Exception:
            self._user_control_thread_ids.add(tid)
            log.warning("Could not delete control room %s for user %s, will retry next startup",
                        tid, ua.display_name, exc_info=True)
            return False
        self._user_control_thread_ids.discard(tid)
        ua.control_thread_id = None
        ua.control_message_id = None
        access_mod.save_access_config(cfg)
        log.info("Deleted control room for user %s (thread=%s): turned off for them",
                 ua.display_name, tid)
        return True

    async def cleanup_all_control_rooms(self) -> None:
        """Delete orphaned messages from all control room threads on startup.

        Runs as a fire-and-forget task — must not block bot readiness.
        Deletes any message that isn't the pinned control embed, plus any
        persisted deploy status message IDs from failed deletions.
        """
        # First, clean up any persisted deploy status msg IDs
        state = self._store.get_platform_state("discord")
        pending_msgs = state.pop("deploy_status_msgs", {})
        if pending_msgs:
            self._store.set_platform_state("discord", state, persist=True)
            for repo_name, msg_id in pending_msgs.items():
                await self._delete_message_safe(repo_name, msg_id)

        # Then purge non-embed messages from each control room thread
        # Snapshot to avoid RuntimeError if dict is mutated during async iteration
        for repo_name, proj in list(self._forum_projects.items()):
            if not proj.control_thread_id or not proj.control_message_id:
                continue
            try:
                await self._cleanup_control_room(
                    proj.control_thread_id, proj.control_message_id,
                )
            except Exception:
                log.debug("Control room cleanup failed for %s", repo_name, exc_info=True)

    async def _cleanup_control_room(self, thread_id: str, embed_msg_id: str) -> None:
        """Delete all messages in a control room thread except the embed."""
        try:
            thread = self._client.get_channel(int(thread_id))
            if not thread:
                thread = await self._client.fetch_channel(int(thread_id))
        except (discord.NotFound, discord.HTTPException):
            return
        if not isinstance(thread, discord.Thread):
            return

        embed_id = int(embed_msg_id)
        deleted = 0
        async for message in thread.history(limit=50):
            if message.id == embed_id:
                continue
            try:
                await message.delete()
                deleted += 1
            except (discord.NotFound, discord.HTTPException):
                pass  # Already gone or too old (>14 days)
            except Exception:
                log.debug("Failed to delete msg %s in control room", message.id, exc_info=True)
        if deleted:
            log.info("Cleaned up %d orphaned messages from control room %s", deleted, thread_id)

    async def _delete_message_safe(self, repo_name: str, msg_id: int) -> None:
        """Best-effort delete a single message by ID from a repo's control room."""
        proj = self._forum_projects.get(repo_name)
        if not proj or not proj.control_thread_id:
            return
        try:
            thread = self._client.get_channel(int(proj.control_thread_id))
            if not thread:
                thread = await self._client.fetch_channel(int(proj.control_thread_id))
            msg = await thread.fetch_message(msg_id)
            await msg.delete()
            log.info("Deleted persisted deploy status msg %s for %s", msg_id, repo_name)
        except (discord.NotFound, discord.HTTPException):
            pass  # Already gone
        except Exception:
            log.debug("Failed to delete persisted msg %s", msg_id, exc_info=True)

    async def refresh_control_room(self, repo_name: str, *,
                                   drain_status: str | None = None,
                                   waiting: list | None = None) -> bool:
        """Update the control room embed for a repo forum.

        ``waiting`` is this repo's "Needs you" items when the caller already
        has them (the refresher computes the list once per pass); None reads
        them fresh. True when the room now shows the current render (edited,
        or already showing it); False when there is no room or the edit failed.
        """
        proj = self._forum_projects.get(repo_name)
        if not proj or not proj.control_thread_id or not proj.control_message_id:
            return False

        def forget() -> None:
            proj.control_thread_id = None
            proj.control_message_id = None
            self.save_forum_map()

        async def render():  # noqa: ANN202
            return await self._render_repo_control(
                proj, repo_name, drain_status=drain_status, waiting=waiting,
            )

        return await self._refresh_control_message(
            repo_name, proj.control_thread_id, proj.control_message_id,
            forget=forget, render=render,
            recreate=lambda: self.ensure_control_post(repo_name),
        )

    async def _render_repo_control(self, proj: ForumProject, repo_name: str, *,
                                   drain_status: str | None,
                                   waiting: list | None = None):  # noqa: ANN202
        """The embed and buttons of a repo's Control Room, read fresh."""
        from bot.claude.types import InstanceStatus
        from bot.engine import waiting as waiting_mod

        repo_instances = self._store.list_by_repo(repo_name)
        running = [i for i in repo_instances if i.status == InstanceStatus.RUNNING]
        if waiting is None:
            try:
                idx = waiting_mod.thread_index(self._forum_projects)
                waiting = await asyncio.to_thread(
                    waiting_mod.collect, self._store, idx, repo=repo_name,
                )
            except Exception:
                log.debug("Needs-you read failed for %s", repo_name, exc_info=True)
                waiting = []
        completed = [i for i in repo_instances
                     if i.status == InstanceStatus.COMPLETED and not i.needs_input][:5]

        # Build session->thread map for this repo
        session_to_thread: dict[str, str] = {
            ti.session_id: ti.thread_id
            for ti in proj.threads.values()
            if ti.session_id
        }
        session_to_thread |= {before: session_to_thread[now] for before, now in
                              fresh_start.later_ids(self._store).items() if now in session_to_thread}

        repos = self._store.list_repos()
        repo_path = repos.get(repo_name, "")
        branch = await self._get_repo_branch(repo_path)
        has_remote = await self._has_git_remote(repo_path)
        today_cost = self._store.get_repo_daily_cost(repo_name)
        blurb = await repo_desc.refresh_repo_description(
            self._store, repo_name, repo_path,
        )

        ds = self._store.get_deploy_state(repo_name)
        # Build instance_id -> thread_id map for deploy state session links.
        # pending_sessions stores instance IDs (e.g. "t-523"), but threads
        # are keyed by session_id (UUID). Bridge via instance lookup.
        deploy_thread_ids: dict[str, str] = {}
        if ds and ds.pending_sessions:
            for inst_id in ds.pending_sessions:
                inst = self._store.get_instance(inst_id)
                if inst and inst.session_id and inst.session_id in session_to_thread:
                    deploy_thread_ids[inst_id] = session_to_thread[inst.session_id]
        dc = self._store.get_deploy_config(repo_name)
        embed = channels.build_control_embed(
            repo_name, repo_path, branch,
            running_instances=running,
            waiting_text=waiting_mod.render_room(waiting) if waiting else None,
            waiting_count=len(waiting),
            completed_instances=completed,
            session_to_thread=session_to_thread,
            today_cost=today_cost,
            deploy_state=ds,
            deploy_thread_ids=deploy_thread_ids,
            drain_status=drain_status,
            description=blurb,
        )
        view = channels.build_control_view(
            repo_name,
            active_count=len(running),
            deploy_state=ds,
            deploy_config=dc,
            has_remote=has_remote,
        )
        return embed, view

    async def refresh_user_control_room(self, user_id: str) -> bool:
        """Update the control room embed for a user's personal forum."""
        cfg = load_access_config()
        ua = cfg.users.get(user_id)
        if not ua or not ua.control_room:
            return False
        if not ua.control_thread_id or not ua.control_message_id:
            return False

        def forget() -> None:
            self._user_control_thread_ids.discard(ua.control_thread_id)
            ua.control_thread_id = None
            ua.control_message_id = None
            access_mod.save_access_config(cfg)

        async def render():  # noqa: ANN202
            repo_names = list(ua.repos.keys())
            return (channels.build_user_control_embed(ua.display_name, repo_names),
                    channels.build_user_control_view(repo_names, ua.buttons))

        return await self._refresh_control_message(
            f"user {ua.display_name}", ua.control_thread_id, ua.control_message_id,
            forget=forget, render=render,
            recreate=lambda: self.ensure_user_control_post(user_id),
        )

    async def _refresh_control_message(
        self, label: str, thread_id: str, message_id: str, *,
        forget: Callable[[], None],
        render: Callable[[], Awaitable[tuple[discord.Embed, discord.ui.View | None]]],
        recreate: Callable[[], Awaitable[None]],
    ) -> bool:
        """Redraw one Control Room embed, repo or personal, healing a deleted post.

        Renders first and skips the edit when the result matches what the
        message last showed, so a sweep of unchanged rooms sends nothing.
        A changed render edits through a partial message (one request) when
        the thread is cached, and falls back to fetching the thread when it
        is not. At most ``CONTROL_REFRESH_CONCURRENCY`` rooms redraw at once.

        A deleted thread clears the stored ids (``forget``) and stops; the
        next ensure pass makes a new post. A deleted message clears them too,
        deletes the now-empty thread and makes the new post at once
        (``recreate``). Anything else is logged and swallowed: this runs on
        every instance start and completion and must never raise.
        """
        async with self._control_sem:
            try:
                embed, view = await render()
            except Exception:
                log.debug("Failed to render control room for %s", label, exc_info=True)
                return False
            digest = control_digest(embed, view)
            if self._control_digests.get(message_id) == digest:
                return True
            # Forget the old digest until this edit lands: a failed edit must
            # not leave a digest that makes the next pass skip the retry.
            self._control_digests.pop(message_id, None)
            fast = await self._edit_control_fast(thread_id, message_id, embed, view)
            if fast is None:
                return False  # A real error (a 429, a 5xx): the next refresh retries
            if not fast and not await self._edit_control_slow(
                label, thread_id, message_id, embed, view,
                forget=forget, recreate=recreate,
            ):
                return False
            self._control_digests[message_id] = digest
            return True

    async def _edit_control_fast(
        self, thread_id: str, message_id: str,
        embed: discord.Embed, view: discord.ui.View | None,
    ) -> bool | None:
        """Edit through the cached thread with no fetch.

        True: edited. False: not cached, a legacy name, or NotFound, so the
        slow path should look. None: any other error, logged; nothing more is
        sent this pass, because a fetch on top of a 429 only adds to it.

        Only taken when the thread is cached and already carries the current
        name, so the legacy rename on the slow path still happens once.
        """
        thread = self._client.get_channel(int(thread_id))
        if not isinstance(thread, discord.Thread):
            return False
        if thread.name != channels.CONTROL_ROOM_NAME and thread.name in _LEGACY_CONTROL_ROOM_NAMES:
            return False
        try:
            await thread.get_partial_message(int(message_id)).edit(embed=embed, view=view)
            return True
        except discord.NotFound:
            return False  # The slow path tells a deleted thread from a deleted message
        except discord.HTTPException as e:
            log.warning("Control room edit failed for thread %s (HTTP %s), retrying next refresh",
                        thread_id, getattr(e, "status", "?"))
            return None
        except Exception:
            log.debug("Control room fast edit failed for thread %s", thread_id, exc_info=True)
            return None

    async def _edit_control_slow(
        self, label: str, thread_id: str, message_id: str,
        embed: discord.Embed, view: discord.ui.View | None, *,
        forget: Callable[[], None],
        recreate: Callable[[], Awaitable[None]],
    ) -> bool:
        """Fetch the thread, rename a legacy one, then edit; heals deletions."""
        thread = None
        try:
            try:
                thread = await self._client.fetch_channel(int(thread_id))
            except discord.NotFound:
                thread = None
            if not thread or not isinstance(thread, discord.Thread):
                log.info("Control room thread for %s was deleted, clearing stale IDs", label)
                forget()
                return False
            # Migrate old names to current Control Room name.  The guard on
            # the current name matters: renaming a thread to the name it
            # already has still spends one of Discord's 2-per-10-min rename
            # slots for that thread.
            if thread.name != channels.CONTROL_ROOM_NAME and thread.name in _LEGACY_CONTROL_ROOM_NAMES:
                old_name = thread.name
                try:
                    await thread.edit(name=channels.CONTROL_ROOM_NAME)
                    log.info("Renamed %s -> %s (thread=%s)", old_name, channels.CONTROL_ROOM_NAME, thread.id)
                except Exception:
                    pass
            msg = await thread.fetch_message(int(message_id))
            await msg.edit(embed=embed, view=view)
            return True
        except discord.NotFound:
            log.info("Control room message for %s was deleted, recreating", label)
            forget()
            try:
                if thread and isinstance(thread, discord.Thread):
                    await thread.delete()
            except Exception:
                pass
            try:
                await recreate()
            except Exception:
                log.debug("Failed to recreate control room for %s", label, exc_info=True)
        except Exception:
            log.debug("Failed to refresh control room for %s", label, exc_info=True)
        return False

    # --- Session Callbacks ---

    def set_thread_session(
        self, thread_id: str, session_id: str, repo_name: str | None,
    ) -> RebindResult:
        """Write session_id to ThreadInfo if the offered repo matches the bind.

        State mutation only — the async wrapper in attach_session_callbacks
        handles user-visible messaging on rejection. Returns a RebindResult so
        the caller can decide what to surface.

        Cross-repo rebinds are refused: every legitimate caller has an
        instance with repo_name (verified by enumeration of on_session_resolved
        callsites — only bot.engine.commands._run_query fires it, and that
        path always has inst.repo_name). A None or mismatched repo means
        either a future code path lost context or the runner fell back to the
        wrong cwd; in both cases blocking the rebind preserves the thread's
        session continuity (see thread 1498267960257675334 incident).

        Same-account failover still works: it lands here with the same
        repo_name as the bind, just a new session_id, which counts as ACCEPTED.
        """
        lookup = self.thread_to_project(thread_id)
        if not lookup:
            return RebindResult.UNKNOWN_THREAD
        proj, info = lookup
        if info.session_id == session_id:
            return RebindResult.NOOP_SAME_SESSION
        if not repo_name:
            log.error(
                "Rebind blocked for thread %s: no repo_name supplied "
                "(bound=%s, offered_session=%s)",
                thread_id, proj.repo_name, session_id[:12],
            )
            return RebindResult.REJECTED_NO_REPO
        if repo_name.lower() != proj.repo_name.lower():
            log.error(
                "Rebind blocked for thread %s: cross-repo (bound=%s, "
                "offered_repo=%s, offered_session=%s)",
                thread_id, proj.repo_name, repo_name, session_id[:12],
            )
            return RebindResult.REJECTED_REPO_MISMATCH

        # Accepted — only now do we mutate, invalidate cache, persist.
        if info.session_id:
            log.info(
                "Thread %s session rebind %s -> %s",
                thread_id, info.session_id[:12], session_id[:12],
            )
            # Cached priming digest is stale once we swap to a new session.
            self._prime_cache.pop(thread_id, None)
        else:
            log.info("Session resolved for thread %s -> %s", thread_id, session_id[:12])
        info.session_id = session_id
        self.save_forum_map()
        return RebindResult.ACCEPTED

    def swap_thread_session(self, thread_id: str, inst: Instance, session_id: str) -> bool:
        """The thread goes on in the session ``inst`` started fresh with a summary.

        ``fresh_start.take_over`` decides: only that run, and only in the place of
        the session it was to replace.
        """
        lookup = self.thread_to_project(thread_id)
        if not lookup:
            return False
        _, info = lookup
        if not fresh_start.take_over(self._store, thread_id, inst, session_id, info.session_id, persist=False):
            return False
        self._prime_cache.pop(thread_id, None)
        info.session_id = session_id
        self.save_forum_map()
        return True

    def clear_thread_session(self, thread_id: str) -> str | None:
        """Unbind this thread's CLI session; the next message starts cold.

        The manual twin of the runner's context-overflow recovery, for when
        that recovery is off or its fresh attempt died too.  A thread bound to
        a session the CLI can no longer load has no other way out — every
        message resumes the same dead id — and the only previous escape was to
        abandon the thread and open a new one, losing the Discord history too.

        Returns the session id that was dropped, or None if there was nothing
        bound.  The cached priming digest goes with it: the next turn takes the
        cold path and rebuilds one from the thread's real messages.
        """
        lookup = self.thread_to_project(thread_id)
        if not lookup:
            return None
        _, info = lookup
        fresh_start.forget(self._store, thread_id, persist=True)  # no summary, and no way back to one
        old = info.session_id
        if not old:
            return None
        info.session_id = None
        self.clear_prime_briefing(thread_id)
        self.save_forum_map()
        log.info("Thread %s session unbound (was %s)", thread_id, old[:12])
        return old

    def attach_session_callbacks(self, ctx: RequestContext, thread_info: ThreadInfo, thread_id: str) -> None:
        """Wire up session resolution callbacks on a RequestContext.

        on_session_resolved is async: when set_thread_session returns a
        REJECTED_* result, the wrapper posts a user-visible notice via the
        messenger so the rebind block isn't silent.
        """
        ctx.resolve_session_id = lambda _info=thread_info: _info.session_id or None

        async def _on_resolved(sid: str, repo_name: str | None,
                                _tid: str = thread_id, _ctx: RequestContext = ctx) -> None:
            result = self.set_thread_session(_tid, sid, repo_name)
            if result in (RebindResult.REJECTED_REPO_MISMATCH, RebindResult.REJECTED_NO_REPO):
                lookup = self.thread_to_project(_tid)
                bound = lookup[0].repo_name if lookup else "?"
                offered = repo_name or "<unknown>"
                try:
                    await _ctx.messenger.send_text(
                        _ctx.channel_id,
                        f"Session rebind blocked — this thread is bound to "
                        f"`{bound}` but the new session belongs to `{offered}`. "
                        "Recovery aborted to prevent cross-repo corruption. "
                        "If this looks wrong, check the thread's repo binding "
                        "or report the incident.",
                        silent=True,
                    )
                except Exception:
                    log.exception("Failed to post rebind-blocked notice for %s", _tid)

        ctx.on_session_resolved = _on_resolved
        ctx.on_fresh_session = lambda inst, sid, _tid=thread_id: self.swap_thread_session(_tid, inst, sid)
        # mode="cold" uses the cache (single fire per spawn); mode="resume"
        # bypasses it because the briefing must reflect any new Discord
        # messages that landed since the prior compaction-triggered prime.
        ctx.maybe_prime_briefing = lambda mode="cold", _tid=thread_id: self.build_prime_briefing(
            _tid, mode=mode, use_cache=(mode == "cold"),
        )
        ctx.invalidate_prime = lambda _tid=thread_id: self.clear_prime_briefing(_tid)

    def clear_prime_briefing(self, thread_id: str) -> None:
        """Invalidate the cached briefing for a thread (e.g. after a failed run)."""
        self._prime_cache.pop(thread_id, None)

    async def build_prime_briefing(
        self,
        thread_id: str,
        *,
        mode: str = "cold",
        use_cache: bool = True,
    ) -> str | None:
        """Read recent Discord history, return a brief context summary or None.

        Quoted messages are wrapped in nonced fence delimiters; the nonce is
        scrubbed from quoted content first so user-supplied text cannot
        reproduce the closing marker. Cache lives in-memory only.

        mode="cold": fresh-thread budget (~500 tokens, 3 user / 1 bot).
        mode="resume": post-compaction budget (~12K tokens, 15 user / 8 bot).
        """
        if use_cache:
            cached = self._prime_cache.get(thread_id)
            if cached:
                return cached

        lookup = self.thread_to_project(thread_id)
        if not lookup:
            return None
        _, info = lookup

        # Skip autopilot threads (non-interactive).
        if info.session_id and self._store.get_autopilot_chain(info.session_id):
            return None

        note = ""
        try:
            if goes_later(thread_id):
                raise LookupError("Discord does not have all of it yet")
            msgs = await self._prior_from_discord(thread_id, mode)
        except Exception as exc:
            # Discord can't be asked, and a session without any of it starts blank.
            log.warning("Failed to read thread history for priming %s (%s)", thread_id, type(exc).__name__)
            msgs, note = await self._prior_from_log(thread_id, mode)
            use_cache = False  # the next one may find Discord back
        if msgs is None:
            return None

        # Drop the most recent user message (the one being processed now) and
        # any bot messages that came after it — notably the "Reconstructing
        # context…" status sent moments before this read, but also any idle
        # probes or autopilot pings that may have landed in between.
        if thread_id not in self.current_message_gone:
            for i in range(len(msgs) - 1, -1, -1):
                if msgs[i][0] == "user":
                    msgs = msgs[:i]
                    break

        # Cold: ~500 token budget. Resume: ~12K token budget — the resumed
        # session was compacted so the model lost the actual exchange and
        # needs more verbatim history to reconstruct what the thread is about.
        if mode == "resume":
            user_keep, user_chars = 15, 2000
            bot_keep, bot_chars = 8, 2000
        else:
            user_keep, user_chars = 3, 350
            bot_keep, bot_chars = 1, 200
        last_user = [t for r, t in msgs if r == "user"][-user_keep:]
        last_bot = [t for r, t in msgs if r == "bot"][-bot_keep:]
        if not last_user and not last_bot:
            return None  # degenerate

        # Per-briefing nonce — quoted text cannot reproduce the closing fence
        # because we strip any occurrence of the nonce from quoted content
        # before wrapping. The nonce also appears in the prompt header so
        # the session knows which fences delimit untrusted quoted data.
        nonce = secrets.token_hex(8)
        fence_open = f"<<<PRIOR-{nonce}"
        fence_close = f"PRIOR-{nonce}>>>"

        def _scrub(t: str) -> str:
            return t.replace(nonce, "").replace("PRIOR-", "PRIOR_")

        parts: list[str] = [f"NONCE: {nonce}"]
        if note:
            parts.append(note)
        if info.topic:
            parts.append(
                f"{fence_open} kind=thread_topic\n{_scrub(info.topic[:200])}\n{fence_close}"
            )
        for t in last_user:
            parts.append(
                f"{fence_open} kind=prior_user_msg\n{_scrub(t[:user_chars])}\n{fence_close}"
            )
        for t in last_bot:
            snippet = t[:bot_chars].replace("\n", " ")
            parts.append(
                f"{fence_open} kind=prior_bot_msg\n{_scrub(snippet)}…\n{fence_close}"
            )

        summary = "\n".join(parts)
        if use_cache:
            self._prime_cache[thread_id] = summary
        log.info(
            "Built prime briefing for thread %s mode=%s (%d chars, %d user / %d bot)",
            thread_id, mode, len(summary), len(last_user), len(last_bot),
        )
        return summary

    async def _prior_from_log(self, thread_id: str, mode: str) -> tuple[list[tuple[str, str]] | None, str]:
        """``_prior_from_discord`` out of the bot's own event log, and a sentence
        for the briefing when that may not be all of it."""
        found = await owner_words.last_turns(thread_id, _PRIME_LIMITS[mode == "resume"][0])
        if found is None:
            return None, ""
        msgs: list[tuple[str, str]] = []
        left = _PRIME_LIMITS[mode == "resume"][1]
        for role, text in reversed(found[0]):
            text = await asyncio.to_thread(_scrub_history, without_directives(text))
            if not text or (role == "bot" and text.startswith(mirror.ABOUT)):
                continue
            left -= len(text.encode("utf-8"))
            if left < 0:
                break
            msgs.append((role, text))
        return msgs[::-1], "" if found[1] else PRIME_INCOMPLETE

    async def _prior_from_discord(self, thread_id: str, mode: str) -> list[tuple[str, str]] | None:
        """The newest messages of a thread as (role, text), oldest first. None when
        the thread is gone or not ours to read; raises when Discord can't be asked."""
        ch = await self._get_or_fetch(int(thread_id))
        if ch is None:
            return None
        if not isinstance(ch, discord.Thread):
            return None

        # Bot/webhook role-assignment parity with on_message in bot.py: a test
        # webhook's message is user-shaped (even though m.author.bot is True)
        # only while test mode is armed. Unarmed, on_message ignored it, and
        # quoting it as a prior user message would hand whoever holds the
        # webhook's link the owner's voice in the next session's briefing.
        trust_test_webhooks = webhook_gate.is_armed()
        # The bot posted these for the owner, who sent them from the own app.
        from_app = mirror.sent_from_app(self._store, thread_id)

        def _is_user_msg(m: discord.Message) -> bool:
            if str(m.id) in from_app:
                return True
            if trust_test_webhooks and webhook_gate.is_listed_test_webhook(m.webhook_id):
                return True
            if self._client.user and m.author.id == self._client.user.id:
                return False
            return not m.author.bot

        history_limit, byte_budget = _PRIME_LIMITS[mode == "resume"]
        msgs: list[tuple[str, str]] = []
        at: dict[str, int] = {}  # where each app message sits in ``msgs``
        total_bytes = 0
        try:
            async for m in ch.history(limit=history_limit, oldest_first=False):
                sent = from_app.get(str(m.id))
                text = mirror.words(m.content or "") if sent else (m.content or "").strip()
                if not text:
                    continue
                text = without_directives(text)
                # History can predate the door, or quote a value back. Off the
                # loop, since this runs for every message on the way to a prompt.
                text = await asyncio.to_thread(_scrub_history, text)
                if not text:
                    continue
                role = "user" if _is_user_msg(m) else "bot"
                # What a new session is about is in its first prompt already.
                # Here it would pass for a conversation that got lost.
                if role == "bot" and text.startswith(mirror.ABOUT):
                    continue
                size = len(text.encode("utf-8"))
                if total_bytes + size > byte_budget:
                    break
                total_bytes += size
                if sent in at:
                    # An earlier piece of one long message: the loop runs
                    # backwards, and all of it is one thing they said.
                    msgs[at[sent]] = ("user", f"{text}\n{msgs[at[sent]][1]}")
                    continue
                if sent:
                    at[sent] = len(msgs)
                msgs.append((role, text))
        except discord.DiscordServerError:
            raise
        except discord.HTTPException:
            log.warning("Failed to read thread history for priming %s", thread_id, exc_info=True)
            return None

        msgs.reverse()  # chronological
        return msgs

    def persist_ctx_settings(self, ctx: RequestContext) -> None:
        """Write what the turn changed of its settings back to its thread."""
        lookup = self.thread_to_project(ctx.channel_id)
        if not lookup:
            return
        _, info = lookup
        changed = False
        for name, value in ctx.settings_to_keep().items():
            if value != getattr(info, name):
                setattr(info, name, value)
                changed = True
        if changed:
            self.save_forum_map()

    # --- Thread History ---

    async def populate_thread_history(
        self, channel: discord.TextChannel | discord.Thread, session_id: str,
        thread_id: str,
        *, force: bool = False, cli_label: bool = False,
        messenger: DiscordMessenger | None = None,
    ) -> None:
        """Send messages from a session into a thread/channel."""
        lookup = self.thread_to_project(thread_id)
        prev_count = 0
        if not force and lookup:
            prev_count = lookup[1]._synced_msg_count

        fpath = await asyncio.to_thread(sessions_mod.find_session_file, session_id)
        if not fpath:
            return

        all_messages = await asyncio.to_thread(sessions_mod.read_session_messages, fpath, 9999)
        if not all_messages:
            return

        total = len(all_messages)
        if prev_count == 0:
            to_send = all_messages[-10:]
        elif total > prev_count:
            to_send = all_messages[prev_count:]
        else:
            log.debug("No new messages for thread %s (total=%d, synced=%d)", thread_id, total, prev_count)
            return

        user_label = "**You (CLI)**" if cli_label else "**You**"
        bot_label = "**Claude (CLI)**" if cli_label else "**Claude**"

        log.info("Populating thread %s with %d messages (total=%d, prev=%d)",
                 thread_id, len(to_send), total, prev_count)

        # Use messenger if provided for proper formatting
        if messenger:
            ch_id = str(channel.id)
            # Old turns copied from the session file, not new messages.
            with one_event("history_loaded", ch_id, data={
                    "session_id": session_id, "count": len(to_send)}) as event:
                for msg in to_send:
                    role = user_label if msg["role"] == "user" else bot_label
                    text = msg["text"]
                    if len(text) > 800:
                        text = text[:800] + "\u2026"
                    try:
                        markup = messenger.markdown_to_markup(f"{role}:\n{text}")
                        event.ids.append(await messenger.send_text(ch_id, markup, silent=True))
                    except Exception:
                        try:
                            event.ids.append(await messenger.send_text(
                                ch_id, f"{role}:\n{text[:800]}", silent=True))
                        except Exception:
                            event.ids.append(None)  # the rest did not arrive
                            break
        else:
            # Fallback: send raw via channel.send
            for msg in to_send:
                role = user_label if msg["role"] == "user" else bot_label
                text = msg["text"]
                if len(text) > 800:
                    text = text[:800] + "\u2026"
                try:
                    await channel.send(redact_secrets(f"{role}:\n{text[:1900]}"))
                except Exception:
                    break

        if lookup:
            lookup[1]._synced_msg_count = total
            self.save_forum_map()

    # --- Pending Thread Finalization ---

    async def finalize_pending_thread(
        self, thread_id: str, thread: discord.Thread, prompt: str,
    ) -> None:
        """After first query in a /new thread, update session mapping and rename."""
        lookup = self.thread_to_project(thread_id)
        if lookup:
            _, info = lookup
            if info.session_id:
                info.topic = owner_marks.of(self._store, thread_id).name or prompt
                self.save_forum_map()
            else:
                for inst in self._store.list_instances()[:10]:
                    if inst.session_id and inst.origin_platform == "discord":
                        discord_msg_ids = inst.message_ids.get("discord", [])
                        if discord_msg_ids:
                            try:
                                await thread.fetch_message(int(discord_msg_ids[0]))
                            except (discord.NotFound, discord.HTTPException):
                                continue
                            info.session_id = inst.session_id
                            info.topic = owner_marks.of(self._store, thread_id).name or prompt
                            self.save_forum_map()
                            log.info("Finalized pending thread %s -> session %s (fallback)",
                                     thread_id, inst.session_id)
                            break

    async def update_pending_thread(self, thread_id: str) -> None:
        """After a query completes, update a pending thread's session mapping."""
        lookup = self.thread_to_project(thread_id)
        if not lookup:
            return
        proj, info = lookup
        if info.session_id:
            return

        ch = await self._get_or_fetch(int(thread_id))
        if ch is None:
            return
        if not isinstance(ch, (discord.TextChannel, discord.Thread)):
            return

        for inst in self._store.list_instances()[:10]:
            if inst.session_id and inst.origin_platform == "discord":
                discord_msg_ids = inst.message_ids.get("discord", [])
                if not discord_msg_ids:
                    continue
                try:
                    await ch.fetch_message(int(discord_msg_ids[0]))
                    info.session_id = inst.session_id
                    info.origin = "bot"
                    self.save_forum_map()
                    log.info("Mapped thread %s -> session %s (repo: %s)",
                             thread_id, inst.session_id, proj.repo_name)
                    return
                except (discord.NotFound, discord.HTTPException):
                    continue

    def get_latest_summary(self, thread_id: str) -> str:
        """Get summary from the most recent instance for this thread's session."""
        lookup = self.thread_to_project(thread_id)
        if not lookup:
            return ""
        _, info = lookup
        if not info.session_id:
            return ""
        now = fresh_start.current(self._store)
        for inst in self._store.list_instances()[:10]:
            if now(inst.session_id) == info.session_id and inst.summary:
                return inst.summary
        return ""

    # --- Ref Embed ---

    def build_ref_embed(
        self, proj: ForumProject, info: ThreadInfo,
        msgs: list[dict], target_thread_id: str,
    ) -> discord.Embed:
        """Build a purple embed showing referenced conversation context."""
        topic = info.topic or f"Thread #{target_thread_id[-6:]}"
        embed = discord.Embed(
            title=f"Referenced: {topic[:60]}",
            color=discord.Color(0x9B59B6),
        )
        embed.add_field(name="Repo", value=proj.repo_name, inline=True)
        embed.add_field(name="Thread", value=f"<#{target_thread_id}>", inline=True)

        per_msg = max(150, 4000 // max(len(msgs), 1))
        lines = []
        for m in msgs:
            role = "**You**" if m["role"] == "user" else "**Claude**"
            text = m["text"][:per_msg] + ("..." if len(m["text"]) > per_msg else "")
            lines.append(f"{role}: {text}")
        embed.description = "\n\n".join(lines)[:4096]
        return embed

    @staticmethod
    def build_ref_context(
        proj: ForumProject, info: ThreadInfo,
        msgs: list[dict], target_thread_id: str,
    ) -> str:
        """Build plain-text context string for prompt injection into Claude."""
        topic = info.topic or f"Thread #{target_thread_id[-6:]}"
        lines = [f"--- Referenced conversation from [{proj.repo_name}] \"{topic}\" ---"]
        for m in msgs:
            role = "You" if m["role"] == "user" else "Claude"
            text = _scrub_history(m["text"])[:2000]
            lines.append(f"{role}: {text}")
        lines.append("--- End reference ---")
        return "\n".join(lines)


def _scrub_history(text: str) -> str:
    """A message read back from Discord, safe to put in a prompt."""
    return secret_detect.scrub(vault.strip_literals(text))


def pick_archive_summary(
    candidates: list[Instance], topic: str,
) -> tuple[str, Instance | None, FinalizeInfo | None]:
    """The best summary of a session for its archive entry.

    *candidates* are the session's instances that carry a summary. Returns
    ``(summary, instance, finalize_info)``: the instance supplies the entry's
    status, mode, duration and cost, and is None only when there was nothing
    to choose from. The waterfall:

    1. CHANGELOG entries from a DONE/COMMIT instance's result file
    2. the BUILD instance's summary
    3. the newest instance's summary, preferring one that is not DONE/COMMIT
    4. the thread topic
    """
    from bot.claude.types import InstanceOrigin
    from bot.platform.formatting import parse_finalize_output

    summary = None
    inst = None  # best instance for metadata (status, mode, duration, cost)
    finalize_info = None

    if candidates:
        candidates = sorted(candidates, key=lambda i: i.finished_at or "", reverse=True)

        # Pass 1: CHANGELOG entries from DONE/COMMIT result file
        done_origins = {InstanceOrigin.DONE, InstanceOrigin.COMMIT}
        for c in candidates:
            if c.origin in done_origins and c.result_file:
                try:
                    full_text = Path(c.result_file).read_text(encoding="utf-8")
                    fi = parse_finalize_output(full_text)
                    if fi and fi.changelog_entries:
                        summary = "\n".join(f"- {e}" for e in fi.changelog_entries)
                        finalize_info = fi
                        inst = c
                        break
                except OSError:
                    pass

        # Pass 2: BUILD instance summary
        if not summary:
            for c in candidates:
                if c.origin == InstanceOrigin.BUILD:
                    summary = c.summary
                    inst = c
                    break

        # Pass 3: Most recent instance, preferring non-DONE/COMMIT
        if not summary:
            for c in candidates:
                if c.origin not in done_origins:
                    summary = c.summary
                    inst = c
                    break
            if not summary:
                inst = candidates[0]
                summary = inst.summary

    if not summary:
        summary = topic or "No summary"
    return summary, inst, finalize_info


def format_archive_entry(
    channel_id: str, summary: str, inst: Instance | None,
    finalize_info: FinalizeInfo | None,
) -> str:
    """The archive line for a session: status, mode, extras, summary, link."""
    if inst:
        status_emoji = "\u2705" if inst.status.value == "completed" else "\u274c"
        mode = inst.mode or "explore"
        if len(summary) > 200:
            summary = summary[:197] + "..."

        extras: list[str] = []
        if inst.duration_ms:
            secs = inst.duration_ms / 1000
            extras.append(f"{secs / 60:.0f}m" if secs >= 60 else f"{secs:.0f}s")
        if inst.cost_usd:
            extras.append(f"${inst.cost_usd:.2f}")
        if finalize_info and finalize_info.commit_hash:
            extras.append(f"`{finalize_info.commit_hash}`")
        if finalize_info and finalize_info.version:
            extras.append(finalize_info.version)
        elif inst.branch:
            extras.append(f"`{inst.branch}`")
        extra_str = f" \u2014 {', '.join(extras)}" if extras else ""

        return (
            f"**Session {inst.status.value} {status_emoji}** \u00b7 "
            f"{mode.title()}{extra_str}\n"
            f"{summary}\n"
            f"\U0001f517 <#{channel_id}>"
        )
    return f"**Session closed**\n{summary}\n\U0001f517 <#{channel_id}>"
