"""Characterization harness for the usage-limit gate and its queue.

Pins TODAY's behaviour of the code in ``bot/discord/usage_gate.py`` (a ``ClaudeBot`` mixin)
and the button handler in ``bot/discord/interactions.py`` that holds, queues
and replays work during Anthropic's throttle window.  Written ahead of a
refactor that extracts this into a ``UsageGate`` class, so that any change of
behaviour, rather than of location, fails here.

The gate is off by default since 2026-11-02 (``USAGE_PEAK_GATE_ENABLED``, see
docs/design/usage-pacing.md).  ``main`` switches it on explicitly so the code
stays covered; ``case_shipped_defaults`` pins what the shipped default does,
and also the notifier start in ``bot/discord/startup.py``.

What the gate actually is (read from the code, not assumed)
-----------------------------------------------------------
* It is a TIME WINDOW gate, not a per-account one.  ``is_usage_limit_active()``
  in ``bot/discord/usage_notifier.py`` is true on weekdays 5am-11am PT.  Account
  state (``has_spawnable_account`` and friends) plays no part in it.
* Admission: ``_offer_gate`` returns False (work proceeds) when the gate is
  switched off, when the window is not active, when the channel has a live Run-now bypass, or when the channel
  is not a forum thread.  Otherwise it persists a queue entry, posts a
  Run now / Queue for 11am PT / Cancel prompt and returns True (work held).
* Persistence is a JSON list at ``config.USAGE_QUEUE_FILE`` (NOT the
  StateStore), serialised by ``bot._usage_queue_lock``, written atomically.
* There is no cap on the queue and no dedupe for text prompts.  Callback
  (button) entries are deduped while ``awaiting_choice``.
* Drain: ``_fire_due_entries(now)`` promotes ``awaiting_choice`` entries whose
  ``run_at`` has passed to ``queued`` ("ignoring the prompt = queuing"), then
  releases at most ONE due ``queued`` entry (oldest ``run_at``, then
  ``created_at``, then file order): only when the last release is older than
  ``COOLDOWN_RETRY_STAGGER_SECS`` and ``_runner.usage_slot_free()`` says yes.
  The released entry is popped, its gate message retired and its replay run in
  a task of its own, outside the lock; the rest stay in the file. A queued
  Retry whose original was re-run after it was queued, or whose session
  finished later work, is dropped instead (``stale_retry_reason``).
  Until 2026-12-07 one call popped every due entry
  and awaited each session in turn.

Names this harness calls or patches (retarget these after the extraction)
------------------------------------------------------------------------
Methods called through ``_Bot`` (unbound functions copied off ``ClaudeBot``;
the stub class below lists them, one line each, in ``_REAL``):
  _offer_gate, _offer_usage_limit_choice, _offer_usage_limit_choice_for_callback,
  _read_usage_queue, _write_usage_queue_atomic, _usage_queue_append,
  _usage_queue_update, _usage_queue_remove, _usage_queue_promote_expired,
  _queue_may_release, _usage_queue_in_stagger, _replay_channel_busy,
  _next_release, _usage_queue_has_release, _usage_queue_pop_next,
  _usage_queue_slot_free, _fire_due_entries, _usage_queue_tick_secs,
  _release_usage_entry, _replay_usage_entry, _run_entry, _retire_gate_message,
  _migrate_relative_image_paths, _usage_queue_startup_drain,
  _usage_queue_replay_loop, _replay_to_thread, _replay_callback,
  _after_turn (the post-turn bookkeeping both replays end with), _entry_ctx,
  _replay_chain, _hold_start, _stamp_brake_time (the weekly brake's lane, covered
  by test_usage_brake.py)
Methods replaced on the stub by recorders (the gate's outbound seams):
  _replay_to_thread, _replay_callback (for the drain and Run-now cases),
  _wait_for_ready, _sweep_pending_images (for the startup-drain case),
  get_channel / fetch_channel (Discord lookup)
Bot attributes the gate reads or writes:
  _usage_queue_lock, _usage_gate_bypass, _forums.thread_to_project,
  _usage_queue_last_release, _usage_queue_tasks, _replaying_channels,
  _ready_event, _forums.forum_projects, _runner.is_draining,
  _runner.usage_slot_free, _store.get_instance / list_instances (faked)
Module level in bot.discord.bot:
  prepare_replayed_prompt, refresh_image_retention, unlink_image_paths
Other modules:
  bot.discord.interactions._handle_usage_action, interactions.action_label,
  bot.discord.usage_notifier.is_usage_limit_active / next_window_end_utc
    (PATCHED on the module: the gate imports them lazily from there)
  bot.config.USAGE_QUEUE_FILE (PATCHED to a tempfile)
  bot.engine.commands.on_text / handle_callback (PATCHED, only to observe the
    replay handoff in ``_replay_to_thread`` / ``_replay_callback``)

Not covered here: ``commands.on_text`` consulting ``ctx.offer_usage_limit_choice``
and ``interactions.py`` calling ``_offer_usage_limit_choice_for_callback``
before dispatch (both are callers, not the gate).

Run: python scripts/test_usage_gate.py   (exit 0 on pass)
"""

from __future__ import annotations

import _bootstrap  # noqa: F401  -- relaunches under .venv if deps are missing

import asyncio
import json
import logging
import os
import re
import sys
import tempfile
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

_HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(_HERE))

from bot import config
from bot.discord import attachments
from bot.discord import interactions as interactions_mod
from bot.discord import usage_notifier
from bot.discord import startup as startup_mod
from bot.claude.types import InstanceStatus
from bot.discord.bot import ClaudeBot
from bot.discord.usage_gate import stale_retry_reason
from bot.engine import commands as commands_mod


_failures: list[str] = []


def _check(name: str, cond: bool) -> None:
    print(f"  {'PASS' if cond else 'FAIL'}: {name}")
    if not cond:
        _failures.append(name)


# --------------------------------------------------------------------------
# Fakes
# --------------------------------------------------------------------------

class _Msg:
    def __init__(self, mid: int, content: str, view) -> None:
        self.id = mid
        self.content = content
        self.view = view
        self.edits: list[dict] = []
        self.edit_raises = False

    async def edit(self, **kw) -> None:
        if self.edit_raises:
            raise RuntimeError("message gone")
        self.edits.append(kw)


class _Channel:
    def __init__(self, cid: int) -> None:
        self.id = cid
        self.sent: list[_Msg] = []
        self.send_raises = False
        self.on_send = None  # hook run just before the message is created
        self._next = 9000 + cid

    async def send(self, content=None, view=None) -> _Msg:
        if self.on_send:
            self.on_send()
        if self.send_raises:
            raise RuntimeError("cannot send")
        self._next += 1
        m = _Msg(self._next, content, view)
        self.sent.append(m)
        return m

    async def fetch_message(self, mid: int) -> _Msg:
        for m in self.sent:
            if m.id == mid:
                return m
        raise RuntimeError("unknown message")


class _Forums:
    def __init__(self, threads: set[str]) -> None:
        self.threads = threads
        self.forum_projects = {"Repo": object()}
        self.info = SimpleNamespace(session_id="sess-1", user_id=None, user_ids=set(),
                                    parent_thread_id=None)
        self.proj = SimpleNamespace(repo_name="Repo")
        self.woken: list[str] = []
        self.attached: list[str] = []
        self.persisted: list[object] = []

    def thread_to_project(self, channel_id):
        if channel_id in self.threads:
            return self.proj, self.info
        return None

    async def wake_repo_if_dormant(self, repo, notify_channel_id=None):
        self.woken.append(repo)

    def attach_session_callbacks(self, ctx, info, channel_id):
        self.attached.append(channel_id)

    def persist_ctx_settings(self, ctx):
        self.persisted.append(ctx)


class _Runner:
    """All the queue asks a runner."""

    def __init__(self) -> None:
        self.is_draining = self.is_stopping = False
        self.free: bool | str = True   # "raise" makes the check fail
        self.asked = 0

    def holds(self, by_person: bool = False) -> bool:
        return self.is_draining

    async def usage_slot_free(self, instance=None) -> bool:
        self.asked += 1
        if self.free == "raise":
            raise RuntimeError("no reading")
        return bool(self.free)


def _inst(iid, *, parent_id=None, session_id=None, status=InstanceStatus.FAILED,
          created_at=None, origin="direct"):
    return SimpleNamespace(id=iid, parent_id=parent_id, session_id=session_id,
                           status=status, created_at=created_at, origin=origin)


class _Store:
    """The store reads the stale-retry check makes."""

    def __init__(self, instances=()) -> None:
        self.instances = {i.id: i for i in instances}
        self.chains_stand_at: dict[str, str] = {}  # run id -> session of the chain

    def chain_stopped_at(self, run_id):
        return self.chains_stand_at.get(run_id)

    def get_instance(self, id_or_name):
        return self.instances.get(id_or_name)

    def list_instances(self, all_=False):
        return list(self.instances.values())

    def save(self):
        pass


class _Ctx:
    def __init__(self, channel_id="100", repo_name="Repo", images=None) -> None:
        self.channel_id = channel_id
        self.repo_name = repo_name
        self.user_id = "u1"
        self.user_name = "owner"
        self.is_owner = True
        self.pending_image_paths = list(images or [])
        self.offer_usage_limit_choice = "hook-still-set"
        self.source = None


_REAL = (
    "_offer_gate", "_offer_usage_limit_choice",
    "_offer_usage_limit_choice_for_callback", "_read_usage_queue",
    "_write_usage_queue_atomic", "_usage_queue_append", "_usage_queue_update",
    "_usage_queue_remove", "_usage_queue_promote_expired",
    "_queue_may_release", "_usage_queue_in_stagger", "_replay_channel_busy",
    "_next_release", "_usage_queue_has_release", "_usage_queue_pop_next",
    "_usage_queue_slot_free", "_fire_due_entries", "_usage_queue_tick_secs",
    "_release_usage_entry", "_replay_usage_entry", "_run_entry", "_replay_step", "_retire_gate_message",
    "_migrate_relative_image_paths", "_usage_queue_startup_drain",
    "_usage_queue_replay_loop", "_replay_to_thread", "_thread_guest_id", "_thread_guest_ids", "_thread_family", "_family_has_guest", "_replay_callback",
    "_after_turn", "_entry_ctx", "_replay_chain", "_hold_start", "_stamp_brake_time",
)


class _Bot:
    """Stand-in for ClaudeBot carrying only what the gate touches."""

    _discord_user_id = None

    def __init__(self, threads=("100", "200"), *, keep_queue=False) -> None:
        # Every bot starts with an empty queue file, unless it stands for the
        # same bot after a restart.
        if config.USAGE_QUEUE_FILE.exists() and not keep_queue:
            config.USAGE_QUEUE_FILE.unlink()
        self._usage_queue_lock = asyncio.Lock()
        self._usage_queue_last_release: float | None = None
        self._usage_queue_tasks: set[asyncio.Task] = set()
        self._replaying_channels: dict[asyncio.Task, str] = {}
        self._ready_event = asyncio.Event()
        self._ready_event.set()
        self._runner = _Runner()
        self._store = _Store()
        self._usage_gate_bypass: dict[str, datetime] = {}
        self._forums = _Forums(set(threads))
        self.channels: dict[int, _Channel] = {int(t): _Channel(int(t)) for t in threads}
        self.get_returns_none = False
        self.fetched: list[int] = []
        # Recorders for the outbound seams.
        self.replayed: list[tuple] = []        # ("text", ch, prompt, repo) / ("cb", entry)
        self.replay_raises: set[str] = set()   # qids (or prompts) that raise
        self.lock_free_at_replay: list[bool] = []
        self.events: list[str] = []
        self.ready = True
        self.swept = 0
        self.ctx_calls: list[dict] = []

    # --- Discord lookup seam -------------------------------------------------
    def get_channel(self, cid: int):
        return None if self.get_returns_none else self.channels.get(cid)

    async def fetch_channel(self, cid: int):
        self.fetched.append(cid)
        ch = self.channels.get(cid)
        if ch is None:
            raise RuntimeError("no such channel")
        return ch

    # --- Replay seams (replaced by recorders for drain / Run-now cases) -------
    async def _rec_replay_to_thread(self, channel_id, prompt, repo_name=None, *, source="replay", **_who):
        self.events.append(f"replay:{prompt}")
        self.lock_free_at_replay.append(not self._usage_queue_lock.locked())
        self.replayed.append(("text", channel_id, prompt, repo_name))
        if prompt in self.replay_raises:
            raise RuntimeError("replay boom")
        return True

    async def _rec_replay_callback(self, entry):
        self.events.append(f"replay_cb:{entry.get('action')}")
        self.lock_free_at_replay.append(not self._usage_queue_lock.locked())
        self.replayed.append(("cb", entry))
        if entry.get("qid") in self.replay_raises:
            raise RuntimeError("replay boom")

    async def _wait_for_ready(self, label):
        self.events.append("wait_for_ready")
        while not self.ready:
            await asyncio.sleep(0.01)

    async def _sweep_pending_images(self):
        self.events.append("sweep")
        self.swept += 1

    # --- Pieces used by the real _replay_to_thread / _replay_callback ---------
    def _ctx(self, channel_id, **kw):
        self.ctx_calls.append({"channel_id": channel_id, **kw})
        return _Ctx(channel_id=channel_id)

    def _cancel_sleep(self, channel_id):
        pass

    def _schedule_sleep(self, channel_id):
        pass

    async def _try_apply_tags_after_run(self, channel_id):
        pass

    def use_recorders(self) -> "_Bot":
        self._replay_to_thread = self._rec_replay_to_thread
        self._replay_callback = self._rec_replay_callback
        return self


for _name in _REAL:
    setattr(_Bot, _name, getattr(ClaudeBot, _name))


def _qfile_entries() -> list[dict]:
    try:
        return json.loads(config.USAGE_QUEUE_FILE.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return []


def _write_q(entries: list[dict]) -> None:
    config.USAGE_QUEUE_FILE.write_text(json.dumps(entries), encoding="utf-8")


def _entry(qid, *, status="queued", run_at=None, ch="100", typ="text",
           prompt=None, **extra) -> dict:
    e = {
        "qid": qid, "status": status,
        "run_at": (run_at if run_at is not None
                   else (NOW - timedelta(minutes=1)).isoformat()),
        "channel_id": ch, "message_id": None, "repo_name": "Repo",
        "user_id": "u1", "user_name": "owner",
    }
    if typ is not None:
        e["type"] = typ
    if typ in ("text", None):
        e["prompt"] = prompt if prompt is not None else f"prompt-{qid}"
        e["image_paths"] = []
    else:
        e.update(action="plan", instance_id="inst-1", source_msg_id="m-1")
    e.update(extra)
    return e


async def _settle() -> None:
    for _ in range(20):
        await asyncio.sleep(0)


async def _finish_replays(bot) -> None:
    """Wait out every replay the queue started (recorders return at once)."""
    tasks = list(bot._usage_queue_tasks)
    if tasks:
        await asyncio.wait_for(asyncio.gather(*tasks, return_exceptions=True), 5)
    await _settle()


def _open_stagger(bot) -> None:
    """Make the last release look older than the stagger."""
    bot._usage_queue_last_release = (
        time.monotonic() - config.COOLDOWN_RETRY_STAGGER_SECS - 1
    )


async def _release_all(bot, now=None, limit=50) -> None:
    """Drain everything due, opening the stagger before every pass.

    One pass releases one entry now, so this is what a run of stagger periods
    looks like compressed: the selection, order and handoff cases below are
    about which entries go and how, not about the spacing.
    """
    for _ in range(limit):
        bot._usage_queue_last_release = None
        await bot._fire_due_entries(now or NOW)
        await _finish_replays(bot)
        if bot._usage_queue_last_release is None:
            return


# Anchored to the real clock: the Run Now bypass is compared against
# datetime.now() inside the gate, so a fixed date turned the bypass checks
# into a time bomb the day after it was written.
NOW = datetime.now(timezone.utc).replace(minute=0, second=0, microsecond=0)
WINDOW_END = NOW + timedelta(hours=3)


def _patch_window(active: bool, end: datetime = WINDOW_END):
    usage_notifier.is_usage_limit_active = lambda now_utc=None: active
    usage_notifier.next_window_end_utc = lambda now_utc=None: end


# --------------------------------------------------------------------------
# Cases
# --------------------------------------------------------------------------

def case_window_functions() -> None:
    print("\n== The window the gate keys on (usage_notifier, unpatched) ==")
    act = _REAL_ACTIVE
    end = _REAL_END
    mon = lambda h, m=0: datetime(2026, 10, 12, h, m, tzinfo=timezone.utc)
    _check("Monday 12:00Z (5am PDT) is inside the window", act(mon(12)) is True)
    _check("Monday 17:59Z (10:59am PDT) is inside the window", act(mon(17, 59)) is True)
    _check("Monday 18:00Z (11am PDT) is outside the window", act(mon(18)) is False)
    _check("Monday 11:59Z (4:59am PDT) is outside the window", act(mon(11, 59)) is False)
    sat = datetime(2026, 10, 17, 15, 0, tzinfo=timezone.utc)
    _check("Saturday is never inside the window", act(sat) is False)
    _check("inside the window the end is today's 11am PT", end(mon(15)) == mon(18))
    fri_after = datetime(2026, 10, 16, 20, 0, tzinfo=timezone.utc)
    _check("Friday after 11am PT rolls to Monday 11am PT",
           end(fri_after) == datetime(2026, 10, 19, 18, 0, tzinfo=timezone.utc))


async def case_admission() -> None:
    print("\n== Admission: when work is held or let through ==")
    bot = _Bot()
    ctx = _Ctx("100", images=["/x/a.png"])

    _patch_window(False)
    out = await bot._offer_usage_limit_choice(ctx, "hello")
    _check("window inactive: not handled, work proceeds", out is False)
    _check("window inactive: nothing sent", not bot.channels[100].sent)
    _check("window inactive: nothing persisted", _qfile_entries() == [])

    _patch_window(True)
    out = await bot._offer_usage_limit_choice(_Ctx("555"), "hello")
    _check("active but not a forum thread: not handled", out is False)
    _check("active but not a forum thread: nothing persisted", _qfile_entries() == [])

    out = await bot._offer_usage_limit_choice(ctx, "hello world")
    _check("active in a forum thread: handled (held)", out is True)
    sent = bot.channels[100].sent
    _check("exactly one prompt posted", len(sent) == 1)
    entries = _qfile_entries()
    _check("exactly one entry persisted", len(entries) == 1)
    e = entries[0] if entries else {}
    qid = e.get("qid", "")
    _check("qid is 8 hex chars", re.fullmatch(r"[0-9a-f]{8}", qid) is not None)
    _check("entry starts as awaiting_choice", e.get("status") == "awaiting_choice")
    _check("entry type is text", e.get("type") == "text")
    _check("entry keeps the prompt verbatim", e.get("prompt") == "hello world")
    _check("entry copies the pending image paths", e.get("image_paths") == ["/x/a.png"])
    _check("run_at is the window end", e.get("run_at") == WINDOW_END.isoformat())
    _check("entry carries channel, repo and user",
           (e.get("channel_id"), e.get("repo_name"), e.get("user_id"), e.get("user_name"))
           == ("100", "Repo", "u1", "owner"))
    _check("created_at is a tz-aware timestamp",
           datetime.fromisoformat(e.get("created_at") or "") is not None
           and datetime.fromisoformat(e.get("created_at") or "").tzinfo is not None)
    _check("message_id is back-filled with the posted message id",
           e.get("message_id") == str(sent[0].id))

    print("\n== What the user is told when held ==")
    content = sent[0].content
    ts = int(WINDOW_END.timestamp())
    _check("message names the unlock time as a Discord timestamp",
           f"Usage limits active until <t:{ts}:t>." in content)
    _check("message offers Run now or queue for a text prompt",
           "**this prompt**" in content and "Run now (will be throttled) or queue?" in content)
    items = list(sent[0].view.children)
    _check("three buttons in order Run now / Queue / Cancel",
           [b.label for b in items]
           == ["Run now", "Queue for 11am PT", "Cancel"])
    _check("button custom_ids carry the qid",
           [b.custom_id for b in items]
           == [f"usage_run:{qid}", f"usage_queue:{qid}", f"usage_cancel:{qid}"])
    _check("view has no timeout (survives long waits)", sent[0].view.timeout is None)

    print("\n== No dedupe for text, and no cap ==")
    await bot._offer_usage_limit_choice(ctx, "hello world")
    _check("identical text prompt queues a second entry", len(_qfile_entries()) == 2)
    for i in range(23):
        await bot._offer_usage_limit_choice(ctx, f"p{i}")
    _check("25 entries held with no cap", len(_qfile_entries()) == 25)
    _check("every one got its own prompt message", len(bot.channels[100].sent) == 25)
    _check("qids are unique", len({x["qid"] for x in _qfile_entries()}) == 25)


async def case_persist_before_send() -> None:
    print("\n== Entry is persisted before the prompt is sent ==")
    _patch_window(True)
    bot = _Bot()
    seen: dict = {}

    def hook() -> None:
        ents = _qfile_entries()
        seen["entries"] = ents

    bot.channels[100].on_send = hook
    await bot._offer_usage_limit_choice(_Ctx("100"), "x")
    ents = seen.get("entries", [])
    _check("entry already on disk when send is called", len(ents) == 1)
    _check("... with message_id still None at that moment",
           bool(ents) and ents[0].get("message_id") is None)


async def case_send_failures() -> None:
    print("\n== A failed prompt falls through and leaves no orphan ==")
    _patch_window(True)
    bot = _Bot()
    bot.channels[100].send_raises = True
    out = await bot._offer_usage_limit_choice(_Ctx("100"), "x")
    _check("send failure: not handled, work proceeds", out is False)
    _check("send failure: queue entry removed again", _qfile_entries() == [])

    bot = _Bot()
    bot.get_returns_none = True
    out = await bot._offer_usage_limit_choice(_Ctx("100"), "x")
    _check("cache miss falls back to fetch_channel", bot.fetched == [100])
    _check("cache miss then fetch ok: handled", out is True and len(_qfile_entries()) == 1)

    bot = _Bot(threads=("100", "300"))   # 300 is a thread with no fetchable channel
    bot.get_returns_none = True
    del bot.channels[300]
    out = await bot._offer_usage_limit_choice(_Ctx("300"), "x")
    _check("fetch_channel failure: not handled", out is False)
    _check("fetch_channel failure: queue entry removed", _qfile_entries() == [])


async def case_bypass() -> None:
    print("\n== Per-channel Run-now bypass ==")
    bot = _Bot()
    _patch_window(True)
    bot._usage_gate_bypass["100"] = NOW + timedelta(days=3)   # far future: always live
    out = await bot._offer_usage_limit_choice(_Ctx("100"), "x")
    _check("live bypass: not handled", out is False)
    _check("live bypass: nothing persisted or sent",
           _qfile_entries() == [] and not bot.channels[100].sent)
    _check("live bypass is kept", "100" in bot._usage_gate_bypass)
    out = await bot._offer_usage_limit_choice(_Ctx("200"), "x")
    _check("bypass is per channel: another thread is still gated", out is True)

    bot = _Bot()
    bot._usage_gate_bypass["100"] = datetime(2020, 1, 1, tzinfo=timezone.utc)
    out = await bot._offer_usage_limit_choice(_Ctx("100"), "x")
    _check("expired bypass: gate offered again", out is True)
    _check("expired bypass pruned inline", "100" not in bot._usage_gate_bypass)

    print("\n== Bypass is only consulted while the window is active ==")
    bot = _Bot()
    _patch_window(False)
    bot._usage_gate_bypass["100"] = datetime(2020, 1, 1, tzinfo=timezone.utc)
    out = await bot._offer_usage_limit_choice(_Ctx("100"), "x")
    _check("inactive window: not handled", out is False)
    _check("inactive window: stale bypass is not touched", "100" in bot._usage_gate_bypass)
    _patch_window(True)


async def case_callback_gate() -> None:
    print("\n== Button-callback gating and double-tap dedupe ==")
    _patch_window(True)
    bot = _Bot()
    ctx = _Ctx("100")
    out = await bot._offer_usage_limit_choice_for_callback(ctx, "plan", "inst-1", "msg-7")
    _check("callback in forum thread: handled", out is True)
    e = _qfile_entries()[0]
    _check("callback entry fields",
           (e["type"], e["action"], e["instance_id"], e["source_msg_id"], e["status"])
           == ("callback", "plan", "inst-1", "msg-7", "awaiting_choice"))
    _check("callback entry has no prompt", "prompt" not in e)
    content = bot.channels[100].sent[0].content
    label = interactions_mod.action_label("plan")
    _check("prompt names the action label, not 'this prompt'",
           f"**{label}**" in content and "this prompt" not in content)

    out = await bot._offer_usage_limit_choice_for_callback(ctx, "plan", "inst-1", "msg-8")
    _check("same channel+action+instance while awaiting: handled", out is True)
    _check("... but no second entry", len(_qfile_entries()) == 1)
    _check("... and no second prompt message", len(bot.channels[100].sent) == 1)

    await bot._offer_usage_limit_choice_for_callback(ctx, "plan", "inst-2", None)
    _check("different instance: new entry", len(_qfile_entries()) == 2)
    await bot._offer_usage_limit_choice_for_callback(ctx, "build", "inst-1", None)
    _check("different action: new entry", len(_qfile_entries()) == 3)
    await bot._offer_usage_limit_choice_for_callback(_Ctx("200"), "plan", "inst-1", None)
    _check("different channel: new entry", len(_qfile_entries()) == 4)

    await bot._usage_queue_update(e["qid"], status="queued")
    await bot._offer_usage_limit_choice_for_callback(ctx, "plan", "inst-1", None)
    _check("dedupe only applies to awaiting_choice (queued does not block)",
           len(_qfile_entries()) == 5)

    _patch_window(False)
    out = await bot._offer_usage_limit_choice_for_callback(ctx, "review_code", "inst-9", None)
    _check("callback with window inactive: not handled", out is False)
    _patch_window(True)
    out = await bot._offer_usage_limit_choice_for_callback(_Ctx("555"), "plan", "i", None)
    _check("callback outside a forum thread: not handled", out is False)


async def case_store_primitives() -> None:
    print("\n== Queue file primitives ==")
    bot = _Bot()
    if config.USAGE_QUEUE_FILE.exists():
        config.USAGE_QUEUE_FILE.unlink()
    _check("missing file reads as empty", bot._read_usage_queue() == [])
    config.USAGE_QUEUE_FILE.write_text("{not json", encoding="utf-8")
    _check("corrupt file reads as empty", bot._read_usage_queue() == [])
    config.USAGE_QUEUE_FILE.write_text('{"a": 1}', encoding="utf-8")
    _check("non-list JSON reads as empty", bot._read_usage_queue() == [])
    await bot._usage_queue_append({"qid": "a"})
    _check("append over an unreadable file starts a fresh list", _qfile_entries() == [{"qid": "a"}])
    await bot._usage_queue_append({"qid": "b"})
    _check("append preserves order", [x["qid"] for x in _qfile_entries()] == ["a", "b"])
    upd = await bot._usage_queue_update("b", status="queued", n=1)
    _check("update returns the merged entry",
           upd == {"qid": "b", "status": "queued", "n": 1})
    _check("update is persisted", _qfile_entries()[1].get("status") == "queued")
    _check("update of unknown qid returns None", await bot._usage_queue_update("zz", x=1) is None)
    removed = await bot._usage_queue_remove("a")
    _check("remove returns the removed entry", removed is not None and removed["qid"] == "a")
    _check("remove persists", [x["qid"] for x in _qfile_entries()] == ["b"])
    _check("remove of unknown qid returns None", await bot._usage_queue_remove("zz") is None)
    _check("atomic write leaves no .tmp file",
           not config.USAGE_QUEUE_FILE.with_suffix(".json.tmp").exists())
    _check("lock is released after every primitive", not bot._usage_queue_lock.locked())


async def case_drain() -> None:
    print("\n== Drain: promotion, selection and order ==")
    bot = _Bot().use_recorders()
    past = (NOW - timedelta(minutes=5)).isoformat()
    future = (NOW + timedelta(minutes=5)).isoformat()
    _write_q([
        _entry("q1", status="queued", run_at=past, prompt="first"),
        _entry("q2", status="awaiting_choice", run_at=past, prompt="ignored-prompt"),
        _entry("q3", status="queued", run_at=future, prompt="not-yet"),
        _entry("q4", status="awaiting_choice", run_at=future, prompt="still-asking"),
        _entry("q5", status="queued", run_at=past, typ="callback"),
        _entry("q6", status="queued", run_at=past, typ=None, prompt="legacy-no-type"),
        _entry("q7", status="queued", run_at=NOW.isoformat(), prompt="exactly-now"),
        _entry("q8", status="queued", run_at=None, prompt="x"),
    ])
    # entry with no run_at at all, and one with garbage
    ents = _qfile_entries()
    del ents[-1]["run_at"]
    ents.append(_entry("q9", status="queued", run_at="not-a-date", prompt="garbage-date"))
    ents.append(_entry("q10", status="weird", run_at=past, prompt="odd-status"))
    _write_q(ents)

    await _release_all(bot)
    texts = [r[2] for r in bot.replayed if r[0] == "text"]
    _check("replay order: oldest run_at first, then file order, text and callback interleaved",
           bot.events == ["replay:first", "replay:ignored-prompt", "replay_cb:plan",
                          "replay:legacy-no-type", "replay:exactly-now"])
    _check("awaiting_choice past run_at is promoted and fired (ignoring = queuing)",
           "ignored-prompt" in texts)
    _check("run_at == now is due", "exactly-now" in texts)
    _check("entry without type is replayed as text", "legacy-no-type" in texts)
    _check("future queued and future awaiting_choice are not fired",
           "not-yet" not in texts and "still-asking" not in texts)
    left = {x["qid"]: x for x in _qfile_entries()}
    _check("fired entries are popped from the file",
           not any(q in left for q in ("q1", "q2", "q5", "q6", "q7")))
    _check("future queued entry is kept untouched",
           left.get("q3", {}).get("status") == "queued")
    _check("future awaiting_choice entry is kept untouched",
           left.get("q4", {}).get("status") == "awaiting_choice")
    _check("entries with a missing or unparseable run_at are never fired",
           "q8" in left and "q9" in left)
    _check("unknown status is never fired or removed", "q10" in left)
    _check("replays run outside the queue lock", all(bot.lock_free_at_replay))
    cb = [r[1] for r in bot.replayed if r[0] == "cb"][0]
    _check("callback replay receives the whole popped entry",
           cb["qid"] == "q5" and cb["instance_id"] == "inst-1")
    txt = [r for r in bot.replayed if r[2:3] == ("first",)][0]
    _check("text replay gets channel and repo_name",
           txt[1] == "100" and txt[3] == "Repo")

    bot.replayed.clear()
    await _release_all(bot)
    _check("a second pass has nothing left to fire", bot.replayed == [])

    print("\n== Drain: no dedupe, naive timestamps, empty file ==")
    bot = _Bot().use_recorders()
    _write_q([_entry("a", prompt="same"), _entry("b", prompt="same")])
    await _release_all(bot)
    _check("two identical queued prompts are both replayed (no dedupe)",
           [r[2] for r in bot.replayed] == ["same", "same"])
    bot = _Bot().use_recorders()
    naive = (NOW - timedelta(minutes=1)).replace(tzinfo=None).isoformat()
    _write_q([_entry("n", run_at=naive, prompt="naive")])
    await _release_all(bot)
    _check("a naive run_at is read as UTC", [r[2] for r in bot.replayed] == ["naive"])
    config.USAGE_QUEUE_FILE.unlink()
    await bot._fire_due_entries(NOW)
    _check("missing queue file is a quiet no-op", True)

    print("\n== Drain: gate message retired, failures isolated ==")
    bot = _Bot().use_recorders()
    ch = bot.channels[100]
    old = await ch.send(content="gate", view=object())
    _write_q([
        _entry("m1", prompt="with-msg", message_id=str(old.id)),
        _entry("m2", prompt="boom"),
        _entry("m3", prompt="after-boom", message_id="424242"),   # unknown message id
    ])
    bot.replay_raises.add("boom")
    order: list[str] = []
    orig_edit = old.edit

    async def tracking_edit(**kw):
        order.append("retire")
        await orig_edit(**kw)

    old.edit = tracking_edit
    orig_rec = bot._rec_replay_to_thread

    async def tracking_rec(*a, **kw):
        order.append("replay")
        return await orig_rec(*a, **kw)

    bot._replay_to_thread = tracking_rec
    await _release_all(bot)
    _check("gate message edited to 'Window ended ... running now.' with buttons cleared",
           len(old.edits) == 1
           and old.edits[0].get("content", "").startswith("▶ Window ended")
           and old.edits[0].get("content", "").endswith("running now.")
           and old.edits[0].get("view", "missing") is None)
    _check("gate message is retired before its replay starts", order[:2] == ["retire", "replay"])
    _check("an entry whose replay raises does not stop the next",
           [r[2] for r in bot.replayed] == ["with-msg", "boom", "after-boom"])
    _check("an unfetchable gate message is swallowed", True)
    _check("all three popped despite the failure", _qfile_entries() == [])
    ch.sent[0].edit_raises = True
    await bot._retire_gate_message({"message_id": str(old.id), "channel_id": "100"})
    _check("an edit failure on retire is swallowed", True)
    before = len(bot.fetched)
    await bot._retire_gate_message({"message_id": None, "channel_id": "100"})
    await bot._retire_gate_message({"message_id": "1", "channel_id": None})
    _check("retire without message_id or channel_id does nothing",
           len(bot.fetched) == before and len(old.edits) == 1)


async def case_drain_images() -> None:
    print("\n== Drain: uploads are kept alive and stale refs scrubbed ==")
    with tempfile.TemporaryDirectory() as td:
        a, b = Path(td, "a.png"), Path(td, "b.png")
        gone = Path(td, "gone.png")
        a.write_bytes(b"x")
        b.write_bytes(b"x")
        old = time.time() - 10 * 86400
        os.utime(a, (old, old))
        os.utime(b, (old, old))
        bot = _Bot().use_recorders()
        _write_q([
            _entry("i1", prompt=f"see screenshot saved at `{a}` ok", image_paths=[str(a)]),
            _entry("i2", prompt=f"see saved at `{gone}` and `{b}`",
                   image_paths=[str(gone), str(b)]),
        ])
        b_mtime_at_its_replay: list[float] = []
        queued_during_first: list[list[str]] = []
        orig = bot._rec_replay_to_thread

        async def spy(ch, prompt, repo_name=None, *, source="replay", **_who):
            if not queued_during_first:
                queued_during_first.append([e["qid"] for e in _qfile_entries()])
            elif not b_mtime_at_its_replay:
                b_mtime_at_its_replay.append(os.stat(b).st_mtime)
            return await orig(ch, prompt, repo_name, source=source)

        bot._replay_to_thread = spy
        await _release_all(bot)
        _check("existing image prompt passes through untouched",
               bot.replayed[0][2] == f"see screenshot saved at `{a}` ok")
        _check("missing image's 'saved at' clause is stripped, present one kept",
               gone.name not in bot.replayed[1][2] and f"`{b}`" in bot.replayed[1][2])
        _check("an entry not yet released stays in the file, so the reaper spares its uploads",
               queued_during_first == [["i2"]])
        _check("retention clock restarted for an entry's uploads before its own replay",
               bool(b_mtime_at_its_replay)
               and b_mtime_at_its_replay[0] > time.time() - 60)
        _check("uploads are not deleted by the drain", a.exists() and b.exists())

    with tempfile.TemporaryDirectory() as td:
        p = Path(td, "shot.png")
        p.write_bytes(b"x")
        _check("prepare_replayed_prompt is a no-op when all files exist",
               attachments.prepare_replayed_prompt(f"hi at `{p}`", [str(p)]) == f"hi at `{p}`")
        _check("prepare_replayed_prompt with no images returns the prompt as is",
               attachments.prepare_replayed_prompt("hi", []) == "hi")


async def case_staggered_release() -> None:
    print("\n== Release: one entry per pass, staggered, never awaited ==")
    bot = _Bot().use_recorders()
    _write_q([_entry("r1", prompt="one"), _entry("r2", prompt="two"),
              _entry("r3", prompt="three")])
    await bot._fire_due_entries(NOW)
    await _finish_replays(bot)
    _check("three due entries: one call releases exactly one",
           [r[2] for r in bot.replayed] == ["one"])
    _check("the other two stay in the file",
           [e["qid"] for e in _qfile_entries()] == ["r2", "r3"])
    await bot._fire_due_entries(NOW)
    await _finish_replays(bot)
    _check("a second call inside the stagger releases nothing",
           [r[2] for r in bot.replayed] == ["one"] and len(_qfile_entries()) == 2)
    _open_stagger(bot)
    await bot._fire_due_entries(NOW)
    await _finish_replays(bot)
    _check("once the stagger has passed, the next entry goes",
           [r[2] for r in bot.replayed] == ["one", "two"]
           and [e["qid"] for e in _qfile_entries()] == ["r3"])

    print("\n== Release: a session that never ends holds nothing up ==")
    bot = _Bot().use_recorders()
    forever = asyncio.Event()
    started: list[str] = []

    async def blocking(ch, prompt, repo_name=None, *, source="replay", **_who):
        started.append(prompt)
        if prompt == "forever":
            await forever.wait()
        return True

    bot._replay_to_thread = blocking
    _write_q([_entry("f1", prompt="forever"), _entry("f2", prompt="next")])
    try:
        await asyncio.wait_for(bot._fire_due_entries(NOW), 1)
        returned = True
    except asyncio.TimeoutError:
        returned = False
    await _settle()
    _check("the release call returns while its replay is still running",
           returned and started == ["forever"] and len(bot._usage_queue_tasks) == 1)
    _open_stagger(bot)
    try:
        await asyncio.wait_for(bot._fire_due_entries(NOW), 1)
        returned = True
    except asyncio.TimeoutError:
        returned = False
    await _settle()
    _check("the next release goes while the first session still runs",
           returned and started == ["forever", "next"] and _qfile_entries() == [])
    _check("the running replay is held in the task set until it ends",
           len(bot._usage_queue_tasks) == 1)
    forever.set()
    await _finish_replays(bot)
    _check("a finished replay leaves the task set", not bot._usage_queue_tasks)

    print("\n== Release: only while a run slot is free ==")
    bot = _Bot().use_recorders()
    bot._runner.free = False
    _write_q([_entry("s1", prompt="waits")])
    await bot._fire_due_entries(NOW)
    await _finish_replays(bot)
    _check("no free slot: nothing released, entry kept, stagger clock untouched",
           bot.replayed == [] and len(_qfile_entries()) == 1
           and bot._usage_queue_last_release is None)
    bot._runner.free = True
    await bot._fire_due_entries(NOW)
    await _finish_replays(bot)
    _check("a slot frees up: released on the next pass",
           [r[2] for r in bot.replayed] == ["waits"])
    bot = _Bot().use_recorders()
    bot._runner.free = "raise"
    _write_q([_entry("s2", prompt="no-reading")])
    await bot._fire_due_entries(NOW)
    await _finish_replays(bot)
    _check("a slot check that cannot answer releases anyway (no reading is no cap)",
           [r[2] for r in bot.replayed] == ["no-reading"])
    bot = _Bot().use_recorders()
    await bot._fire_due_entries(NOW)
    _check("nothing due: the slot is not even asked", bot._runner.asked == 0)

    print("\n== Release: oldest run_at first, then created_at, then file order ==")
    bot = _Bot().use_recorders()
    t = lambda m: (NOW - timedelta(minutes=m)).isoformat()
    _write_q([
        _entry("o1", prompt="newest", run_at=t(1)),
        _entry("o2", prompt="oldest", run_at=t(10)),
        _entry("o3", prompt="middle-later", run_at=t(5), created_at=t(20)),
        _entry("o4", prompt="middle-earlier", run_at=t(5), created_at=t(30)),
        _entry("o5", prompt="middle-no-created", run_at=t(5)),
    ])
    await _release_all(bot)
    _check("release order follows run_at, created_at, then file order",
           [r[2] for r in bot.replayed]
           == ["oldest", "middle-earlier", "middle-later", "middle-no-created", "newest"])


async def case_stale_retry() -> None:
    print("\n== Release: a queued Retry that already ran is dropped ==")
    t = lambda m: (NOW - timedelta(minutes=m)).isoformat()

    def retry(qid, iid, **extra):
        return _entry(qid, typ="callback", action="retry", instance_id=iid,
                      created_at=t(30), **extra)

    store = _Store([
        _inst("orig-a", session_id="sa", created_at=t(60)),
        _inst("child-a", parent_id="orig-a", session_id="sa", created_at=t(10)),
        _inst("orig-b", session_id="sb", created_at=t(60)),
        _inst("done-b", session_id="sb", status=InstanceStatus.COMPLETED, created_at=t(40)),
        _inst("orig-c", session_id="sc", created_at=t(60)),
        _inst("old-child-c", parent_id="orig-c", session_id="sc", created_at=t(45)),
        _inst("orig-d", session_id="sd", created_at=t(60)),
        _inst("done-before-d", session_id="sd", status=InstanceStatus.COMPLETED,
              created_at=t(70)),
        _inst("orig-e", session_id="se", created_at=t(60)),
        _inst("child-e", parent_id="orig-e", session_id="se", created_at=t(10)),
        _inst("orig-f", session_id="sf", created_at=t(60)),
        _inst("step-f", parent_id="orig-f", session_id="sf-step", created_at=t(10),
              origin="tldr"),
    ])
    _check("re-run after the entry was queued: stale",
           (stale_retry_reason(retry("x", "orig-a"), store) or "").endswith("child-a"))
    _check("completed work in the session after the original: stale",
           (stale_retry_reason(retry("x", "orig-b"), store) or "").endswith("done-b"))
    _check("a re-run from before the entry was queued does not count",
           stale_retry_reason(retry("x", "orig-c"), store) is None)
    _check("completed work from before the original does not count",
           stale_retry_reason(retry("x", "orig-d"), store) is None)
    _check("a missing original is left to 'Instance not found'",
           stale_retry_reason(retry("x", "gone"), store) is None)
    _check("an entry with no created_at counts any re-run",
           stale_retry_reason({**retry("x", "orig-c"), "created_at": None}, store) is not None)
    _check("only Retry is checked: another button on the same instance runs",
           stale_retry_reason(_entry("x", typ="callback", instance_id="orig-e"), store) is None)
    _check("a text entry is never stale", stale_retry_reason(_entry("x"), store) is None)
    _check("a button step spawned off the original is not a re-run",
           stale_retry_reason(retry("x", "orig-f"), store) is None)
    store.chains_stand_at = {"orig-b": "sb"}
    _check("a chain still stands at the original: an answer typed in between does not count",
           stale_retry_reason(retry("x", "orig-b"), store) is None)
    store.chains_stand_at = {}

    bot = _Bot().use_recorders()
    bot._store = store
    _write_q([retry("qa", "orig-a", run_at=t(9)), retry("qb", "orig-b", run_at=t(8)),
              retry("qc", "orig-c", run_at=t(7)), retry("qd", "orig-d", run_at=t(6))])
    await bot._fire_due_entries(NOW)
    await _finish_replays(bot)
    _check("one pass drops the stale ones and releases the first live one",
           [r[1]["qid"] for r in bot.replayed] == ["qc"]
           and [e["qid"] for e in _qfile_entries()] == ["qd"])
    _open_stagger(bot)
    await bot._fire_due_entries(NOW)
    await _finish_replays(bot)
    _check("a retry with no newer run is replayed",
           [r[1]["qid"] for r in bot.replayed] == ["qc", "qd"] and _qfile_entries() == [])

    bot = _Bot().use_recorders()
    bot._store = store
    _write_q([retry("qa", "orig-a"), retry("qe", "orig-e")])
    await bot._fire_due_entries(NOW)
    await _finish_replays(bot)
    _check("all stale: both dropped, nothing replayed, the stagger is not used up",
           bot.replayed == [] and _qfile_entries() == []
           and bot._usage_queue_last_release is None)

    bot = _Bot().use_recorders()
    bot._store = store
    gate = await bot.channels[100].send(content="⏸ Retry queued", view=None)
    _write_q([retry("qm", "orig-a", message_id=str(gate.id))])
    await bot._fire_due_entries(NOW)
    _check("a dropped retry's queue message says it was skipped and why",
           [e.get("content") for e in gate.edits]
           == ["⏭ Retry skipped: it was already re-run as child-a."])

    class _Broken(_Store):
        def list_instances(self, all_=False):
            raise RuntimeError("store unreadable")

    bot = _Bot().use_recorders()
    bot._store = _Broken([_inst("orig-a")])
    _write_q([retry("qx", "orig-a")])
    await bot._fire_due_entries(NOW)
    await _finish_replays(bot)
    _check("a stale check that fails releases the entry",
           [r[1]["qid"] for r in bot.replayed] == ["qx"])


async def case_restart_keeps_queue() -> None:
    print("\n== Restart: entries not yet released survive and go first at boot ==")
    bot = _Bot().use_recorders()
    _write_q([_entry("k1", prompt="first"), _entry("k2", prompt="second"),
              _entry("k3", prompt="third")])
    await bot._usage_queue_startup_drain()
    await _finish_replays(bot)
    _check("the first boot releases one", [r[2] for r in bot.replayed] == ["first"])
    _check("the rest are still on disk when the process dies",
           [e["qid"] for e in _qfile_entries()] == ["k2", "k3"])
    bot = _Bot(keep_queue=True).use_recorders()
    await bot._usage_queue_startup_drain()
    await _finish_replays(bot)
    _check("a fresh process releases the oldest left-over at its startup drain",
           [r[2] for r in bot.replayed] == ["second"]
           and [e["qid"] for e in _qfile_entries()] == ["k3"])


async def case_startup_and_loop() -> None:
    print("\n== Startup drain ==")
    bot = _Bot().use_recorders()
    bot.ready = False
    _write_q([_entry("s1", prompt="boot", run_at="2020-01-01T00:00:00+00:00")])
    drain = asyncio.create_task(bot._usage_queue_startup_drain())
    for _ in range(20):
        await asyncio.sleep(0)
    _check("bot not ready: nothing fired or swept",
           not drain.done() and bot.replayed == [] and bot.swept == 0 and len(_qfile_entries()) == 1)
    bot.ready = True
    await drain
    await _finish_replays(bot)
    _check("ready late: the entry is released after all",
           [r[2] for r in bot.replayed] == ["boot"] and bot.swept == 1 and _qfile_entries() == [])

    bot = _Bot().use_recorders()
    # The drain reads the real clock, so "overdue" has to be unambiguous.
    _write_q([_entry("s1", prompt="boot", run_at="2020-01-01T00:00:00+00:00")])
    await bot._usage_queue_startup_drain()
    _check("the drain returns without awaiting the replay it released",
           bot.events == ["wait_for_ready", "sweep"]
           and bot._usage_queue_last_release is not None)
    await _finish_replays(bot)
    _check("ready: migrate, release the overdue entry, sweep uploads; the replay runs in its task",
           bot.events == ["wait_for_ready", "sweep", "replay:boot"])
    _check("overdue entry fired and popped at boot", _qfile_entries() == [])

    print("\n== Relative image path migration ==")
    with tempfile.TemporaryDirectory() as td:
        cwd = os.getcwd()
        os.chdir(td)
        try:
            absp = str(Path(td, "abs.png"))
            bot = _Bot()
            _write_q([
                _entry("r1", prompt="saved at `rel/x.png` and more",
                       image_paths=["rel/x.png"]),
                _entry("r2", prompt=f"at `{absp}`", image_paths=[absp]),
            ])
            await bot._migrate_relative_image_paths()
            es = {e["qid"]: e for e in _qfile_entries()}
            want = str(Path("rel/x.png").resolve())
            _check("relative path made absolute in image_paths",
                   es["r1"]["image_paths"] == [want])
            _check("relative path rewritten inline in the prompt",
                   es["r1"]["prompt"] == f"saved at `{want}` and more")
            _check("absolute entry untouched", es["r2"]["image_paths"] == [absp])
            snap = _qfile_entries()
            await bot._migrate_relative_image_paths()
            _check("migration is idempotent", _qfile_entries() == snap)
        finally:
            os.chdir(cwd)

    print("\n== Periodic replay loop ==")
    bot = _Bot()
    calls: list[datetime] = []
    delays: list[float] = []

    async def fire(now):
        calls.append(now)
        if len(calls) == 1:
            raise RuntimeError("tick failed")

    bot._fire_due_entries = fire
    real_sleep = asyncio.sleep

    async def fake_sleep(d, *a, **k):
        delays.append(d)
        if len(delays) > 3:
            raise asyncio.CancelledError
        await real_sleep(0)

    asyncio.sleep = fake_sleep
    try:
        try:
            await bot._usage_queue_replay_loop()
        except asyncio.CancelledError:
            pass
    finally:
        asyncio.sleep = real_sleep
    _check("loop sleeps 60s before every pass (never fires on entry)",
           delays[:3] == [60, 60, 60] and len(calls) == 3)
    _check("an exception in one tick does not end the loop", len(calls) >= 2)
    _check("each pass is given a tz-aware 'now'",
           all(c.tzinfo is not None for c in calls))


def _shipped_gate_flag() -> bool:
    """The flag's default as written in config.py, whatever .env says on this machine."""
    src = (Path(__file__).resolve().parents[1] / "bot" / "config.py").read_text(encoding="utf-8")
    match = re.search(r'os\.getenv\(\s*"USAGE_PEAK_GATE_ENABLED",\s*"([^"]*)"', src)
    _check("config.py reads USAGE_PEAK_GATE_ENABLED with a default", match is not None)
    return bool(match) and match.group(1).lower() in ("1", "true", "yes")


class _LogCapture(logging.Handler):
    def __init__(self) -> None:
        super().__init__()
        self.records: list[logging.LogRecord] = []

    def emit(self, record: logging.LogRecord) -> None:
        self.records.append(record)

    def lines(self, level: int) -> list[str]:
        return [r.getMessage() for r in self.records if r.levelno == level]


class _NotifierBot:
    _start_usage_notifier = startup_mod.StartupMixin._start_usage_notifier

    def __init__(self, user_id) -> None:
        self._discord_user_id = user_id


async def case_shipped_defaults() -> None:
    print("\n== Shipped default: the gate does not intercept ==")
    enabled = _shipped_gate_flag()
    _check("the gate ships off", enabled is False)
    saved_flag = config.USAGE_PEAK_GATE_ENABLED
    real_loop = usage_notifier.usage_limit_notifier_loop
    capture = _LogCapture()
    startup_mod.log.addHandler(capture)
    previous_level = startup_mod.log.level
    startup_mod.log.setLevel(logging.INFO)
    config.USAGE_PEAK_GATE_ENABLED = enabled
    started: list = []

    async def fake_loop(bot, user_id):
        started.append(user_id)

    usage_notifier.usage_limit_notifier_loop = fake_loop
    try:
        # Inside the window as far as the gate can tell, in a forum thread.
        _patch_window(True)
        bot = _Bot()
        out = await bot._offer_usage_limit_choice(_Ctx("100", images=["/x/a.png"]), "hello")
        _check("typed prompt inside the window: not intercepted", out is False)
        out = await bot._offer_usage_limit_choice_for_callback(_Ctx("100"), "plan", "i-1", "m-1")
        _check("button click inside the window: not intercepted", out is False)
        _check("nothing sent", not bot.channels[100].sent)
        _check("nothing queued", _qfile_entries() == [])

        print("\n== Shipped default: an old queue entry still drains ==")
        bot = _Bot().use_recorders()
        _write_q([_entry("old", prompt="left-over")])
        await bot._fire_due_entries(NOW)
        await _finish_replays(bot)
        _check("an entry queued before the switch is still replayed",
               [r[2] for r in bot.replayed] == ["left-over"] and _qfile_entries() == [])

        print("\n== Shipped default: the notifier does not start ==")
        for user_id in (42, None):
            capture.records.clear()
            bot = _NotifierBot(user_id)
            bot._start_usage_notifier()
            bot._start_usage_notifier()  # on_ready again, on a reconnect
            await _settle()
            _check(f"user_id={user_id}: no notifier task",
                   not started and getattr(bot, "_usage_notifier_task", None) is None)
            _check(f"user_id={user_id}: no DISCORD_USER_ID warning",
                   not capture.lines(logging.WARNING))
            _check(f"user_id={user_id}: one INFO line saying it was not started",
                   len(capture.lines(logging.INFO)) == 1
                   and "notifier was not started" in capture.lines(logging.INFO)[0])

        print("\n== Switched on: the notifier behaves as it did ==")
        config.USAGE_PEAK_GATE_ENABLED = True
        capture.records.clear()
        bot = _NotifierBot(42)
        bot._start_usage_notifier()
        first = bot._usage_notifier_task
        bot._start_usage_notifier()
        _check("a running notifier is not started twice", bot._usage_notifier_task is first)
        await _settle()
        _check("the notifier starts for the owner", started == [42])
        _check("nothing logged about it being off", not capture.records)
        bot = _NotifierBot(None)
        bot._start_usage_notifier()
        bot._start_usage_notifier()
        warnings = capture.lines(logging.WARNING)
        _check("no owner id: the warning is logged once",
               len(warnings) == 1 and "DISCORD_USER_ID" in warnings[0])

        src = Path(startup_mod.__file__).read_text(encoding="utf-8")
        _check("on_ready still calls the notifier start",
               "self._start_usage_notifier()" in src)
    finally:
        usage_notifier.usage_limit_notifier_loop = real_loop
        startup_mod.log.removeHandler(capture)
        startup_mod.log.setLevel(previous_level)
        config.USAGE_PEAK_GATE_ENABLED = saved_flag
        _patch_window(True)


class _Interaction:
    def __init__(self, msg: _Msg | None) -> None:
        self.message = msg
        self.followups: list[tuple] = []
        self.followup = SimpleNamespace(send=self._send)

    async def _send(self, text, ephemeral=False):
        self.followups.append((text, ephemeral))


async def case_buttons() -> None:
    print("\n== Run now / Queue / Cancel buttons ==")
    _patch_window(True)
    handle = interactions_mod._handle_usage_action

    with tempfile.TemporaryDirectory() as td:
        img = Path(td, "u.png")
        img.write_bytes(b"x")

        # Cancel
        bot = _Bot().use_recorders()
        await bot._offer_usage_limit_choice(_Ctx("100", images=[str(img)]), "p")
        qid = _qfile_entries()[0]["qid"]
        msg = bot.channels[100].sent[0]
        it = _Interaction(msg)
        await handle(bot, it, "usage_cancel", qid)
        _check("cancel: entry removed", _qfile_entries() == [])
        _check("cancel: queued upload deleted (it never ran)", not img.exists())
        _check("cancel: message becomes 'Cancelled.' with buttons cleared",
               msg.edits == [{"content": "Cancelled.", "view": None}])
        it2 = _Interaction(msg)
        await handle(bot, it2, "usage_cancel", qid)
        _check("cancel again: told it was already resolved (ephemeral)",
               it2.followups == [("This prompt was already resolved.", True)])
        _check("cancel again: message not rewritten", len(msg.edits) == 1)

        # Queue (text)
        bot = _Bot().use_recorders()
        await bot._offer_usage_limit_choice(_Ctx("100"), "later")
        qid = _qfile_entries()[0]["qid"]
        msg = bot.channels[100].sent[0]
        it = _Interaction(msg)
        await handle(bot, it, "usage_queue", qid)
        _check("queue: status flips to queued", _qfile_entries()[0]["status"] == "queued")
        ts = int(WINDOW_END.timestamp())
        _check("queue: message says when it will run, buttons cleared",
               len(msg.edits) == 1 and msg.edits[0]["view"] is None
               and msg.edits[0]["content"].startswith("\u23f8 Queued")
               and msg.edits[0]["content"].endswith(f"will run at <t:{ts}:t>."))
        it2 = _Interaction(msg)
        await handle(bot, it2, "usage_queue", "nope")
        _check("queue unknown qid: already resolved",
               it2.followups == [("This prompt was already resolved.", True)])

        # Queue (callback) names the action
        bot = _Bot().use_recorders()
        await bot._offer_usage_limit_choice_for_callback(_Ctx("100"), "plan", "i1", None)
        qid = _qfile_entries()[0]["qid"]
        msg = bot.channels[100].sent[0]
        await handle(bot, _Interaction(msg), "usage_queue", qid)
        label = interactions_mod.action_label("plan")
        _check("queue callback: message names the action",
               msg.edits[0]["content"].startswith(f"⏸ {label} queued"))

        # Run now (text)
        bot = _Bot().use_recorders()
        await bot._offer_usage_limit_choice(
            _Ctx("100", images=[str(Path(td, "r.png"))]), "go now")
        qid = _qfile_entries()[0]["qid"]
        msg = bot.channels[100].sent[0]
        it = _Interaction(msg)
        await handle(bot, it, "usage_run", qid)
        await _settle()
        _check("run now: entry removed", _qfile_entries() == [])
        _check("run now: message becomes 'Running now' with buttons cleared",
               msg.edits[0]["view"] is None and msg.edits[0]["content"].startswith("Running now"))
        _check("run now: prompt replayed with channel and repo_name",
               [(r[1], r[2], r[3]) for r in bot.replayed]
               == [("100", "go now", "Repo")])
        _check("run now: bypass set for that channel until the window end",
               bot._usage_gate_bypass.get("100") == WINDOW_END)
        out = await bot._offer_usage_limit_choice(_Ctx("100"), "next")
        _check("run now: later prompts in the same thread pass the gate", out is False)
        out = await bot._offer_usage_limit_choice(_Ctx("200"), "next")
        _check("run now: other threads are still gated", out is True)
        it2 = _Interaction(msg)
        await handle(bot, it2, "usage_run", qid)
        await _settle()
        _check("run now twice: second click is 'already resolved', no second replay",
               it2.followups == [("This prompt was already resolved.", True)]
               and len(bot.replayed) == 1)

        # Run now (callback)
        bot = _Bot().use_recorders()
        await bot._offer_usage_limit_choice_for_callback(_Ctx("100"), "build", "i1", "s1")
        qid = _qfile_entries()[0]["qid"]
        await handle(bot, _Interaction(bot.channels[100].sent[0]), "usage_run", qid)
        await _settle()
        _check("run now callback: whole entry handed to _replay_callback",
               len(bot.replayed) == 1 and bot.replayed[0][0] == "cb"
               and bot.replayed[0][1]["action"] == "build"
               and bot.replayed[0][1]["instance_id"] == "i1")

        # Run now: replay failure is contained
        bot = _Bot().use_recorders()
        await bot._offer_usage_limit_choice(_Ctx("100"), "explode")
        bot.replay_raises.add("explode")
        qid = _qfile_entries()[0]["qid"]
        await handle(bot, _Interaction(bot.channels[100].sent[0]), "usage_run", qid)
        await _settle()
        _check("run now: a failing replay is contained in its task", len(bot.replayed) == 1)

        # No message on the interaction is tolerated
        bot = _Bot().use_recorders()
        await bot._offer_usage_limit_choice(_Ctx("100"), "nomsg")
        qid = _qfile_entries()[0]["qid"]
        await handle(bot, _Interaction(None), "usage_cancel", qid)
        _check("cancel with no interaction message still removes the entry",
               _qfile_entries() == [])


async def case_replay_handoff() -> None:
    print("\n== Replays bypass the gate ==")
    seen: dict = {}
    real_on_text = commands_mod.on_text
    real_cb = commands_mod.handle_callback

    async def fake_on_text(ctx, prompt):
        seen["hook"] = ctx.offer_usage_limit_choice
        seen["prompt"] = prompt

    async def fake_cb(ctx, action, instance_id, source_msg_id=None):
        seen["cb"] = (action, instance_id, source_msg_id)
        from bot.engine.commands import _get_channel_lock
        seen["locked"] = _get_channel_lock(ctx.channel_id).locked()
        seen["cb_user"] = (ctx.user_id, ctx.user_name)

    commands_mod.on_text = fake_on_text
    commands_mod.handle_callback = fake_cb
    try:
        bot = _Bot()
        ok = await ClaudeBot._replay_to_thread(bot, "100", "do it", repo_name="Repo")
        await _settle()
        _check("text replay returns True", ok is True)
        _check("text replay clears ctx.offer_usage_limit_choice (no re-prompt loop)",
               seen.get("hook") is None and seen.get("prompt") == "do it")
        _check("text replay resumes the thread's session",
               bot.ctx_calls and bot.ctx_calls[0].get("session_id") == "sess-1")
        seen.clear()
        ok = await ClaudeBot._replay_to_thread(bot, "999", "x")
        _check("text replay for an unknown thread returns False and runs nothing",
               ok is False and "prompt" not in seen)

        bot = _Bot()
        entry = {"channel_id": "100", "action": "plan", "instance_id": "inst-1",
                 "source_msg_id": "m-1", "user_id": "u9", "user_name": "who"}
        await ClaudeBot._replay_callback(bot, entry)
        await _settle()
        _check("callback replay dispatches action, instance and source message",
               seen.get("cb") == ("plan", "inst-1", "m-1"))
        _check("callback replay runs under the channel lock", seen.get("locked") is True)
        _check("callback replay restores the clicking user",
               seen.get("cb_user") == ("u9", "who"))
        _check("callback replay context is tagged source=replay",
               bot.ctx_calls[0].get("source") == "replay")
        seen.clear()
        await ClaudeBot._replay_callback(bot, {**entry, "instance_id": None})
        await ClaudeBot._replay_callback(bot, {**entry, "action": None})
        await ClaudeBot._replay_callback(bot, {**entry, "channel_id": "999"})
        _check("incomplete or orphaned callback entries are dropped", "cb" not in seen)
    finally:
        commands_mod.on_text = real_on_text
        commands_mod.handle_callback = real_cb


# --------------------------------------------------------------------------

_REAL_ACTIVE = usage_notifier.is_usage_limit_active
_REAL_END = usage_notifier.next_window_end_utc


async def main() -> int:
    config.USAGE_PEAK_GATE_ENABLED = True  # off by default; these cases exercise it on
    case_window_functions()
    for case in (
        case_admission, case_persist_before_send, case_send_failures,
        case_bypass, case_callback_gate, case_store_primitives, case_drain,
        case_drain_images, case_staggered_release, case_stale_retry,
        case_restart_keeps_queue, case_startup_and_loop, case_buttons,
        case_replay_handoff, case_shipped_defaults,
    ):
        await case()
    print()
    if _failures:
        print(f"FAILED: {len(_failures)} check(s)")
        for f in _failures:
            print(f"  - {f}")
        return 1
    print("All usage gate checks passed.")
    return 0


if __name__ == "__main__":
    _real_file = config.USAGE_QUEUE_FILE
    _tmp = tempfile.TemporaryDirectory(prefix="usage_gate_test_")
    config.USAGE_QUEUE_FILE = Path(_tmp.name) / "usage_queue.json"
    try:
        sys.exit(asyncio.run(main()))
    finally:
        config.USAGE_QUEUE_FILE = _real_file
        usage_notifier.is_usage_limit_active = _REAL_ACTIVE
        usage_notifier.next_window_end_utc = _REAL_END
        _tmp.cleanup()
