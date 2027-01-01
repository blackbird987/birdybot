"""How a turn in a thread is set up and replayed, as a ClaudeBot mixin.

``_ctx`` builds the RequestContext every entry point runs a turn with (rate
and spawn callbacks, spawn colours, wave bookkeeping). The replay methods
re-run a turn into an existing thread after a reboot, a fired wake or a
queued prompt. Moved out of bot.py unchanged.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable, Mapping

import discord

from bot import config, reboot_requests
from bot.discord import by_itself, channels
from bot.discord.access import AccessResult, load_access_config
from bot.discord import idle as idle_mod
from bot.discord import spawn_colors, thread_names
from bot.discord.forums import ThreadInfo
from bot.engine import commands, cut_off, pending
from bot.platform.base import THREAD_SETTINGS, RequestContext, SpawnArgs, SpawnResult
from bot.platform.modes import cap_mode
from bot.store import event_log

log = logging.getLogger(__name__)

# How long _wait_for_ready is silent before it says once that it still waits.
READY_WARN_SECS = 60


class ThreadContextMixin:
    """ClaudeBot methods; see the module docstring."""

    def _thread_guest_ids(self, info: ThreadInfo | None) -> set[str]:
        """Every non-owner this thread belongs to or has heard from.

        A test webhook counts as the owner, the same way on_message treats it.
        on_message only lets one through while test mode is armed, so an
        unarmed webhook never reaches the thread to be recorded here.
        """
        if info is None:
            return set()
        owner_id = str(self._discord_user_id) if self._discord_user_id else None
        test_ids = set(config.TEST_WEBHOOK_IDS or ())
        ids = {info.user_id, *info.user_ids}
        return {u for u in ids if u and u != owner_id and u not in test_ids}

    def _thread_guest_id(self, info: ThreadInfo | None) -> str | None:
        """The first non-owner this thread belongs to or has heard from, if any.

        The thread's creator wins, then the lowest id among the others.
        """
        guests = self._thread_guest_ids(info)
        if info is not None and info.user_id in guests:
            return info.user_id
        return min(guests) if guests else None

    def _thread_family(self, info: ThreadInfo | None):
        """This thread, then each thread that spawned it, up to the root."""
        seen: set[str] = set()
        while info is not None and info.thread_id not in seen:
            seen.add(info.thread_id)
            yield info
            lookup = self._forums.thread_to_project(info.parent_thread_id) if info.parent_thread_id else None
            info = lookup[1] if lookup else None

    def _family_has_guest(self, info: ThreadInfo | None) -> bool:
        """Whether this thread or one that spawned it has a guest.

        A child reports back to its parent, so a guest there reads what the child
        did with a key, and the child's brief is text the guest could steer. The
        keys and the sandbox both go by this (sandbox.stamp_guest). Its Bash and
        mode still follow its own thread's rights: a confined build can still edit
        and commit.
        """
        return any(self._thread_guest_ids(i) for i in self._thread_family(info))

    def _buttons_hidden(self, channel_id: str | None) -> bool:
        """Should nothing posted in this channel carry buttons?

        True when a guest the owner turned buttons off for is in this thread or
        one that spawned it (the same family as _family_has_guest, since a
        child's card reaches the parent's guest too), or when the channel is
        that guest's personal forum, a thread in it, or their control room or
        archive. Every card the bot posts asks this, in the Discord sender.
        Never raises: a question it cannot answer shows the buttons.
        """
        if not channel_id:
            return False
        try:
            off = {uid: ua for uid, ua in load_access_config().users.items() if not ua.buttons}
            if not off:
                return False
            cid = str(channel_id)
            channel = self.get_channel(int(cid))
            pid = getattr(channel, "parent_id", None) if channel is not None else None
            parent_id = str(pid) if pid else None
            for ua in off.values():
                own = {ua.forum_channel_id, ua.control_thread_id, ua.archive_thread_id} - {None}
                if cid in own or (parent_id is not None and parent_id == ua.forum_channel_id):
                    return True
            lookup = self._forums.thread_to_project(cid)
            family = self._thread_family(lookup[1] if lookup else None)
            return any(self._thread_guest_ids(i) & off.keys() for i in family)
        except Exception:
            log.debug("Could not tell whether %s hides buttons", channel_id, exc_info=True)
        return False

    # How far back strip_hidden_buttons looks in each thread.
    STRIP_HISTORY_LIMIT = 200

    async def strip_hidden_buttons(self) -> int:
        """Take the buttons off cards already posted where buttons are now hidden.

        New cards go out bare on their own; this clears the older ones: every
        bot message with components in the last STRIP_HISTORY_LIMIT messages of
        each mapped thread _buttons_hidden says yes to, and of each thread in
        the personal forum of a guest with buttons off (the welcome post among
        them). Reads only, once nothing is left to clear. Never raises. Returns
        how many messages it edited.
        """
        edited = 0
        try:
            targets = {
                str(tid)
                for proj in self._forums.forum_projects.values()
                for tid in proj.threads
                if self._buttons_hidden(str(tid))
            }
            for ua in load_access_config().users.values():
                if ua.buttons or not ua.forum_channel_id:
                    continue
                forum = self.get_channel(int(ua.forum_channel_id))
                if not isinstance(forum, discord.ForumChannel):
                    continue
                targets.update(str(t.id) for t in forum.threads)
                try:
                    async for t in forum.archived_threads(limit=50):
                        targets.add(str(t.id))
                except Exception:
                    log.debug("Could not list archived threads in %s", forum.id, exc_info=True)
        except Exception:
            log.warning("Could not list the threads to clear buttons from", exc_info=True)
            return 0
        for tid in sorted(targets):
            try:
                edited += await self._strip_thread_buttons(tid)
            except Exception:
                log.debug("Could not clear buttons in thread %s", tid, exc_info=True)
        if edited:
            log.info("Took the buttons off %d messages in %d threads", edited, len(targets))
        return edited

    async def _strip_thread_buttons(self, tid: str) -> int:
        """Clear the view of the bot's own messages in one thread that still have one.

        The last STRIP_HISTORY_LIMIT messages, plus a forum post's starter (the
        message with the thread's own id, where the mode and effort buttons
        sit) when the thread is longer than that.
        """
        thread = self.get_channel(int(tid)) or await self.fetch_channel(int(tid))
        recent = [m async for m in thread.history(limit=self.STRIP_HISTORY_LIMIT)]
        if len(recent) >= self.STRIP_HISTORY_LIMIT and all(m.id != int(tid) for m in recent):
            try:
                recent.append(await thread.fetch_message(int(tid)))
            except discord.NotFound:
                pass  # not a forum post: no starter inside the thread
        own = [m for m in recent if m.components and m.author.id == self.user.id]
        if not own:
            return 0
        # An archived thread rejects every edit but unarchiving (50083), so
        # wake it for the edits and put it back to sleep after. Not a pinned
        # one: archiving clears the pin, and a forum's one pin slot belongs
        # to its control room.
        archived = bool(getattr(thread, "archived", False))
        pinned = bool(getattr(getattr(thread, "flags", None), "pinned", False))
        if archived:
            await thread.edit(archived=False)
        edited = 0
        try:
            for msg in own:
                try:
                    await msg.edit(view=None)
                    edited += 1
                except Exception:
                    log.debug("Could not clear buttons on %s in %s", msg.id, tid, exc_info=True)
        finally:
            if archived and not pinned:
                await thread.edit(archived=True)
        return edited

    def _guest_access(self, user_id: str | None, channel_id: str) -> AccessResult:
        """A guest's grant, for running their prompt when they are not the one tapping.

        A guest whose grant has since gone still gets a run, as narrow as there
        is: this path resumes something that was already accepted from them.
        """
        access = None
        if user_id and user_id.isdigit():
            access = self._check_access(int(user_id), channel_id=channel_id)
        if access is None or not access.allowed or access.is_owner:
            return AccessResult(
                allowed=True, is_owner=False, mode_ceiling="explore", bash_policy="none",
            )
        return access

    def set_thread_settings(self, thread_id: str, chosen: Mapping[str, str | None]) -> bool:
        """Give a thread its own mode, effort or model, by name. None goes back
        to the default. Holds from the next turn: one that is running has its own
        copy, and does not write that back (``settings_to_keep``). False when the
        bot has no such thread."""
        lookup = self._forums.thread_to_project(thread_id)
        if lookup is None:
            return False
        for name, value in chosen.items():
            setattr(lookup[1], name, value)
        self._forums.save_forum_map()
        if "mode" in chosen:  # the only one a tag shows
            asyncio.create_task(self._try_apply_tags_after_run(thread_id))
        return True

    def _catches_up(self, ctx: RequestContext, info: ThreadInfo) -> Callable[[], None]:
        """For a message that waited: take over what its thread is set to by now.

        Only what was the thread's own when the message was sent. A mode or a
        session it was given for itself stays, and so does who sent it.
        """
        def as_asked(mode: str | None) -> str | None:
            return cap_mode(mode or self._store.mode, ctx.mode_ceiling) if ctx.mode_ceiling else mode

        had, session = dict(ctx.thread_had or {}), info.session_id
        sent = {name: getattr(ctx, name) for name in had}

        def catch_up() -> None:
            for name in had:
                now = getattr(info, name)
                if getattr(ctx, name) != sent[name]:
                    continue  # changed for this message alone
                if name == "mode" and as_asked(had[name]) != sent[name]:
                    continue
                if name != "mode" and had[name] != sent[name]:
                    continue
                setattr(ctx, name, as_asked(now) if name == "mode" else now)
                if ctx.thread_had is not None:
                    ctx.thread_had[name] = now
            if ctx.session_id == session:
                ctx.session_id = info.session_id
            ctx.thread_has_guest = self._family_has_guest(info)
        return catch_up

    def _ctx(
        self, channel_id: str,
        session_id: str | None = None,
        repo_name: str | None = None,
        thread_info: ThreadInfo | None = None,
        access_result: AccessResult | None = None,
        source: str = "system",
        by_person: bool = False,
    ) -> RequestContext:
        ctx = RequestContext(
            messenger=self.messenger,
            channel_id=channel_id,
            platform="discord",
            store=self._store,
            runner=self._runner,
            session_id=session_id,
            repo_name=repo_name,
            source=source,
            by_person=by_person,
        )
        if thread_info:
            ctx.thread_had = {name: getattr(thread_info, name) for name in THREAD_SETTINGS}
            for name, value in ctx.thread_had.items():
                setattr(ctx, name, value)
            ctx.spawn_depth_inherit = thread_info.spawn_depth
        # Asked of the channel and not of the thread_info argument: several
        # callers build a context in a mapped thread without passing it.
        known = thread_info
        if known is None:
            lookup = self._forums.thread_to_project(channel_id)
            known = lookup[1] if lookup else None
        ctx.thread_has_guest = self._family_has_guest(known)
        if access_result:
            ctx.is_owner = access_result.is_owner
            if not access_result.is_owner and access_result.mode_ceiling:
                ctx.mode_ceiling = access_result.mode_ceiling
                current = ctx.mode or self._store.mode
                ctx.mode = cap_mode(current, access_result.mode_ceiling)
            if not access_result.is_owner and access_result.bash_policy:
                ctx.bash_policy = access_result.bash_policy
            if not access_result.is_owner and access_result.max_daily_queries > 0:
                ctx.max_daily_queries = access_result.max_daily_queries

                def _make_rate_callbacks(uid, max_q):
                    def _check():
                        from bot.discord.access import load_access_config, check_rate_limit
                        return check_rate_limit(load_access_config(), uid, max_q)

                    def _increment():
                        from bot.discord.access import load_access_config, increment_query_count
                        increment_query_count(load_access_config(), uid)
                    return _check, _increment
                ctx.check_rate_limit, ctx.increment_query_count = _make_rate_callbacks(
                    ctx.user_id or "", access_result.max_daily_queries,
                )
        if thread_info:
            ctx.catch_up = self._catches_up(ctx, thread_info)
        # Wire up merged-tag callback (covers all ctx creation paths)
        _cid = channel_id
        _bot = self

        async def _apply_merged_tag():
            ch = _bot.get_channel(int(_cid))
            if isinstance(ch, discord.Thread):
                from bot.discord.tags import apply_thread_tags
                await apply_thread_tags(ch, "completed", merged=True)

        ctx.on_merged = _apply_merged_tag
        ctx.offer_usage_limit_choice = self._offer_usage_limit_choice

        # [BOT_CMD: /spawn] — engine calls this when a directive in the
        # assistant's final response asks the bot to hand off a generated
        # prompt to a fresh thread. We create the thread, build a child
        # ctx for it, stamp spawn_depth, and dispatch through on_text.
        async def _spawn_session(args: SpawnArgs) -> SpawnResult:
            parent_id = ctx.channel_id
            parent_lookup = _bot._forums.thread_to_project(parent_id)
            parent_forum_project = parent_lookup[0] if parent_lookup else None

            # Spawn-color: assign a slot for this family (reusing the parent's
            # existing slot, the root's stamped slot for root-revival, or the
            # lowest unused). Rename the parent once to prepend the colored
            # square, and pass an explicit child name override carrying the dot.
            assigned_slot: int | None = None
            root_id: str | None = None
            child_name_override: str | None = None
            if parent_forum_project is not None:
                result = await spawn_colors.assign_slot(
                    parent_id,
                    parent_forum_project,
                    _bot._store,
                    _bot._forums,
                )
                if result is not None:
                    assigned_slot, root_id = result
                    sanitized = (
                        channels.build_channel_name(args.title)
                        if args.title and args.title != "new-session"
                        else "new-session"
                    )
                    child_name_override = spawn_colors.compose_for_slot(
                        assigned_slot, sanitized, is_root=False,
                    )

            # Rename the family root to prepend the square emoji. A /spawn
            # event implies activity, so we treat the rename as a wake: any
            # existing 💤 prefix is dropped, and only the color square remains.
            if assigned_slot is not None and root_id is not None:
                root_channel = _bot.get_channel(int(root_id))
                if isinstance(root_channel, discord.Thread):
                    try:
                        # Activity implies awake: cancel any pending sleep
                        # timer so it doesn't immediately reapply 💤.
                        if await thread_names.write(_bot, root_channel, sleeping=False):
                            idle_mod.cancel_sleep(_bot, root_id)
                    except Exception:
                        log.warning(
                            "Failed to prepend spawn-color square to root thread %s",
                            root_id, exc_info=True,
                        )

            thread = await _bot._forums.get_or_create_session_thread(
                args.repo,
                session_id=None,
                topic=args.title,
                origin="spawn",
                user_id=ctx.user_id or None,
                user_name=ctx.user_name or None,
                name_override=child_name_override,
            )
            if thread is None:
                raise RuntimeError("get_or_create_session_thread returned None")
            new_channel_id = str(thread.id)
            lookup = _bot._forums.thread_to_project(new_channel_id)
            new_info = lookup[1] if lookup else None
            if new_info is not None:
                new_info.spawn_depth = args.parent_depth + 1
                new_info.mode = args.mode
                if args.effort:
                    new_info.effort = args.effort
                # Orchestrator loop: record parent linkage on the child so
                # _maybe_callback_parent (in engine.lifecycle) can ping back
                # when this child finalizes.
                new_info.parent_thread_id = ctx.channel_id
                _bot._store.save()
                # The starter went out before the child knew its parent, so
                # its mode buttons only followed the turn's author. Now that
                # the family is known, a guest with buttons off upstream
                # clears them.
                if _bot._buttons_hidden(new_channel_id):
                    try:
                        await _bot._strip_thread_buttons(new_channel_id)
                    except Exception:
                        log.debug("Could not clear buttons on spawned %s", new_channel_id, exc_info=True)

            # Register the new child in its family. Done after parent_thread_id
            # is stamped so find_root sees the link.
            if assigned_slot is not None and root_id is not None and lookup is not None:
                child_forum_project = lookup[0]
                try:
                    await spawn_colors.register_member(
                        root_id, new_channel_id,
                        child_forum_project, _bot._store, _bot._forums,
                    )
                except Exception:
                    log.warning(
                        "Failed to register spawn-color member %s for root %s",
                        new_channel_id, root_id, exc_info=True,
                    )
            # Wave cap accounting: bump the parent's counter so the next
            # /spawn from the same orchestration run sees an incremented
            # value. Counter resets when the user types a fresh message
            # (see commands.on_text reset block). Reuses parent_lookup
            # from the spawn-color block above — same thread, same ref.
            if parent_lookup is not None:
                _, parent_info = parent_lookup
                parent_info.spawn_wave_count += 1
                _bot._store.save()
            new_ctx = _bot._ctx(
                new_channel_id,
                session_id=None,
                repo_name=args.repo,
                thread_info=new_info,
                source="spawn_dispatch",
            )
            # Inherit identity + access from the parent ctx so non-owner spawns
            # carry the same gating into the child thread.
            new_ctx.user_id = ctx.user_id
            new_ctx.user_name = ctx.user_name
            new_ctx.is_owner = ctx.is_owner
            new_ctx.mode_ceiling = ctx.mode_ceiling
            new_ctx.bash_policy = ctx.bash_policy
            new_ctx.max_daily_queries = ctx.max_daily_queries
            new_ctx.check_rate_limit = ctx.check_rate_limit
            new_ctx.increment_query_count = ctx.increment_query_count
            if new_info is not None:
                _bot._forums.attach_session_callbacks(new_ctx, new_info, new_channel_id)
            # Skip the "Reconstructing context…" priming pass on this dispatch:
            # a spawned thread has no prior conversation history that could
            # actually inform the run, and the generated prompt is meant to be
            # self-contained. Leaving it on adds a transient noise message in
            # the brand-new thread for no benefit.
            new_ctx.maybe_prime_briefing = None

            async def _dispatch():
                try:
                    # Near the weekly limit the child waits in the queue. The
                    # thread exists, so the wave counts it as on hold. The
                    # release gives it the prompt this dispatch would have.
                    if await _bot._hold_start({
                        "source": "spawn_dispatch",
                        "channel_id": new_channel_id,
                        "prompt": args.prompt,
                        "repo_name": args.repo,
                        "user_id": ctx.user_id,
                        "user_name": ctx.user_name,
                        "is_owner": ctx.is_owner,
                    }, "a spawned session", "This spawned session"):
                        return
                    await commands.on_text(new_ctx, args.prompt)
                    if new_info is not None:
                        _bot._forums.persist_ctx_settings(new_ctx)
                    asyncio.create_task(_bot._try_apply_tags_after_run(new_channel_id))
                except Exception:
                    log.exception("spawn dispatch failed in thread %s", new_channel_id)

            asyncio.create_task(_dispatch())
            mention = f"<#{new_channel_id}>"
            url = None
            if thread.guild is not None:
                url = f"https://discord.com/channels/{thread.guild.id}/{new_channel_id}"
            return SpawnResult(
                thread_id=new_channel_id,
                thread_mention=mention,
                thread_url=url,
            )

        ctx.spawn_session = _spawn_session

        # Orchestrator seam: when a spawned child finalizes (COMPLETED/FAILED),
        # post a callback into the recorded parent thread with a Resume button.
        # Closure captures (_bot, channel_id) — the engine just calls it.
        async def _notify_parent(status: str, summary: str) -> None:
            from bot.discord.orchestrator import post_parent_callback
            await post_parent_callback(_bot, channel_id, status, summary)

        ctx.notify_parent_on_finalize = _notify_parent

        # [BOT_CMD: /reply] — deliver a parent's answer into one of its own
        # spawned children. The engine has already checked that the target is
        # a thread THIS session spawned, so this closure only has to make the
        # thread reachable and dispatch.
        async def _reply_to_child(child_thread_id: str, prompt: str) -> bool:
            lookup = _bot._forums.thread_to_project(child_thread_id)
            if lookup is None:
                log.warning("/reply — no thread mapping for child %s", child_thread_id)
                return False
            child_ch = _bot.get_channel(int(child_thread_id))
            if isinstance(child_ch, discord.Thread) and child_ch.archived:
                # A child that finished and got archived can still be answered;
                # posting into it is what reopens it.
                try:
                    await child_ch.edit(archived=False)
                except discord.HTTPException:
                    log.debug("Could not unarchive child thread %s", child_thread_id)

            async def _dispatch() -> None:
                try:
                    if await _bot._hold_start(
                        {"source": "parent_reply", "channel_id": child_thread_id,
                         "prompt": prompt},
                        "a parent's reply", "The parent session's reply",
                    ):
                        return
                    # source stays non-"user_message" so answering a child does
                    # not reset that child's own spawn-wave counter.
                    await _bot._replay_to_thread(
                        child_thread_id, prompt, source="parent_reply",
                    )
                except Exception:
                    log.exception("/reply dispatch failed for child %s", child_thread_id)

            # Detached: the parent's turn is finalizing right now and must not
            # block on the child's whole run.
            asyncio.create_task(_dispatch())
            return True

        ctx.reply_to_child = _reply_to_child

        # Orchestrator join: the /spawn dispatch loop finished, so this
        # thread's wave roster is final. Re-check it in case every child
        # already reported while the loop was still creating threads.
        async def _wave_sealed() -> None:
            from bot.discord.orchestrator import evaluate_wave_now
            await evaluate_wave_now(_bot, channel_id)

        ctx.on_spawn_wave_sealed = _wave_sealed

        # Per-thread counters on ThreadInfo: the spawn-wave cap, the self-wake
        # runaway cap and the unattended-nudge cap. Each accessor looks the
        # thread up on demand, so it reflects the latest state.json and never
        # a stale snapshot, and saves through so a count survives a reboot.
        def _counter(field: str):
            def _info():
                lookup = _bot._forums.thread_to_project(channel_id)
                return lookup[1] if lookup else None

            def read() -> int:
                info = _info()
                return getattr(info, field) if info else 0

            def bump() -> int:
                info = _info()
                if info is None:
                    return 0
                setattr(info, field, getattr(info, field) + 1)
                _bot._store.save()
                return getattr(info, field)

            def reset() -> None:
                info = _info()
                if info is not None and getattr(info, field) != 0:
                    setattr(info, field, 0)
                    _bot._store.save()

            return read, bump, reset

        ctx.read_spawn_wave_count, _, ctx.reset_spawn_wave_count = _counter("spawn_wave_count")
        _, ctx.bump_wake_count, ctx.reset_wake_count = _counter("wake_count")
        _, ctx.bump_nudge_count, ctx.reset_nudge_count = _counter("nudge_count")
        return ctx

    # --- Resume after reboot ---

    async def _replay_to_thread(
        self, channel_id: str, prompt: str, repo_name: str | None = None,
        *, source: str = "replay",
        is_owner: bool | None = None, user_id: str | None = None,
        user_name: str | None = None, owner_started: bool = False,
        continues: str | None = None, session_id: str | None = None,
        image_paths: list[str] | None = None, own: dict | None = None,
    ) -> bool:
        """Look up a thread, build context, and dispatch a prompt through on_text.

        Returns True on success, False if the thread wasn't found.

        *source* tags the RequestContext so the engine can distinguish
        callback-resume replays from normal replays for the orchestrator
        wave-cap reset. Defaults to "replay" (non-resetting).

        *is_owner*, *user_id* and *user_name* come from a queue entry that
        recorded who asked. Either that entry or a guest in the thread makes
        this a guest's run: a wake or a retry in their thread has no person
        behind it, and running it as the owner hands them the owner's reach.

        *owner_started* is a tap on Run now: someone waits for this turn,
        whatever *source* says.

        *continues* is the cut-off run this turn carries on, and *session_id* the
        session it was in. The thread's own binding wins over that one.

        *image_paths* and *own* are the uploads and the person's own words of a
        message that waited, for when it has to wait again.
        """
        lookup = self._forums.thread_to_project(channel_id)
        if not lookup:
            log.warning("replay_to_thread: no thread mapping for %s", channel_id)
            return False
        proj, info = lookup
        # Every unattended resume lands here: a fired self-wake, a tripped
        # /watch, a `--here` schedule, an orchestrator wave join, a
        # post-reboot replay. None of them go through
        # get_or_create_session_thread (the thread already exists), so
        # without this a hidden repo would keep working and keep posting
        # into a forum parked out of the sidebar.
        try:
            await self._forums.wake_repo_if_dormant(
                proj.repo_name, notify_channel_id=channel_id)
        except Exception:
            log.debug("Wake-on-work check failed for %s",
                      proj.repo_name, exc_info=True)
        session_id = info.session_id or session_id
        resolved_repo = repo_name or (
            proj.repo_name if proj.repo_name != "_default" else None
        )
        self._cancel_sleep(channel_id)
        guest_id = user_id if is_owner is False else self._thread_guest_id(info)
        access = None
        if is_owner is False or guest_id:
            access = self._guest_access(guest_id, channel_id)
        ctx = self._ctx(channel_id, session_id=session_id, repo_name=resolved_repo,
                        thread_info=info, access_result=access, source=source)
        if access is not None:
            ctx.user_id = guest_id or ""
            ctx.user_name = user_name or (info.user_name if info.user_id == guest_id else "") or ""
        # Wire on_session_resolved so the session_id this replay produces
        # gets registered to info.session_id. Without it, the replay's
        # session lives only on disk (query.py only fires the
        # callback when it's set) — the next user message then finds
        # info.session_id still empty, starts cold, and loses the
        # plan/context this replay just produced. Parity with every
        # other entry point (user-message, lobby, callback, modal,
        # slash, interactions, spawn, app-resume) which all attach.
        self._forums.attach_session_callbacks(ctx, info, channel_id)
        ctx.owner_started = owner_started
        ctx.cut_off_id = continues
        ctx.pending_image_paths = list(image_paths or [])
        ctx.own = pending.Own.from_json(own)
        if source == "spawn_dispatch":
            # A held spawn starts like a direct one, without the priming pass
            # (see _spawn_session).
            ctx.maybe_prime_briefing = None
        # Replay bypasses the usage-limit gate: the window-end promoter already
        # classified these as queued, and "Run now" clicks have already been
        # consented to.  Re-prompting would loop.
        ctx.offer_usage_limit_choice = None
        with event_log.of_run():
            await commands.on_text(ctx, prompt)
            await self._after_turn(ctx, channel_id, dashboard=False)
        return True

    async def _wait_for_ready(self, label: str) -> None:
        """Wait until the bot is ready and the forum map is loaded, however long.

        It never gives up: what waits here is work a restart interrupted, or a
        loop that has to run, and nothing starts either a second time in this
        process (docs/design/drain-queue.md, "Boot"). Shutdown cancels it like
        any other task.
        """
        waited = 0
        while not (self._ready_event.is_set() and self._forums.forum_projects):
            await asyncio.sleep(1)
            waited += 1
            if waited == READY_WARN_SECS:
                log.warning("%s: bot or forum map not ready after %ds, still waiting",
                            label, waited)
        if waited >= READY_WARN_SECS:
            log.info("%s: ready after %ds, going on", label, waited)

    async def dispatch_resume(
        self, channel_id: str, prompt: str, announce: str | None = None,
    ) -> None:
        """Dispatch a query to a forum thread after reboot, resuming the session.

        The prompt stays in the reboot note until the wait is over, so a process
        that never gets ready leaves it to the next one. It goes before the
        prompt is sent, so no later start can send it again.
        """
        await by_itself.wait(self, "dispatch_resume")

        if announce:
            asyncio.create_task(self._send_temp_lobby_msg(announce, delay=10))

        reboot_requests.drop_from_note(channel_id, prompt)

        if not prompt:
            return

        log.info("Resuming post-reboot in thread %s: %s", channel_id, prompt[:80])
        if await self._replay_to_thread(channel_id, prompt):
            asyncio.create_task(self._refresh_dashboard())

    def _entry_ctx(self, entry: dict) -> RequestContext | None:
        """The context a queued button press or chain runs with, as who asked.

        None when the thread is gone.
        """
        channel_id = entry["channel_id"]
        lookup = self._forums.thread_to_project(channel_id)
        if not lookup:
            log.warning("Queue replay: no thread mapping for %s", channel_id)
            return None
        _, info = lookup
        guest_id = entry.get("user_id") if entry.get("is_owner") is False else self._thread_guest_id(info)
        access = None
        if entry.get("is_owner") is False or guest_id:
            access = self._guest_access(guest_id, channel_id)
        ctx = self._ctx(channel_id, session_id=info.session_id,
                        thread_info=info, access_result=access, source="replay")
        ctx.user_id = entry.get("user_id", "")
        ctx.user_name = entry.get("user_name", "")
        self._forums.attach_session_callbacks(ctx, info, channel_id)
        return ctx

    async def _replay_chain(self, entry: dict) -> None:
        """Start a /chain request the weekly brake held."""
        from bot.engine.directives.chain import release_held_chain
        channel_id = entry["channel_id"]
        ctx = self._entry_ctx(entry)
        if ctx is None:
            return
        try:
            await self._forums.wake_repo_if_dormant(
                entry.get("repo_name") or ctx.repo_name, notify_channel_id=channel_id)
        except Exception:
            log.debug("Wake-on-work check failed for %s", channel_id, exc_info=True)
        self._cancel_sleep(channel_id)
        try:
            await release_held_chain(ctx, entry)
        finally:
            await self._after_turn(ctx, channel_id, dashboard=False)

    async def _replay_step(self, entry: dict) -> None:
        """Carry on one step outside a chain that a restart cut off."""
        from bot.engine.callbacks import on_cut_off_step
        from bot.engine.commands import _get_channel_lock
        channel_id = entry["channel_id"]
        ctx = self._entry_ctx(entry)
        if ctx is None:
            return
        try:
            await self._forums.wake_repo_if_dormant(
                entry.get("repo_name") or ctx.repo_name, notify_channel_id=channel_id)
        except Exception:
            log.debug("Wake-on-work check failed for %s", channel_id, exc_info=True)
        self._cancel_sleep(channel_id)
        async with _get_channel_lock(channel_id):
            # Asked again under the lock: Retry can have been tapped meanwhile.
            run = self._store.get_instance(entry["instance_id"])
            if run is None or not cut_off.still_due(self._store, entry):
                return
            log.info("Carrying on %s %s in thread %s", run.origin.value, run.id, channel_id)
            try:
                await on_cut_off_step(ctx, run)
            finally:
                await self._after_turn(ctx, channel_id, dashboard=False)

    async def _replay_callback(self, entry: dict) -> None:
        """Replay a button callback action that was interrupted by reboot."""
        channel_id = entry.get("channel_id")
        action = entry.get("action")
        instance_id = entry.get("instance_id")
        if not channel_id or not action or not instance_id:
            log.warning("Incomplete callback replay entry: %s", entry)
            return

        ctx = self._entry_ctx(entry)
        if ctx is None:
            return

        ctx.cut_off_id = entry.get("continues")

        # Map origin values back to button action names
        _ORIGIN_TO_ACTION = {
            "plan": "plan",
            "build": "build",
            "review_plan": "review_plan",
            "apply_revisions": "apply_revisions",
            "review_code": "review_code",
            "commit": "commit",
            "done": "done",
            "verify": "verify",
        }
        button_action = _ORIGIN_TO_ACTION.get(action, action)

        # source_msg_id was added in 0.87 for gated-button replay; pre-0.87
        # entries won't have it. .get() keeps that path backward-compatible
        # (handle_callback tolerates None).
        source_msg_id = entry.get("source_msg_id")

        log.info("Replaying callback %s:%s in thread %s",
                 button_action, instance_id[:12], channel_id)

        # Acquire channel lock — same as normal button path in interactions.py
        from bot.engine.commands import _get_channel_lock
        lock = _get_channel_lock(channel_id)
        async with lock:
            if not cut_off.still_due(self._store, entry):
                return
            try:
                await commands.handle_callback(
                    ctx, button_action, instance_id, source_msg_id=source_msg_id,
                )
            except Exception:
                log.exception("Failed to replay callback %s in thread %s",
                              button_action, channel_id)
            finally:
                await self._after_turn(ctx, channel_id, dashboard=False)
