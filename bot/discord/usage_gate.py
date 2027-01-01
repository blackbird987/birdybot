"""The usage-limit gate and its persistent queue, as a ClaudeBot mixin.

When a subscription is near its limit a turn is offered Run now / Queue /
Cancel instead of starting. A queued prompt is written to a lock-serialized
JSON file and replayed when its slot comes due. The methods read ClaudeBot's
own attributes.

The same file holds what a reboot left waiting, as entries with ``lane: "drain"``
(``bot/replay_queue.py``, ``docs/design/drain-queue.md``). They go first, one per
``DRAIN_REPLAY_STAGGER_SECS``, in order within a thread. Unattended starts the
weekly brake holds are entries with ``lane: "brake"``
(``docs/design/weekly-brake.md``). They go last, and only while the brake is open.

Due entries are released one at a time, each in its own task, on the cooldown
retry loop's stagger (``COOLDOWN_RETRY_STAGGER_SECS``) and only while a run
slot is free. Until then an entry stays in the file. On 2026-12-07 the old drain
popped all 16 due Retry entries at once and awaited each session in turn: the
second ran 25 minutes with the other 14 waiting behind it, an hour in only 10
had started, and a restart in that time would have lost the rest.

The gate is off by default since 2026-11-02 (``USAGE_PEAK_GATE_ENABLED``), when
the five-hour limit it protected no longer existed on this account. The queue
half stays live either way, so an entry written before the switch still drains
and the buttons on an old prompt still answer.
"""

from __future__ import annotations

import asyncio
import logging
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path

import discord

from bot.textutil import parse_iso_utc
from bot import config, replay_queue
from bot.claude import road
from bot.claude.types import InstanceStatus
from bot.discord import by_itself, reach
from bot.discord import interactions as interactions_mod
from bot.discord.attachments import prepare_replayed_prompt, refresh_image_retention
from bot.engine import cut_off, fresh_start, usage_brake
from bot.platform.base import RequestContext

log = logging.getLogger(__name__)


def stale_retry_reason(entry: dict, store) -> str | None:
    """Why a queued Retry must not run, or ``None`` when it should.

    The retry path has no repeat guard of its own (``callbacks._on_retry`` ->
    ``instance_cmds._start_retry`` clones and starts every time), so a Retry
    that sat in the queue while someone tapped Retry by hand would run the
    same work twice. Stale when:

    - the original was re-run after the entry was queued. A re-run is a clone
      (``store.clone_instance_for_rerun``): its ``parent_id`` is the original
      and its origin is the same. A button step spawned off the original also
      carries the ``parent_id`` but has its own origin, and is not a re-run.
    - its session completed work newer than the original, the rule
      ``cooldown_loop`` applies to a parked cooldown retry.

    Anything that is not a Retry, and a Retry whose original is gone, is left
    alone: the latter answers "Instance not found" on its own path. So is a
    Retry of the run a chain still stands at: finished work after it, such as an
    answer to a question typed in between, does not make up for that step.
    """
    if entry.get("type") != "callback" or entry.get("action") != "retry":
        return None
    original = store.get_instance(entry.get("instance_id") or "")
    if original is None or store.chain_stopped_at(original.id):
        return None
    queued_at = parse_iso_utc(entry.get("created_at"))
    original_at = parse_iso_utc(original.created_at)
    now = fresh_start.current(store)
    for inst in store.list_instances(all_=True):
        if inst.id == original.id:
            continue
        created = parse_iso_utc(inst.created_at)
        if (
            inst.parent_id == original.id
            and inst.origin == original.origin
            and (queued_at is None or (created is not None and created > queued_at))
        ):
            return f"it was already re-run as {inst.id}"
        if (
            original.session_id
            and now(inst.session_id) == now(original.session_id)
            and inst.status == InstanceStatus.COMPLETED
            and created is not None
            and original_at is not None
            and created > original_at
        ):
            return f"its session already finished later work in {inst.id}"
    return None


def _due_entries(entries: list[dict], now_utc: datetime) -> list[tuple[int, dict]]:
    """Queued entries whose run_at has passed, with their file index.

    Oldest first: run_at, then created_at (a missing one sorts last), then
    file order.
    """
    due: list[tuple[int, dict, tuple]] = []
    for i, e in enumerate(entries):
        if e.get("status") != "queued":
            continue
        run_at = parse_iso_utc(e.get("run_at"))
        if run_at and run_at <= now_utc:
            created = parse_iso_utc(e.get("created_at"))
            key = (run_at, created is None,
                   created or datetime.min.replace(tzinfo=timezone.utc), i)
            due.append((i, e, key))
    due.sort(key=lambda d: d[2])
    return [(i, e) for i, e, _ in due]


class UsageGateMixin:
    """ClaudeBot methods; see the module docstring."""

    # --- Usage-limit gate: Run now / Queue for 11am PT / Cancel ---

    async def _offer_gate(
        self,
        ctx: RequestContext,
        *,
        entry_extras: dict,
        label: str,
    ) -> bool:
        """Render the Run/Queue/Cancel UI and persist a queue entry.

        Shared body for both text-prompt and button-callback gating.
        ``entry_extras`` carries type-specific fields (``type``+``prompt``
        +``image_paths`` for text; ``type``+``action``+``instance_id``
        +``source_msg_id`` for callback).  ``label`` is the human-readable
        name shown in the gate UI ("Autopilot", "this prompt", etc.).

        Returns True when the gate handled the interaction.  Returns False
        to fall through to normal dispatch: used when the gate is switched
        off, when the window isn't active, when a per-channel bypass is in
        effect, when the channel isn't a forum thread (no replay path), and as a safety fallback
        if the Discord send fails after the entry was persisted.
        """
        if not config.USAGE_PEAK_GATE_ENABLED:
            return False
        from bot.discord.usage_notifier import (
            is_usage_limit_active, next_window_end_utc,
        )
        if not is_usage_limit_active():
            return False
        # Per-channel bypass set by Run Now — quiets the gate for the rest of
        # the throttle window in this thread.  Checked AFTER is_usage_limit_active
        # so stale entries auto-prune once Anthropic lifts the throttle (the
        # early-return above means we never even read the map).
        bypass_end = self._usage_gate_bypass.get(ctx.channel_id)
        now = datetime.now(timezone.utc)
        if bypass_end and now < bypass_end:
            return False
        if bypass_end:  # expired — prune inline
            self._usage_gate_bypass.pop(ctx.channel_id, None)
        # Only gate forum-thread interactions.  Non-forum channels have no
        # replay path (_replay_to_thread/_replay_callback return early) and
        # queued entries would be orphaned.
        if not self._forums.thread_to_project(ctx.channel_id):
            return False
        # A guest with buttons off could never tap Run or Queue, so the turn
        # runs as it would with the gate off, instead of waiting on a choice
        # they cannot see.
        hidden = getattr(self, "_buttons_hidden", None)
        if hidden is not None and hidden(ctx.channel_id):
            return False

        # Double-tap dedup for callback gating: if the same channel + action
        # + instance_id is already awaiting_choice, don't create a duplicate.
        # Discord doesn't debounce buttons, so an impatient user tapping
        # Autopilot twice would otherwise produce two queue entries that
        # both auto-fire at window end.
        if entry_extras.get("type") == "callback":
            async with self._usage_queue_lock:
                for e in self._read_usage_queue():
                    if (e.get("status") == "awaiting_choice"
                        and e.get("type") == "callback"
                        and e.get("channel_id") == ctx.channel_id
                        and e.get("action") == entry_extras.get("action")
                        and e.get("instance_id") == entry_extras.get("instance_id")):
                        log.info(
                            "usage gate: dedup duplicate %s in %s (existing qid=%s)",
                            entry_extras.get("action"), ctx.channel_id, e.get("qid"),
                        )
                        return True

        qid = uuid.uuid4().hex[:8]
        end_utc = next_window_end_utc()
        entry = {
            "qid": qid,
            "status": "awaiting_choice",
            "created_at": datetime.now(timezone.utc).isoformat(),
            "run_at": end_utc.isoformat(),
            "channel_id": ctx.channel_id,
            "message_id": None,
            "repo_name": ctx.repo_name,
            "user_id": ctx.user_id,
            "user_name": ctx.user_name,
            "is_owner": ctx.is_owner,
        }
        entry.update(entry_extras)
        # Persist before send so a reboot between render and click cannot
        # silently drop the user's intent.
        await self._usage_queue_append(entry)

        view = discord.ui.View(timeout=None)
        view.add_item(discord.ui.Button(
            label="Run now", style=discord.ButtonStyle.primary,
            custom_id=f"usage_run:{qid}",
        ))
        view.add_item(discord.ui.Button(
            label="Queue for 11am PT", style=discord.ButtonStyle.secondary,
            custom_id=f"usage_queue:{qid}",
        ))
        view.add_item(discord.ui.Button(
            label="Cancel", style=discord.ButtonStyle.danger,
            custom_id=f"usage_cancel:{qid}",
        ))

        unlock_ts = int(end_utc.timestamp())
        content = (
            f"Usage limits active until <t:{unlock_ts}:t>. "
            f"**{label}** — Run now (will be throttled) or queue?"
        )
        try:
            channel = self.get_channel(int(ctx.channel_id))
            if channel is None:
                channel = await self.fetch_channel(int(ctx.channel_id))
            msg = await channel.send(content=content, view=view)
        except Exception:
            log.exception(
                "usage gate: failed to send choice prompt for %s, falling through",
                qid,
            )
            await self._usage_queue_remove(qid)
            return False

        await self._usage_queue_update(qid, message_id=str(msg.id))
        log.info(
            "usage gate: intercepted %s in %s (qid=%s)",
            entry_extras.get("action") or "text", ctx.channel_id, qid,
        )
        return True

    async def _offer_usage_limit_choice(
        self, ctx: RequestContext, text: str,
    ) -> bool:
        """Platform hook invoked from on_text during throttle windows."""
        return await self._offer_gate(
            ctx,
            entry_extras={
                "type": "text",
                "prompt": text,
                "image_paths": list(ctx.pending_image_paths),
            },
            label="this prompt",
        )

    async def _offer_usage_limit_choice_for_callback(
        self,
        ctx: RequestContext,
        action: str,
        instance_id: str,
        source_msg_id: str | None,
    ) -> bool:
        """Gate a Claude-spawning button click during throttle windows.

        Called from interactions.py before button dispatch.  The caller
        must check that no instance is already running on the channel
        (via lock.locked()) so the existing Steer/Cancel pending UI keeps
        owning the mid-run case.
        """
        return await self._offer_gate(
            ctx,
            entry_extras={
                "type": "callback",
                "action": action,
                "instance_id": instance_id,
                "source_msg_id": source_msg_id,
            },
            label=interactions_mod.action_label(action),
        )

    # --- Weekly brake: holding a start (docs/design/weekly-brake.md) ---

    async def _hold_start(self, entry: dict, what: str, label: str) -> bool:
        """Keep an unattended text start in the queue while the brake holds.

        False means nothing was kept and the caller starts it now. *what* names
        it in the log, *label* on the card in its thread.
        """
        await usage_brake.evaluate(self._store)
        saved = usage_brake.hold_entry(self._store, entry, what)
        if saved is None:
            return False
        await usage_brake.post_hold_card(self.messenger, self._store, saved, label)
        return True

    def _stamp_brake_time(self, channel_id: str, field: str) -> str | None:
        """Note on the thread when its held start went or was cancelled. Held by
        the weekly brake, or by a usage limit.

        Returns the thread's spawn parent, whose wave counts on it.
        """
        lookup = self._forums.thread_to_project(str(channel_id))
        if not lookup:
            return None
        info = lookup[1]
        setattr(info, field, time.time())
        try:
            # Not store.save(): that writes the forum map as it was last saved,
            # without this stamp.
            self._forums.save_forum_map()
        except Exception:
            # The start or cancel this notes already happened. It must go on.
            log.warning("Usage brake: could not save %s of %s", field, channel_id, exc_info=True)
        return info.parent_thread_id

    # --- Persistent queue helpers (atomic, lock-serialized) ---

    def _read_usage_queue(self) -> list[dict]:
        return replay_queue.read_queue()

    def _write_usage_queue_atomic(self, entries: list[dict]) -> None:
        replay_queue.write_queue(entries)

    async def _usage_queue_append(self, entry: dict) -> None:
        async with self._usage_queue_lock:
            entries = self._read_usage_queue()
            entries.append(entry)
            self._write_usage_queue_atomic(entries)

    async def _usage_queue_update(self, qid: str, **fields) -> dict | None:
        async with self._usage_queue_lock:
            return replay_queue.mark(qid, **fields)

    async def _usage_queue_remove(self, qid: str) -> dict | None:
        async with self._usage_queue_lock:
            return replay_queue.take(qid)

    async def _usage_queue_promote_expired(self, now_utc: datetime) -> None:
        """Flip awaiting_choice -> queued for any entries whose run_at has passed.

        This is the "ignoring the prompt = queuing" semantics. Runs atomically
        so the periodic loop never races with live user clicks on the same qid.
        """
        async with self._usage_queue_lock:
            entries = self._read_usage_queue()
            changed = False
            for e in entries:
                if e.get("status") != "awaiting_choice":
                    continue
                run_at = parse_iso_utc(e.get("run_at"))
                if run_at and run_at <= now_utc:
                    e["status"] = "queued"
                    changed = True
            if changed:
                self._write_usage_queue_atomic(entries)

    def _queue_may_release(self) -> bool:
        """Would a replay started now reach its thread?

        Before the forum map is loaded no thread can be found, and during a
        reboot drain the turn would be refused. Either way the entry is safer in
        the file. Without Discord it waits a while (``by_itself``); the road to
        Claude is asked where an entry is taken out.
        """
        return by_itself.time_is_up(self) and not self._runner.is_draining

    def _usage_queue_in_stagger(self, secs: float) -> bool:
        """True while the last release, of either lane, is younger than *secs*."""
        last = self._usage_queue_last_release
        return last is not None and time.monotonic() - last < secs

    def _replay_channel_busy(self, channel_id: str) -> bool:
        """Is a turn running in this thread, or a replay on its way there?

        The lock alone is not enough: a released entry edits its card and wakes
        the forum before it reaches the lock.
        """
        from bot.engine.cmd_state import _get_channel_lock
        return (
            channel_id in self._replaying_channels.values()
            or _get_channel_lock(channel_id).locked()
        )

    def _next_release(self, entries: list[dict], now_utc: datetime) -> tuple[int, int] | None:
        """The entry to release now, and how many of its lane stay behind.

        Messages a reboot left waiting go before usage entries, on their own
        shorter interval. One whose thread is busy waits, and so does everything
        behind it for that thread, so a thread's messages run in the order they
        were sent. Other threads and the usage lane are not held up by it.

        What the weekly brake holds is not looked at while it holds, so it never
        stands in front of a typed message. Once open, its lane goes after the
        usage entries, on their interval, oldest first within a thread.
        """
        due = _due_entries(entries, now_utc)
        if usage_brake.holding_now(self._store).holding:
            due = [(i, e) for i, e in due if not replay_queue.waits_for_brake(e)]
        drain = [(i, e) for i, e in due if replay_queue.is_drain(e)]
        brake = [(i, e) for i, e in due if replay_queue.is_brake(e)]
        usage = [(i, e) for i, e in due
                 if not replay_queue.is_drain(e) and not replay_queue.is_brake(e)]
        if not self._usage_queue_in_stagger(config.DRAIN_REPLAY_STAGGER_SECS):
            for i, e in drain:
                # The first entry of a busy thread is skipped, and its later
                # ones see the same busy thread.
                if not self._replay_channel_busy(str(e.get("channel_id"))):
                    return i, len(drain) - 1
        if self._usage_queue_in_stagger(config.COOLDOWN_RETRY_STAGGER_SECS):
            return None
        if usage:
            return usage[0][0], len(usage) - 1
        for i, e in brake:
            if not self._replay_channel_busy(str(e.get("channel_id"))):
                return i, len(brake) - 1
        return None

    async def _usage_queue_has_release(self, now_utc: datetime) -> bool:
        async with self._usage_queue_lock:
            return self._next_release(self._read_usage_queue(), now_utc) is not None

    async def _usage_queue_pop_next(self, now_utc: datetime) -> tuple[dict, int] | None:
        """Remove and return the entry to release, with the number still waiting.

        Only the entry about to be released leaves the file. The rest stay,
        so a restart keeps them and the reaper keeps their uploads. Asks again
        whether anything may be released: a drain can have begun since.
        """
        async with self._usage_queue_lock:
            if not self._queue_may_release():
                return None
            entries = self._read_usage_queue()
            found = self._next_release(entries, now_utc)
            if found is None:
                return None
            index, waiting = found
            entry = entries.pop(index)
            self._write_usage_queue_atomic(entries)
            return entry, waiting

    async def _usage_queue_slot_free(self) -> bool:
        """Would a run started now go straight through? Fails open.

        Same question ``cooldown_loop`` asks before each release. A check that
        cannot answer releases anyway: no reading is no cap.
        """
        try:
            return bool(await self._runner.usage_slot_free())
        except Exception:
            log.warning("Usage queue: slot check failed, releasing anyway", exc_info=True)
            return True

    async def _fire_due_entries(self, now_utc: datetime) -> None:
        """Promote expired awaiting_choice entries, then release at most one due entry.

        Nothing goes while Discord is not ready or a reboot drain is on. One
        release per interval of its lane (``DRAIN_REPLAY_STAGGER_SECS`` for what a
        reboot left waiting, ``COOLDOWN_RETRY_STAGGER_SECS`` for usage entries),
        and only while a run slot is free, the rule ``cooldown_loop`` uses for
        parked cooldown retries (on 2026-10-15 a whole backlog started in the
        minute a window reopened and burned it in minutes). The released entry
        runs in its own task, so a long session never holds the loop or the
        entries behind it. A stale Retry (see ``stale_retry_reason``) is dropped
        without using up the release.
        """
        if not self._queue_may_release():
            return
        await self._usage_queue_promote_expired(now_utc)
        # A fresh answer for holding_now(), which the choice below asks under
        # the lock, right before the pop.
        if any(replay_queue.waits_for_brake(e) for e in self._read_usage_queue()):
            await usage_brake.evaluate(self._store)
        if not await self._usage_queue_has_release(now_utc):
            return
        if not await self._usage_queue_slot_free():
            return
        if not reach.there() and not await road.is_open():
            return
        store = self._store
        while True:
            popped = await self._usage_queue_pop_next(now_utc)
            if popped is None:
                return
            entry, waiting = popped
            try:
                reason = stale_retry_reason(entry, store)
            except Exception:
                log.warning(
                    "Usage queue: stale check failed for %s, releasing it",
                    entry.get("qid"), exc_info=True,
                )
                reason = None
            if reason:
                log.info(
                    "Usage queue: dropping stale retry %s for %s: %s",
                    entry.get("qid"), entry.get("instance_id"), reason,
                )
                # Its message still says "will run at"; say it won't.
                await self._retire_gate_message(
                    entry, content=f"⏭ Retry skipped: {reason}.",
                )
                continue
            self._release_usage_entry(entry, waiting)
            return

    def _release_usage_entry(self, entry: dict, waiting: int) -> None:
        """Start one entry's replay in its own task. Synchronous on purpose.

        The pop just ended this entry's exemption from the upload reaper, so
        its retention is re-armed here, before anything can await; entries
        still in the file stay exempt and need nothing. The stagger clock is
        stamped before the task exists, so no second release can slip in.
        """
        refresh_image_retention(entry.get("image_paths", []))
        self._usage_queue_last_release = time.monotonic()
        drain = replay_queue.is_drain(entry)
        if not drain or replay_queue.waits_for_brake(entry):
            self._stamp_brake_time(entry.get("channel_id"), "brake_released_at")
        log.info(
            "%s queue: releasing %s in %s; %d more waiting, one every %ds",
            "Restart" if drain else "Brake" if replay_queue.is_brake(entry) else "Usage",
            entry.get("qid"), entry.get("channel_id"), waiting,
            config.DRAIN_REPLAY_STAGGER_SECS if drain else config.COOLDOWN_RETRY_STAGGER_SECS,
        )
        task = asyncio.create_task(
            self._replay_usage_entry(entry),
            name=f"usage-queue-{entry.get('qid')}",
        )
        self._usage_queue_tasks.add(task)
        task.add_done_callback(self._usage_queue_tasks.discard)
        # Keyed by task, so an earlier replay ending in the same thread does
        # not end the hold of a later one.
        self._replaying_channels[task] = str(entry.get("channel_id"))
        task.add_done_callback(lambda t: self._replaying_channels.pop(t, None))

    async def _run_entry(self, entry: dict, *, owner_started: bool = False) -> bool:
        """Run what an entry holds. Dispatches by ``type``. False: its thread is gone.

        Text entries replay through on_text (``_replay_to_thread``), callback
        entries re-fire the button action (``_replay_callback``, which holds the
        channel lock, so two entries for one thread still run in turn), chain
        entries go through the /chain drain (``_replay_chain``), and a step that a
        restart cut off goes on through ``_replay_step``. Entries without a
        ``type`` field (pre-0.87) default to text.
        """
        if not cut_off.still_due(self._store, entry):
            return True
        try:
            kind = entry.get("type", "text")
            if kind == "callback":
                await self._replay_callback(entry)
            elif kind == "chain":
                await self._replay_chain(entry)
            elif kind == "step":
                await self._replay_step(entry)
            else:
                carries_on = {"continues": entry["continues"],
                              "session_id": entry.get("session_id")} if entry.get("continues") else {}
                if entry.get("image_paths"):
                    carries_on["image_paths"] = entry["image_paths"]
                if entry.get("own"):
                    carries_on["own"] = entry["own"]
                found = await self._replay_to_thread(
                    entry["channel_id"],
                    prepare_replayed_prompt(entry.get("prompt", ""), entry.get("image_paths", [])),
                    repo_name=entry.get("repo_name"),
                    source=replay_queue.replay_source(entry),
                    is_owner=entry.get("is_owner"), user_id=entry.get("user_id"),
                    user_name=entry.get("user_name"), owner_started=owner_started,
                    **carries_on,
                )
                return found is not False
            return True
        finally:
            # Also after an error: nothing else would end the wait of its run.
            if not self._runner.is_stopping:
                cut_off.settle_released(self._store, entry.get("continues"))

    async def _replay_usage_entry(self, entry: dict) -> None:
        """Replay one released entry and retire its card."""
        # Clear the stale gate message (best-effort) so its buttons don't
        # linger as "already resolved" traps once the prompt is running.
        if replay_queue.is_drain(entry) or replay_queue.is_brake(entry):
            await self._retire_gate_message(entry, content="▶ Running now.")
        else:
            await self._retire_gate_message(entry)
        try:
            if not await self._run_entry(entry):
                log.warning("Queued message %s not run: thread %s is gone",
                            entry.get("qid"), entry.get("channel_id"))
        except Exception:
            log.exception(
                "usage_queue replay failed for %s", entry.get("qid"),
            )
        # No image cleanup here, same reason as the Run Now path in
        # interactions: _replay_to_thread also returns when the run is
        # killed mid-read, and the replacement run still needs the file.
        # The retention reaper collects them once the entry is gone.

    async def _retire_gate_message(
        self, entry: dict, content: str = "▶ Window ended, running now.",
    ) -> None:
        """Edit the gate-prompt message to *content* and drop its buttons.

        The default is for an entry being fired; a dropped one passes its own.
        """
        msg_id = entry.get("message_id")
        ch_id = entry.get("channel_id")
        if not msg_id or not ch_id:
            return
        try:
            channel = self.get_channel(int(ch_id))
            if channel is None:
                channel = await self.fetch_channel(int(ch_id))
            msg = await channel.fetch_message(int(msg_id))
            await msg.edit(content=content, view=None)
        except Exception:
            pass  # message deleted / no access — purely cosmetic

    async def _migrate_relative_image_paths(self) -> None:
        """Rewrite pre-fix relative image paths in queued entries to absolute.

        Pre-fix entries (DATA_DIR=data unresolved) stored relative paths in
        both the ``image_paths`` array and inline in the prompt text
        (``[Image: ... saved at `<path>`]`` / ``Analyze this screenshot at
        `<path>`.``).  Those only resolved when the spawned subprocess shared
        the bot's cwd — broken for every non-bot repo and every worktree.
        Replays send the prompt text verbatim to Claude, so the inline
        substitution is the part that actually fixes the user-visible bug;
        the array is updated in lockstep so cleanup and existence checks
        stay consistent.  Resolves against the bot's cwd (= project root
        at startup).  Idempotent — already-absolute entries are skipped.
        """
        async with self._usage_queue_lock:
            entries = self._read_usage_queue()
            changed = 0
            for e in entries:
                paths = e.get("image_paths") or []
                if not paths:
                    continue
                prompt = e.get("prompt", "")
                new_paths: list[str] = []
                entry_changed = False
                for p in paths:
                    if Path(p).is_absolute():
                        new_paths.append(p)
                        continue
                    resolved = str(Path(p).resolve())
                    new_paths.append(resolved)
                    if prompt and p in prompt:
                        prompt = prompt.replace(p, resolved)
                    entry_changed = True
                if entry_changed:
                    e["image_paths"] = new_paths
                    if prompt != e.get("prompt", ""):
                        e["prompt"] = prompt
                    changed += 1
            if changed:
                self._write_usage_queue_atomic(entries)
                log.info(
                    "Usage queue: migrated %d entries with relative image paths to absolute",
                    changed,
                )

    async def _usage_queue_startup_drain(self) -> None:
        """Release the first entry overdue at boot. Runs once before the periodic loop.

        Same release path as the loop. The stagger clock starts at "never
        released", so the oldest due entry goes now and the rest follow one
        per stagger from the loop. The loop waits for this, and loses nothing by
        it: until Discord is ready and has a project, it may not release either
        (``_queue_may_release``).
        """
        await by_itself.wait(self, "usage_queue_startup_drain")
        await self._migrate_relative_image_paths()
        await self._fire_due_entries(datetime.now(timezone.utc))
        await self._sweep_pending_images()

    def _usage_queue_tick_secs(self) -> float:
        """A minute, or the drain interval while messages from a reboot wait."""
        try:
            if any(replay_queue.is_drain(e) for e in self._read_usage_queue()):
                return min(60, config.DRAIN_REPLAY_STAGGER_SECS)
        except Exception:
            log.warning("Usage queue: could not read it for the next tick", exc_info=True)
        return 60

    async def _usage_queue_replay_loop(self) -> None:
        """Periodic tick. Runs AFTER startup drain completes, also when that failed.

        Never awaits a session: ``_fire_due_entries`` only starts tasks.
        """
        while True:
            await asyncio.sleep(self._usage_queue_tick_secs())
            try:
                await self._fire_due_entries(datetime.now(timezone.utc))
            except Exception:
                log.exception("usage_queue_replay_loop iteration failed")
