"""What a reboot leaves waiting is never lost, and replays side by side.

A message or button press that arrives while the bot drains for a reboot goes into
the usage queue's file as a ``lane: "drain"`` entry, and the usage queue's releaser
starts it after the restart (docs/design/drain-queue.md). Until 2026-12-22 it had a
file of its own that boot read and deleted before the first replay started, and
the replay awaited each whole session in turn: a second restart lost the rest, and
the third of seven messages on 2026-11-16 started ten minutes after the first.

Drives the real methods: the runner's queueing, the boot import, the releaser on
the stub bot of ``scripts/test_usage_gate.py``, the reboot executor in ``app.py``,
and the two callers that queue. Every file is a temp file.

Run: python scripts/test_drain_queue.py   (exit 0 on pass)
"""

from __future__ import annotations

import _bootstrap  # noqa: F401  -- relaunches under .venv if deps are missing

import asyncio
import json
import logging
import shutil
import sys
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import event_log as log_reader  # noqa: E402  -- scripts/event_log.py
import test_usage_gate as gate  # noqa: E402  -- the stub bot, run by its own main only
from bot import app, boot_recovery, config, replay_queue  # noqa: E402
from bot.claude.runner import ClaudeRunner  # noqa: E402
from bot.claude.types import InstanceOrigin, InstanceType  # noqa: E402
from bot.discord import usage_gate  # noqa: E402
from bot.discord.thread_ctx import ThreadContextMixin  # noqa: E402
from bot.engine import commands, pending, query, workflows  # noqa: E402
from bot.engine.cmd_state import _get_channel_lock  # noqa: E402
from bot.platform.base import RequestContext  # noqa: E402
from bot.store import event_log  # noqa: E402

_failures: list[str] = []
_TMP = Path(tempfile.mkdtemp(prefix="drain_queue_test_"))
_LIVE = {k: getattr(config, k) for k in (
    "USAGE_QUEUE_FILE", "DRAIN_QUEUE_FILE", "PENDING_PROMPTS_FILE")}


def check(cond: object, label: str, detail: object = "") -> None:
    print(f"  {'PASS' if cond else 'FAIL'}: {label}")
    if not cond:
        if detail != "":
            print(f"        {detail!r}"[:1200])
        _failures.append(label)


# --- Helpers ---------------------------------------------------------------


class _Clock:
    """Stands in for the ``time`` module inside usage_gate."""

    def __init__(self) -> None:
        self.t = 1000.0

    def monotonic(self) -> float:
        return self.t

    def time(self) -> float:
        return self.t


CLOCK = _Clock()


class _Logs(logging.Handler):
    def __init__(self) -> None:
        super().__init__()
        self.rows: list[tuple[int, str]] = []

    def emit(self, record: logging.LogRecord) -> None:
        self.rows.append((record.levelno, record.getMessage()))

    def has(self, text: str, level: int = 0) -> bool:
        return any(text in m and lv >= level for lv, m in self.rows)


LOGS = _Logs()


def fresh() -> None:
    """Empty data files, as on a first boot."""
    folder = Path(tempfile.mkdtemp(dir=_TMP))
    config.USAGE_QUEUE_FILE = folder / "usage_queue.json"
    config.DRAIN_QUEUE_FILE = folder / "drain_queue.json"
    config.PENDING_PROMPTS_FILE = folder / "pending_prompts.json"
    pending._by_id.clear()
    pending._by_channel.clear()
    LOGS.rows.clear()


def on_disk() -> list[dict]:
    return gate._qfile_entries()


def waiting_prompts() -> list[str]:
    return [e.get("prompt") or e.get("action") for e in on_disk()]


def corrupt_copies() -> list[Path]:
    return sorted(config.USAGE_QUEUE_FILE.parent.glob("*.corrupt-*"))


def text(channel: str, prompt: str, **extra) -> dict:
    return {"channel_id": channel, "platform": "discord", "prompt": prompt, "repo_name": "Repo",
            "user_id": "u1", "user_name": "someone", "is_owner": True, **extra}


def button(channel: str, action: str = "review_code") -> dict:
    return {"channel_id": channel, "platform": "discord", "type": "callback", "action": action,
            "instance_id": "t-0001-abcdef", "user_id": "u1", "user_name": "someone",
            "is_owner": True}


def draining_runner() -> ClaudeRunner:
    runner = ClaudeRunner()
    runner.hold_new_work()
    return runner


class _Bot(gate._Bot):
    """The usage gate's stub bot with real replays, over a session we can hold open."""

    def __init__(self, *threads: str) -> None:
        super().__init__(threads=threads, keep_queue=True)
        self.started: list[str] = []
        self.sources: list[str] = []
        self.ended: list[str] = []
        self.hold: dict[str, asyncio.Event] = {}

    def _ctx(self, channel_id, **kw):
        ctx = super()._ctx(channel_id, **kw)
        ctx.source = kw.get("source")
        ctx.bot = self
        return ctx

    async def turn(self) -> None:
        await self._fire_due_entries(datetime.now(timezone.utc))
        await gate._settle()

    async def later(self, secs: float) -> None:
        CLOCK.t += secs
        await self.turn()


async def _session(ctx, prompt: str) -> None:
    """Stands in for ``commands.on_text``: holds the thread's lock while it runs."""
    async with _get_channel_lock(ctx.channel_id):
        ctx.bot.started.append(prompt)
        ctx.bot.sources.append(ctx.source)
        if prompt in ctx.bot.hold:
            await ctx.bot.hold[prompt].wait()
        ctx.bot.ended.append(prompt)


async def _button_step(ctx, action, instance_id, source_msg_id=None) -> None:
    ctx.bot.started.append(action)


# --- Release ---------------------------------------------------------------


async def case_two_long_sessions() -> None:
    print("\n== Two long sessions run side by side, a stagger apart ==")
    fresh()
    runner = draining_runner()
    check(runner.queue_for_replay(text("11", "long one")) is True, "a saved message returns True")
    runner.queue_for_replay(text("12", "second"))
    bot = _Bot("11", "12")
    bot.hold = {"long one": asyncio.Event(), "second": asyncio.Event()}

    bot._runner.free = False
    await bot.turn()
    check(bot.started == [] and len(on_disk()) == 2, "no free slot: nothing starts, both stay on disk")
    bot._runner.free = True

    await bot.turn()
    check(bot.started == ["long one"], "the first starts at once", bot.started)
    check(waiting_prompts() == ["second"], "only the started one left the file")
    check(LOGS.has("Restart queue: releasing") and LOGS.has("1 more waiting, one every 20s"),
          "the log names the lane, how many wait and the interval", LOGS.rows)
    await bot.later(config.DRAIN_REPLAY_STAGGER_SECS - 1)
    check(bot.started == ["long one"], "the second does not start inside the stagger")
    await bot.later(1)
    check(bot.started == ["long one", "second"] and bot.ended == [],
          "the second starts after it, while the first still runs", (bot.started, bot.ended))
    for e in bot.hold.values():
        e.set()
    await gate._finish_replays(bot)
    check(bot._replaying_channels == {} and on_disk() == [], "nothing is held or queued afterwards")


async def case_second_restart() -> None:
    print("\n== A second restart midway loses nothing ==")
    fresh()
    runner = draining_runner()
    for ch, p in (("21", "a"), ("22", "b"), ("23", "c")):
        runner.queue_for_replay(text(ch, p))
    first = _Bot("21", "22", "23")
    await first.turn()
    check(waiting_prompts() == ["b", "c"], "what was not started is still on disk")

    replay_queue.import_restart_entries()
    second = _Bot("21", "22", "23")
    await second.turn()
    await second.later(config.DRAIN_REPLAY_STAGGER_SECS)
    check(first.started + second.started == ["a", "b", "c"], "the next process runs the rest once",
          (first.started, second.started))


async def case_not_ready() -> None:
    print("\n== Discord not ready at startup, then ready ==")
    fresh()
    draining_runner().queue_for_replay(text("31", "patient"))
    bot = _Bot("31")
    bot.ready = False
    bot._ready_event.clear()
    projects = bot._forums.forum_projects
    saved, config.DRAIN_REPLAY_STAGGER_SECS = config.DRAIN_REPLAY_STAGGER_SECS, 0.01
    try:
        loop = asyncio.create_task(bot._usage_queue_replay_loop())
        await asyncio.sleep(0.05)
        check(bot.started == [] and waiting_prompts() == ["patient"], "not ready: it stays on disk")
        bot._forums.forum_projects = {}
        bot._ready_event.set()
        await asyncio.sleep(0.05)
        check(bot.started == [] and waiting_prompts() == ["patient"],
              "connected but no forum map yet: it stays on disk")
        bot._forums.forum_projects = projects
        await asyncio.sleep(0.1)
        check(bot.started == ["patient"] and on_disk() == [], "ready: the loop starts it", bot.started)
        loop.cancel()
        await asyncio.gather(loop, return_exceptions=True)

        # The way on_ready starts it: the first release, with the real wait, then the loop.
        draining_runner().queue_for_replay(text("31", "late start"))
        bot = _Bot("31")
        bot._wait_for_ready = ThreadContextMixin._wait_for_ready.__get__(bot)
        bot._ready_event.clear()
        first = asyncio.create_task(bot._usage_queue_startup_drain())
        await asyncio.sleep(0.05)
        check(not first.done() and waiting_prompts() == ["late start"],
              "not ready: the first release waits and the entry stays on disk")
        bot._ready_event.set()
        await asyncio.wait_for(first, 5)
        await asyncio.sleep(0.05)
        check(bot.started == ["late start"] and on_disk() == [], "ready: the first release starts it",
              bot.started)
    finally:
        config.DRAIN_REPLAY_STAGGER_SECS = saved


async def case_tick() -> None:
    print("\n== The loop ticks faster only while reboot entries wait ==")
    fresh()
    bot = _Bot("41")
    check(bot._usage_queue_tick_secs() == 60, "empty queue: every minute")
    gate._write_q([gate._entry("u1", ch="41")])
    check(bot._usage_queue_tick_secs() == 60, "usage entries only: every minute")
    draining_runner().queue_for_replay(text("41", "x"))
    check(bot._usage_queue_tick_secs() == config.DRAIN_REPLAY_STAGGER_SECS == 20,
          "a reboot entry: every 20 s")


async def case_same_thread_order() -> None:
    print("\n== One thread's messages keep their order ==")
    fresh()
    runner = draining_runner()
    for ch, p in (("51", "one"), ("51", "two"), ("52", "elsewhere"), ("51", "three")):
        runner.queue_for_replay(text(ch, p))
    gate._write_q([*on_disk(), gate._entry("usage", ch="53", prompt="usage one")])
    bot = _Bot("51", "52", "53")
    bot.hold = {"one": asyncio.Event()}
    await bot.turn()
    await bot.later(20)
    check(bot.started == ["one", "elsewhere"], "another thread is not held up", bot.started)
    await bot.later(20)
    check(bot.started == ["one", "elsewhere"] and waiting_prompts() == ["two", "three", "usage one"],
          "the busy thread's next message waits on disk", (bot.started, waiting_prompts()))
    await bot.later(config.COOLDOWN_RETRY_STAGGER_SECS)
    check(bot.started[-1] == "usage one", "a blocked reboot lane does not block usage entries", bot.started)
    bot.hold["one"].set()
    await gate._settle()
    await bot.later(20)
    await bot.later(20)
    check(bot.started == ["one", "elsewhere", "usage one", "two", "three"],
          "then the rest, in the order they were sent", bot.started)

    fresh()
    draining_runner().queue_for_replay(text("54", "behind a live run"))
    bot = _Bot("54")
    async with _get_channel_lock("54"):
        await bot.turn()
        check(waiting_prompts() == ["behind a live run"], "a thread with a session of its own is busy too")
    await bot.turn()
    check(bot.started == ["behind a live run"], "and is free when that ends")

    # Between release and the thread's lock lies an edit of the card.
    fresh()
    for p in ("first", "next"):
        runner.queue_for_replay(text("55", p))
    bot = _Bot("55")
    gap = asyncio.Event()

    async def slow_retire(entry, content=""):
        await gap.wait()
    bot._retire_gate_message = slow_retire
    await bot.turn()
    await bot.later(20)
    check(not _get_channel_lock("55").locked() and waiting_prompts() == ["next"],
          "a replay that has not reached the lock yet already holds its thread")
    gap.set()
    await gate._settle()


async def case_draining_and_usage_lane() -> None:
    print("\n== Nothing goes during a drain, and usage entries keep 180 s ==")
    fresh()
    draining_runner().queue_for_replay(text("61", "reboot one"))
    gate._write_q([
        gate._entry("u1", ch="62", prompt="usage a", run_at="2026-01-01T00:00:00+00:00"),
        gate._entry("u2", ch="63", prompt="usage b", run_at="2026-01-01T00:00:01+00:00"),
        *on_disk(),
    ])
    bot = _Bot("61", "62", "63")
    bot._runner.is_draining = True
    await bot.turn()
    check(bot.started == [] and len(on_disk()) == 3 and bot._runner.asked == 0,
          "draining: neither lane is released")
    bot._runner.is_draining = False

    async def drain_begins(instance=None) -> bool:
        bot._runner.is_draining = True
        return True
    real, bot._runner.usage_slot_free = bot._runner.usage_slot_free, drain_begins
    await bot.turn()
    check(bot.started == [] and len(on_disk()) == 3, "a drain that begins during the slot check counts")
    bot._runner.usage_slot_free, bot._runner.is_draining = real, False

    await bot.turn()
    check(bot.started == ["reboot one"], "reboot entries go before older usage entries", bot.started)
    await bot.later(config.COOLDOWN_RETRY_STAGGER_SECS - 1)
    check(bot.started == ["reboot one"], "a usage entry waits its own 180 s, on the same clock")
    await bot.later(1)
    check(bot.started[1:] == ["usage a"], "then it goes")
    await bot.later(20)
    check(bot.started[1:] == ["usage a"], "20 s is not enough for the next usage entry")
    await bot.later(config.COOLDOWN_RETRY_STAGGER_SECS - 20)
    check(bot.started[1:] == ["usage a", "usage b"], "180 s is", bot.started)
    check(bot.sources == ["replay"] * 3, "all of them ran as replays", bot.sources)


async def case_cards_and_gone_threads() -> None:
    print("\n== The card of a released message, and a thread that is gone ==")
    fresh()
    bot = _Bot("71")
    card = await bot.channels[71].send("Queued")
    runner = draining_runner()
    runner.queue_for_replay(text("71", "with a card", message_id=str(card.id)))
    runner.queue_for_replay(text("79", "nowhere to go", qid="gone"))
    await bot.turn()
    check(card.edits == [{"content": "▶ Running now.", "view": None}],
          "the card says it runs, not that a usage window ended", card.edits)
    await bot.later(20)
    check(LOGS.has("gone not run: thread 79 is gone", logging.WARNING),
          "a message whose thread is gone is named in the log", LOGS.rows)


# --- Boot ------------------------------------------------------------------


async def case_old_file() -> None:
    print("\n== A queue file from before the upgrade is read ==")
    fresh()
    config.DRAIN_QUEUE_FILE.write_text(json.dumps([
        text("81", "old text"), button("82"), text("81", "old text"), "junk",
    ]), encoding="utf-8")
    result = replay_queue.import_restart_entries()
    entries = on_disk()
    check(result == ([], []) and waiting_prompts() == ["old text", "review_code", "old text"],
          "every entry is imported in file order, a repeated text twice", entries)
    check(all(e["lane"] == "drain" and e["status"] == "queued" and e["run_at"] for e in entries),
          "as reboot entries that are due")
    check(not config.DRAIN_QUEUE_FILE.exists(), "the old file is gone")
    check(LOGS.has("Restart queue: 3 waiting (1 buttons), imported 3 from the old file "
                   "and 0 waiting prompts"), "one line says what was found", LOGS.rows)
    check(replay_queue.drain_callback_channels(entries) == {"82"}
          == replay_queue.waiting_button_channels(),
          "boot recovery sees the thread with the button, and not the ones with text")

    # The set boot recovery gets does not shrink when the releaser takes the entry.
    channels = replay_queue.waiting_button_channels()
    bot = _Bot("81", "82")
    await bot.turn()
    replay_queue.import_restart_entries()
    check(replay_queue.waiting_button_channels() == {"82"},
          "after a second restart the button that did not run is still seen")
    await bot.later(20)
    check(bot.started == ["old text", "review_code"], "text and button both replay", bot.started)
    check(channels == {"82"} and replay_queue.waiting_button_channels() == set(),
          "a set read before the release still names the thread, one read after would not")
    await bot.later(20)
    check(bot.sources == ["replay", "replay"], "an entry without a source replays as replay", bot.sources)

    fresh()
    LOGS.rows.clear()
    replay_queue.import_restart_entries()
    check(not config.USAGE_QUEUE_FILE.exists() and not LOGS.has("Restart queue"),
          "nothing waiting: no line and no file")


def _persist_waiting(*prompts: dict) -> list:
    out = [pending.register(**p) for p in prompts]
    pending._by_id.clear()  # the process that held them is gone
    pending._by_channel.clear()
    return out


def _waiting(channel: str, prompt: str, message_id: str, **extra) -> dict:
    return {"channel_id": channel, "session_id": "s1", "prompt_text": prompt,
            "message_id": message_id, "active_instance_id": "q-1", **extra}


async def case_waiting_prompts() -> None:
    print("\n== Prompts that waited behind a busy thread ==")
    fresh()
    config.DRAIN_QUEUE_FILE.write_text(json.dumps([text("91", "queued first")]), encoding="utf-8")
    typed, step = _persist_waiting(
        _waiting("91", "typed later", "501", source="user_message", user_id="u7", is_owner=False),
        _waiting("92", "", "502", callback_action="build", callback_instance_id="t-1"),
    )
    old_bytes = config.DRAIN_QUEUE_FILE.read_bytes()
    pending_bytes = config.PENDING_PROMPTS_FILE.read_bytes()
    result = replay_queue.import_restart_entries()
    check(waiting_prompts() == ["queued first", "typed later"],
          "a waiting message comes after what the thread had already queued", on_disk())
    kept = on_disk()[1]
    check((kept["user_id"], kept["is_owner"], kept["source"], kept["message_id"])
          == ("u7", False, "user_message", "501"), "it keeps who sent it, and its card", kept)
    check([p.id for p in result.imported] == [typed.id] and [p.id for p in result.leftovers] == [step.id],
          "a waiting button press is handed back, not imported")
    check(replay_queue.waiting_button_channels() == set(), "so it does not make boot recovery skip a chain")
    check(not config.PENDING_PROMPTS_FILE.exists(), "the waiting file is cleared")

    # A crash between writing the queue and removing the sources.
    config.DRAIN_QUEUE_FILE.write_bytes(old_bytes)
    config.PENDING_PROMPTS_FILE.write_bytes(pending_bytes)
    replay_queue.import_restart_entries()
    check(waiting_prompts() == ["queued first", "typed later"], "importing the same files again adds nothing")

    edits: list[tuple] = []

    class _Messenger:
        async def edit_text(self, channel_id, message_id, content, buttons=None):
            edits.append((message_id, content, buttons))

    async def ready(_label):
        return None
    fake = SimpleNamespace(messenger=_Messenger(), _wait_for_ready=ready)
    await boot_recovery.restore_pending_prompts(fake, result.imported, result.leftovers)
    check(sorted(edits) == [
        ("501", "Kept through the restart. Will run shortly.", None),
        ("502", "Lost on restart. Please tap the button again.", None),
    ], "each card says what became of its message", edits)
    edits.clear()
    replay_queue.write_queue([])
    await boot_recovery.restore_pending_prompts(fake, result.imported, [])
    check(edits == [], "a message already released keeps its running card")

    connected = asyncio.Event()

    async def slow(_label):
        await connected.wait()
    fake._wait_for_ready = slow
    telling = asyncio.create_task(boot_recovery.restore_pending_prompts(fake, [], result.leftovers))
    await asyncio.sleep(0.01)
    check(edits == [], "no card is edited while Discord is not ready", edits)
    connected.set()
    await telling
    check([e[0] for e in edits] == ["502"], "a slow Discord connection still gets the lost card told", edits)


async def case_tapped_label() -> None:
    print("\n== A replayed label is not a repo command ==")
    from bot.engine import query
    asked: dict[str, bool] = {}
    real = query._run_query

    async def record(ctx, _prompt, *, fast_repo_commands=False):
        asked[ctx.source] = fast_repo_commands
    query._run_query = record
    try:
        for source in ("user_message", "choice_tap", replay_queue.replay_source(
                {"lane": "drain", "source": "choice_tap"})):
            await query.on_text(SimpleNamespace(
                source=source, has_note=False, channel_id="93", reset_spawn_wave_count=None,
                offer_usage_limit_choice=None, inbound_logged=True, user_id="1", user_name="q",
                cut_off_id=None, cut_off_told=False,
                store=SimpleNamespace(get_pending_merge_by_channel=lambda _c: None),
            ), "Create repo foo")
    finally:
        query._run_query = real
    check(asked == {"user_message": True, "choice_tap": False, "replay": False},
          "only typed text takes the repo-command shortcut", asked)


async def case_write_order() -> None:
    print("\n== The queue is written before the old files go ==")
    fresh()
    config.DRAIN_QUEUE_FILE.write_text(json.dumps([text("95", "keep me")]), encoding="utf-8")
    typed = _persist_waiting(_waiting("96", "and me", "601"))
    real = replay_queue.atomic_write_json

    def full_disk(*_a, **_kw):
        raise OSError("disk full")
    replay_queue.atomic_write_json = full_disk
    try:
        result = replay_queue.import_restart_entries()
    finally:
        replay_queue.atomic_write_json = real
    check(config.DRAIN_QUEUE_FILE.exists(), "a failed write leaves the old file for the next boot")
    check([p.id for p in result.leftovers] == [typed[0].id] and result.imported == [],
          "the waiting message is reported as lost, not as kept")
    check(LOGS.has("could not import", logging.ERROR), "startup goes on and the log says why")
    replay_queue.import_restart_entries()
    check(waiting_prompts() == ["keep me"], "the next boot imports it")


async def case_corrupt_files() -> None:
    print("\n== A damaged file is moved aside, never overwritten ==")
    for label, content in (("bad JSON", '[{"prompt": "half'), ("not a list", '{"a": 1}')):
        fresh()
        config.USAGE_QUEUE_FILE.write_text(content, encoding="utf-8")
        check(draining_runner().queue_for_replay(text("97", "new")) is True, f"{label}: a new message is saved")
        copies = corrupt_copies()
        check(len(copies) == 1 and copies[0].name.startswith("usage_queue.json.corrupt-")
              and copies[0].read_text(encoding="utf-8") == content,
              f"{label}: the damaged queue is kept beside it", copies)
        check(waiting_prompts() == ["new"] and LOGS.has("not a readable queue", logging.ERROR),
              f"{label}: and the log says so")

        fresh()
        config.DRAIN_QUEUE_FILE.write_text(content, encoding="utf-8")
        _persist_waiting(_waiting("97", "waited", "701"))
        replay_queue.import_restart_entries()
        copies = corrupt_copies()
        check(len(copies) == 1 and copies[0].name.startswith("drain_queue.json.corrupt-")
              and copies[0].read_text(encoding="utf-8") == content and waiting_prompts() == ["waited"],
              f"{label}: a damaged old file is kept too, and the rest is imported", copies)


# --- Reboot and shutdown ---------------------------------------------------


async def case_failed_reboot() -> None:
    print("\n== A reboot that fails replays in the same process ==")
    fresh()
    runner = ClaudeRunner()
    bot = _Bot("101")
    bot._runner = SimpleNamespace(usage_slot_free=bot._runner.usage_slot_free)
    stop = asyncio.Event()

    def relaunch_fails(_data):
        raise RuntimeError("cannot spawn")
    real, app._write_reboot_msg_and_relaunch = app._write_reboot_msg_and_relaunch, relaunch_fails
    try:
        runner._reboot_requests.append({"message": "test"})
        runner._draining = True
        runner.queue_for_replay(text("101", "sent meanwhile"))
        bot._runner.is_draining = runner.is_draining
        await bot.turn()
        check(bot.started == [], "held while the reboot is pending")
        await app._execute_pending_reboots(runner, stop)
    finally:
        app._write_reboot_msg_and_relaunch = real
    check(not runner.is_draining and not stop.is_set() and waiting_prompts() == ["sent meanwhile"],
          "the drain ends, the bot stays up and the message is still there")
    bot._runner.is_draining = runner.is_draining
    await bot.turn()
    check(bot.started == ["sent meanwhile"], "and it runs", bot.started)


def _query_ctx(runner, sent: list[str], **extra) -> RequestContext:
    async def send_text(_cid, content, **_kw):
        sent.append(content)
    return SimpleNamespace(**{
        "runner": runner, "channel_id": "111", "platform": "discord", "repo_name": "Repo",
        "user_id": "u1", "user_name": "someone", "is_owner": True, "source": "user_message",
        "owner_started": False, "pending_image_paths": ["/tmp/shot.png"],
        "cut_off_id": None, "cut_off_told": False, "started_by_person": True,
        "messenger": SimpleNamespace(send_text=send_text), **extra})


async def case_shutdown_window() -> None:
    print("\n== A message between the reboot going ahead and the exit ==")
    fresh()
    runner = ClaudeRunner()
    stop = asyncio.Event()
    seen: list[bool] = []
    real_clear = runner.clear_reboots
    runner.clear_reboots = lambda: (real_clear(), seen.append(runner.is_draining))
    real, app._write_reboot_msg_and_relaunch = app._write_reboot_msg_and_relaunch, lambda _data: None
    try:
        runner._reboot_requests.append({"message": "test"})
        runner._draining = True
        await app._execute_pending_reboots(runner, stop)
    finally:
        app._write_reboot_msg_and_relaunch = real
    check(seen == [False] and stop.is_set() and runner.is_draining,
          "clearing the reboot ends the drain, and shutdown takes it straight back")
    sent: list[str] = []
    await query._execute_query(_query_ctx(runner, sent), "just too late")
    check(waiting_prompts() == ["just too late"], "the message is queued, not started", on_disk())
    entry = on_disk()[0]
    check(entry["source"] == "user_message" and entry["image_paths"] == ["/tmp/shot.png"],
          "with its source and its uploads", entry)
    check(sent == ["Reboot in progress. Your message will run after the restart."], "and the sender is told", sent)

    source = (ROOT / "bot/app.py").read_text(encoding="utf-8")
    after_wait = source.split("await stop_event.wait()", 1)[1]
    check(after_wait.index("runner.hold_new_work()") < after_wait.index("await "),
          "a shutdown by signal or update holds new work before anything else")
    check(source.index("replay_queue.import_restart_entries()")
          < source.index("replay_queue.waiting_button_channels()")
          < source.index("# Start platform tasks"),
          "boot imports, then reads the buttons, then starts Discord")


async def case_save_fails() -> None:
    print("\n== A message that could not be saved ==")
    fresh()
    runner = draining_runner()
    real = replay_queue.atomic_write_json

    def full_disk(*_a, **_kw):
        raise OSError("disk full")
    replay_queue.atomic_write_json = full_disk
    try:
        check(runner.queue_for_replay(text("111", "x")) is False, "queueing returns False")
        sent: list[str] = []
        await query._execute_query(_query_ctx(runner, sent), "x")
        check(len(sent) == 1 and "could not be saved" in sent[0] and "send it again" in sent[0],
              "the sender is told to send it again", sent)
        sent.clear()
        source = SimpleNamespace(session_id="s1", repo_name="Repo", user_id="u1",
                                 user_name="someone", is_owner_session=True)
        store = SimpleNamespace(get_instance=lambda _i: source, get_autopilot_chain=lambda _s: None)
        runner.active_instance_for_channel = lambda _c: None
        await workflows.spawn_from(_query_ctx(runner, sent, store=store), "t-1", workflows.SpawnConfig(
            instance_type=InstanceType.QUERY, prompt="p", mode="build",
            origin=InstanceOrigin.REVIEW_CODE, resume_session=True))
        check(len(sent) == 1 and "could not be saved" in sent[0] and "tap the button again" in sent[0],
              "and so is whoever tapped a button", sent)
    finally:
        replay_queue.atomic_write_json = real


# --- Who is speaking --------------------------------------------------------


async def case_sources() -> None:
    print("\n== A replay is never new words from a person ==")
    fresh()
    runner = draining_runner()
    given = ["user_message", "choice_tap", None, "wake", "cooldown", "parent_reply"]
    channels = [str(120 + i) for i in range(len(given))]
    for ch, source in zip(channels, given):
        runner.queue_for_replay(text(ch, f"from {source}", source=source))
    bot = _Bot(*channels)
    resets: list[str] = []

    # The real on_text up to where it would start a session.
    async def on_text(ctx, prompt):
        bot.sources.append(ctx.source)
        await query.on_text(RequestContext(
            messenger=None, channel_id=ctx.channel_id, platform="discord",
            store=SimpleNamespace(get_pending_merge_by_channel=lambda _c: None), runner=runner,
            source=ctx.source, reset_spawn_wave_count=lambda: resets.append(prompt),
        ), prompt)

    async def no_session(_ctx, _text, **_kw):
        pass
    saved = commands.on_text, query._run_query
    commands.on_text, query._run_query = on_text, no_session
    db = config.USAGE_QUEUE_FILE.with_name("events.db")
    event_log.start(db)
    try:
        for _ in given:
            await bot.later(20)
    finally:
        event_log.stop(10)
        commands.on_text, query._run_query = saved
    check(bot.sources == ["replay", "replay", "replay", "wake", "cooldown", "parent_reply"],
          "typed and tapped ones become replays, the bot's own keep their source", bot.sources)
    check(resets == [], "the spawn-wave cap is not reset a second time", resets)
    conn = log_reader.open_log(db)
    try:
        rows = [log_reader.as_event(r) for r in conn.execute("SELECT * FROM events ORDER BY id")]
    finally:
        conn.close()
    check(len(rows) == len(given) and {r["actor"] for r in rows} == {"system"},
          "the event log has each one, none as a person's", [(r["actor"], r["data"]) for r in rows])
    check(not any((r["data"] or {}).get("unattributed") for r in rows), "and none unattributed")


async def main() -> int:
    live = {p.resolve().parent for p in _LIVE.values()}
    fresh()
    for name in _LIVE:
        path = getattr(config, name).resolve()
        if path == _LIVE[name].resolve() or any(path.is_relative_to(d) for d in live):
            print(f"FAIL: {name} still points into the data folder")
            return 1
    before = {p: p.stat().st_mtime_ns if p.exists() else None for p in _LIVE.values()}

    config.USAGE_BRAKE_ENABLED = False  # it would read the real account's usage

    logging.getLogger("bot").addHandler(LOGS)
    logging.getLogger("bot").setLevel(logging.INFO)
    usage_gate.time = CLOCK
    commands.on_text, commands.handle_callback = _session, _button_step
    for case in (
        case_two_long_sessions, case_second_restart, case_not_ready, case_tick,
        case_same_thread_order, case_draining_and_usage_lane, case_cards_and_gone_threads,
        case_old_file, case_waiting_prompts, case_write_order, case_corrupt_files,
        case_failed_reboot, case_shutdown_window, case_save_fails, case_sources,
        case_tapped_label,
    ):
        await case()
    print("\n== The bot's own files ==")
    after = {p: p.stat().st_mtime_ns if p.exists() else None for p in _LIVE.values()}
    check(before == after, "none of them was touched")

    print()
    if _failures:
        print(f"FAILED: {len(_failures)}")
        for f in _failures:
            print(f"  - {f}")
        return 1
    print("All drain queue checks passed.")
    return 0


if __name__ == "__main__":
    try:
        sys.exit(asyncio.run(main()))
    finally:
        shutil.rmtree(_TMP, ignore_errors=True)
