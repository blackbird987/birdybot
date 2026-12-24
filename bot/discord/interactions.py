"""Button, select menu, and modal interaction dispatch for Discord."""

from __future__ import annotations

import asyncio
import logging
from datetime import datetime, timezone
from typing import TYPE_CHECKING

import discord

from bot import auto_update, replay_queue
from bot.discord import channels
from bot.discord.peer_turns import handle_tap as _handle_peer_tap
from bot.discord.deploy_flow import _handle_approve_deploy, _handle_reboot_repo
from bot.discord.access import AccessResult, load_access_config
from bot import vault
from bot.discord import secret_door
from bot.discord.adapter import _UNCHANGED, _buttons_to_view, view_without_rows
from bot.discord.modals import QuickTaskModal, SecretRenameModal, _message_without_row
from bot.engine import commands, peer_questions, waiting
from bot.engine import sessions as sessions_mod
from bot.engine.directives import choices as choices_mod
from bot.platform.base import ButtonSpec
from bot.platform.formatting import MODE_COLOR, VALID_EFFORTS, VALID_MODES, effort_name, mode_name
from bot.platform.modes import cap_mode
from bot.platform.recording import person, send_line
from bot.store import event_log

if TYPE_CHECKING:
    from bot.discord.bot import ClaudeBot
    from bot.discord.forums import ThreadInfo

log = logging.getLogger(__name__)

# Button callback actions that trigger long-running LLM queries
_QUERY_ACTIONS: frozenset[str] = frozenset({
    "retry", "plan", "build", "review_plan", "apply_revisions",
    "review_code", "commit", "done", "autopilot", "autopilot_hold",
    "build_and_ship", "continue_autopilot", "continue_ppu",
    "amend", "continue_anyway", "resolve_merge", "tldr",
})

# Human-readable labels for the usage-limit gate UI.  Falls back to a
# title-cased version of the action name for any action not listed.
_ACTION_LABELS: dict[str, str] = {
    "plan": "Plan",
    "build": "Build",
    "review_plan": "Review plan",
    "apply_revisions": "Apply revisions",
    "review_code": "Review code",
    "commit": "Commit",
    "done": "Done",
    "retry": "Retry",
    "amend": "Amend",
    "autopilot": "Autopilot",
    "autopilot_hold": "Autopilot (Hold)",
    "build_and_ship": "Build & ship",
    "continue_autopilot": "Continue autopilot",
    "continue_ppu": "Continue",
    "continue_anyway": "Continue anyway",
    "resolve_merge": "Resolve merge",
    "resolve_cancel": "Cancel resolver",
    "tldr": "TL;DR",
}


def action_label(action: str) -> str:
    """Human-readable label for a button action (used by usage-limit gate)."""
    return _ACTION_LABELS.get(action, action.replace("_", " ").title())


async def settle(interaction: discord.Interaction, message: str) -> None:
    """Acknowledge an interaction with visible feedback, whatever its state.

    Discord gives us 3 seconds to acknowledge a component interaction; miss
    it and the tap resolves to "This interaction failed" with no explanation.
    A silent ``return`` from a dispatch branch is therefore never harmless —
    it is a dead end the user has to guess at.  This is the single escape
    hatch for those paths: safe before the initial response, after a defer,
    and after the ack window has already closed.
    """
    try:
        if interaction.response.is_done():
            await interaction.followup.send(message, ephemeral=True)
        else:
            await interaction.response.send_message(message, ephemeral=True)
    except discord.NotFound:
        # 10062 Unknown interaction — the window shut before we got here.
        # Discord has already shown the user a failure; nothing to add.
        log.debug("interaction expired before settle", exc_info=True)
    except discord.HTTPException:
        log.debug("could not settle interaction", exc_info=True)


# Buttons that act on their own once the tap has been deferred, keyed by the
# action half of "<action>:<arg>". The arg is not always an instance id: it is
# a watch id, a fleet token, a pending id, a usage-gate qid or a repo name,
# depending on the action. Each entry is a lambda so the handler is looked up
# when the button is tapped: harnesses replace module-level handlers
# (test_repo_picker_cap), and a table holding the functions themselves would
# keep calling the originals. Anything not listed here falls through to the
# generic query dispatch in ``handle``.
_ACTIONS = {
    "watch_stop": lambda b, i, a, arg, acc: _handle_watch_stop(b, i, arg),
    "fleet_confirm": lambda b, i, a, arg, acc: _handle_fleet(b, i, a, arg),
    "fleet_cancel": lambda b, i, a, arg, acc: _handle_fleet(b, i, a, arg),
    "steer": lambda b, i, a, arg, acc: _handle_pending_action(b, i, a, arg, acc),
    "cancel_pending": lambda b, i, a, arg, acc: _handle_pending_action(b, i, a, arg, acc),
    "usage_run": lambda b, i, a, arg, acc: _handle_usage_action(b, i, a, arg),
    "usage_queue": lambda b, i, a, arg, acc: _handle_usage_action(b, i, a, arg),
    "usage_cancel": lambda b, i, a, arg, acc: _handle_usage_action(b, i, a, arg),
    "load_history": lambda b, i, a, arg, acc: _handle_load_history(b, i, arg),
    "new_repo": lambda b, i, a, arg, acc: _handle_new_repo(b, i, arg, acc),
    "new_repo_select": lambda b, i, a, arg, acc: _handle_new_repo_select(b, i, acc),
    "sync_repo": lambda b, i, a, arg, acc: _handle_sync_cli(b, i, arg),
    peer_questions.RUN_ACTION: lambda b, i, a, arg, acc: _handle_peer_tap(b, i, a, arg),
    peer_questions.DECLINE_ACTION: lambda b, i, a, arg, acc: _handle_peer_tap(b, i, a, arg),
    "sync_git": lambda b, i, a, arg, acc: _handle_sync_git(b, i, arg),
    "resume_latest": lambda b, i, a, arg, acc: _handle_resume_latest(b, i, arg),
    "reboot_repo": lambda b, i, a, arg, acc: _handle_reboot_repo(b, i, arg),
    "approve_deploy": lambda b, i, a, arg, acc: _handle_approve_deploy(b, i, arg),
    "refresh_control": lambda b, i, a, arg, acc: _handle_refresh_control(b, i, arg),
    "refresh_user_control": lambda b, i, a, arg, acc: _handle_refresh_user_control(b, i),
    "cancel_cooldown": lambda b, i, a, arg, acc: _handle_cancel_cooldown(b, i, arg),
    "hold_merge": lambda b, i, a, arg, acc: _handle_hold_merge(b, i, arg),
    "stop_all": lambda b, i, a, arg, acc: _handle_stop_all(b, i, arg, acc),
    "sess_resume": lambda b, i, a, arg, acc: _handle_sess_resume(b, i, arg, acc),
    "new": lambda b, i, a, arg, acc: _handle_new_session(b, i, acc),
    "branch": lambda b, i, a, arg, acc: _handle_branch(b, i, arg, acc),
    "secret_forget": lambda b, i, a, arg, acc: _handle_secret_forget(b, i, arg),
    "secret_replace": lambda b, i, a, arg, acc: _handle_secret_replace(b, i, arg),
    "secret_keep": lambda b, i, a, arg, acc: _handle_secret_keep(b, i, arg),
    "secret_hold_yes": lambda b, i, a, arg, acc: _handle_secret_hold(b, i, a, arg),
    "secret_hold_no": lambda b, i, a, arg, acc: _handle_secret_hold(b, i, a, arg),
    "secret_hold_pk": lambda b, i, a, arg, acc: _handle_secret_hold(b, i, a, arg),
    "secret_allow": lambda b, i, a, arg, acc: _handle_secret_request(b, i, a, arg),
    "secret_deny": lambda b, i, a, arg, acc: _handle_secret_request(b, i, a, arg),
    auto_update.APPLY_ACTION: lambda b, i, a, arg, acc: _handle_update_card(b, i, a, arg),
    auto_update.LATER_ACTION: lambda b, i, a, arg, acc: _handle_update_card(b, i, a, arg),
}

# Actions in ``_ACTIONS`` that only the owner may use.
_OWNER_ONLY_ACTIONS: frozenset[str] = frozenset({
    "sync_repo", "sync_git", "reboot_repo", "approve_deploy",
    "secret_forget", "secret_replace", "secret_keep", "secret_hold_yes",
    "secret_hold_no", "secret_hold_pk", "secret_allow", "secret_deny",
    auto_update.APPLY_ACTION, auto_update.LATER_ACTION,
    peer_questions.RUN_ACTION, peer_questions.DECLINE_ACTION,
})


async def _settle_secret_row(
    interaction: discord.Interaction, custom_id: str, line: str,
) -> None:
    """Note what a button did and take its row away, leaving the report's other rows."""
    message = interaction.message
    await interaction.edit_original_response(
        content=f"{message.content}\n{line}"[:2000],
        view=_message_without_row(message, custom_id),
    )


# What _secret_vault_call returns once it has told the owner the file is broken.
# Not None: pop_request answers None for a request that is simply gone.
_VAULT_FAILED = object()


async def _secret_vault_call(interaction: discord.Interaction, fn, *args):
    """Run a vault call off the loop. A broken file is reported, and returns _VAULT_FAILED."""
    try:
        return await asyncio.to_thread(fn, *args)
    except vault.VaultUnavailable:
        await settle(interaction, "The secret vault file can't be read, so nothing changed.")
        return _VAULT_FAILED


async def _handle_secret_forget(bot: ClaudeBot, interaction: discord.Interaction, name: str) -> None:
    gone = await _secret_vault_call(interaction, vault.forget, name)
    if gone is _VAULT_FAILED:
        return
    line = f"Forgot `{name}`." if gone else f"`{name}` was already gone."
    await _settle_secret_row(interaction, f"secret_forget:{name}", line)


async def _handle_secret_replace(bot: ClaudeBot, interaction: discord.Interaction, arg: str) -> None:
    old, _, new = arg.partition("|")
    done = await _secret_vault_call(interaction, vault.replace, old, new)
    if done is _VAULT_FAILED:
        return
    line = f"`{old}` now holds the new value." if done else f"`{old}` or `{new}` is gone, so nothing changed."
    await _settle_secret_row(interaction, f"secret_replace:{arg}", line)


async def _handle_secret_keep(bot: ClaudeBot, interaction: discord.Interaction, name: str) -> None:
    await _settle_secret_row(interaction, f"secret_keep:{name}", f"Kept both, the new one as `{name}`.")


_HOLD_CHOICES = {"secret_hold_yes": "yes", "secret_hold_no": "no", "secret_hold_pk": "pk"}


async def _handle_secret_hold(
    bot: ClaudeBot, interaction: discord.Interaction, action: str, hold_id: str,
) -> None:
    text, rows = await secret_door.resolve_hold(bot, hold_id, _HOLD_CHOICES[action])
    await interaction.edit_original_response(content=text, view=_buttons_to_view(rows))


async def _handle_secret_request(
    bot: ClaudeBot, interaction: discord.Interaction, action: str, token: str,
) -> None:
    """Allow or Deny a session's /secret request. The token outlives a restart."""
    req = await _secret_vault_call(interaction, vault.pop_request, token)
    if req is _VAULT_FAILED:
        return
    waiting.notify_changed()
    if req is None:
        await interaction.edit_original_response(content="That request is gone.", view=None)
        return
    name, repo, channel_id = req["name"], req["repo"], req["channel_id"]
    if action == "secret_deny":
        await interaction.edit_original_response(
            content=f"Denied: {repo} does not get `{name}`.", view=None,
        )
        return
    granted = await _secret_vault_call(interaction, vault.grant, name, repo)
    if granted is _VAULT_FAILED:
        return
    if not granted:
        await interaction.edit_original_response(content=f"`{name}` no longer exists.", view=None)
        return
    chain = bot._store.get_autopilot_chain_meta(req.get("session_id"))
    if chain and chain.get("status") in ("running", "paused"):
        await interaction.edit_original_response(
            content=f"Allowed: {repo} can use `{name}`, from its next session on.", view=None,
        )
        return
    await interaction.edit_original_response(content=f"Allowed: {repo} can use `{name}`.", view=None)
    await bot._replay_to_thread(
        channel_id,
        f"The owner allowed your request: ${name} is now in your environment. Carry on.",
        repo_name=repo, source="secret_allow", is_owner=True,
        user_id=str(interaction.user.id), user_name=interaction.user.display_name,
    )


async def _handle_update_card(
    bot: ClaudeBot, interaction: discord.Interaction, action: str, sha: str,
) -> None:
    """Apply update or Later on an auto-update card. The owner gate is in ``handle``."""
    card = interaction.message.content if interaction.message else ""

    async def note(line: str, view: discord.ui.View | None = None) -> None:
        await interaction.edit_original_response(content=f"{card}\n{line}"[:2000], view=view)

    if action == auto_update.LATER_ACTION:
        await note("Left for later. Apply stays on this card.", _buttons_to_view(
            [[ButtonSpec("Apply update", f"{auto_update.APPLY_ACTION}:{sha}")]],
        ))
        return
    if bot._notifier is None:
        await settle(interaction, "The bot is still starting. Try again in a moment.")
        return
    try:
        outcome = await auto_update.apply_update(bot._runner, bot._notifier, sha)
    except Exception:
        log.exception("Auto-update: apply failed")
        await settle(interaction, "The update could not be applied. Check the log.")
        return
    if outcome.keep_buttons:
        await settle(interaction, outcome.message)
        return
    try:
        await note(outcome.message)
    except Exception:
        # The commit has landed or the card is settled either way. A failed
        # edit must not stop the reboot that goes with a landed commit.
        log.warning("Auto-update: could not edit the card", exc_info=True)
    if outcome.applied:
        await auto_update.finish_update(
            bot._runner, bot._notifier, outcome.n_commits, outcome.latest_msg,
        )


def _record_tap(
    interaction: discord.Interaction, access: AccessResult, *,
    label: str | None = None, stale: bool = False,
) -> None:
    """Log a tap. The words on a button are the bot's or a session's, so the
    label goes in ``data`` and the body stays empty."""
    if not event_log.active():
        return
    try:
        raw = interaction.data or {}
        custom_id = str(raw.get("custom_id") or "")
        message = interaction.message
        if label is None:
            label = next(
                (item.label for row in getattr(message, "components", None) or []
                 for item in getattr(row, "children", None) or []
                 if getattr(item, "custom_id", None) == custom_id
                 and getattr(item, "label", None)), None)
        data: dict = {"callback": custom_id}
        if label:
            data["label"] = label
        if raw.get("values"):  # a select menu: the options picked, never typed
            data["values"] = list(raw["values"])
        if stale:
            data["stale"] = True
        event_log.record("tap", str(interaction.channel_id), actor=person(access.is_owner),
                         message_id=str(message.id) if message else None, data=data)
    except Exception:
        event_log.warn("tap", "could not record a tap", exc_info=True)


async def handle(bot: ClaudeBot, interaction: discord.Interaction) -> None:
    """Handle button/select/modal interactions (persistent views)."""
    btn_access = bot._check_access(
        interaction.user.id, channel_id=str(interaction.channel_id),
    )
    if not btn_access.allowed:
        await interaction.response.send_message("Unauthorized", ephemeral=True)
        return

    custom_id = interaction.data.get("custom_id", "") if interaction.data else ""
    if not custom_id.startswith("choice:"):  # logged with its label, see the handler
        _record_tap(interaction, btn_access)

    # --- Select menu: repo switch (owner only). A long repo list is split
    # across several menus, ids repo_switch_select:<n> ---
    if custom_id == "repo_switch_select" or custom_id.startswith("repo_switch_select:"):
        await _handle_repo_switch(bot, interaction, btn_access)
        return

    # --- Ark dashboard buttons (ark:new_repo, ark:refresh, ark:stop_all) ---
    if custom_id.startswith("ark:"):
        from bot.discord.wizard import handle_ark_button
        await handle_ark_button(bot, interaction, custom_id)
        return

    # --- Repo setup wizard buttons (wizard:add:*, wizard:create:*) ---
    if custom_id.startswith("wizard:"):
        from bot.discord.wizard import handle_wizard_button
        await handle_wizard_button(bot, interaction, custom_id)
        return

    # --- Multi-account auth panel
    # (auth:login:<i>, auth:snooze:<i>, auth:sync, auth:refresh) ---
    if custom_id.startswith("auth:"):
        from bot.discord.wizard import handle_auth_button
        await handle_auth_button(bot, interaction, custom_id)
        return

    parts = custom_id.split(":", 1)
    if len(parts) != 2:
        # Every custom_id we emit is "<action>:<id>".  Anything else is a
        # button from a build that no longer matches this one — say so
        # rather than dropping the tap on the floor.
        log.warning("Unroutable custom_id %r in #%s", custom_id,
                    getattr(interaction.channel, "name", "?"))
        await settle(interaction, "This button is from an older version of the bot and no longer works.")
        return

    action, instance_id = parts

    # --- Orchestrator: Resume parent after child finalize callback ---
    # custom_id format: orch_resume:<token>. The token looks up the
    # synthesized child-summary prompt in the payload store; we feed it
    # back into THIS thread (the parent) with source="callback_resume"
    # so the wave-cap counter is NOT reset.
    if action == "orch_resume":
        await interaction.response.defer()
        from bot.discord.orchestrator import pop_resume_payload
        token = instance_id  # second segment is the payload token
        synth_prompt = pop_resume_payload(bot, token)
        waiting.notify_changed()
        if synth_prompt is None:
            try:
                await interaction.followup.send(
                    "Resume payload expired or already consumed.", ephemeral=True,
                )
            except Exception:
                pass
            return
        # Strip the button from the original message so it can't be tapped
        # twice (Discord buttons are durable until the message is edited).
        try:
            await interaction.message.edit(view=None)
        except Exception:
            pass
        channel_id = str(interaction.channel_id)
        await bot._replay_to_thread(channel_id, synth_prompt, source="callback_resume")
        return
    # --- /choices: a tap answers the card's question (choice:<iid>:<n>) ---
    # Ahead of _ACTIONS and the owner-only check on purpose: anyone allowed in
    # this thread may answer, and the answer runs with the tapper's own access.
    if action == "choice":
        await _handle_choice_tap(bot, interaction, instance_id, btn_access)
        return
    log.info("Discord button %s:%s in #%s", action, instance_id[:12], getattr(interaction.channel, "name", "?"))

    # --- Quick Task modal (must send modal as initial response, NOT defer) ---
    if action == "quick_task":
        if not btn_access.is_owner:
            await interaction.response.send_message("Owner only.", ephemeral=True)
            return
        modal = QuickTaskModal(bot, instance_id, btn_access)
        await interaction.response.send_modal(modal)
        return

    # --- Rename a stored secret (a modal must be the initial response too) ---
    if action == "secret_rename":
        if not btn_access.is_owner:
            await interaction.response.send_message("Owner only.", ephemeral=True)
            return
        await interaction.response.send_modal(SecretRenameModal(bot, instance_id, custom_id))
        return

    # --- Mode selection in new thread welcome embed ---
    if action == "mode_set" and instance_id in VALID_MODES:
        await _handle_mode_set(bot, interaction, instance_id, btn_access)
        return

    # --- Effort selection in new thread welcome embed ---
    if action == "effort_set" and instance_id in VALID_EFFORTS:
        await _handle_effort_set(bot, interaction, instance_id, btn_access)
        return

    try:
        await interaction.response.defer()
    except discord.NotFound:
        # 10062 Unknown interaction — the 3s ack window already closed (Discord
        # showed the user "interaction failed"). Nothing to recover; bail quietly
        # instead of raising an unhandled exception.
        log.debug("interaction %s expired before defer", custom_id)
        return
    except discord.InteractionResponded:
        pass  # already acked elsewhere (e.g. double-dispatch) — continue

    handler = _ACTIONS.get(action)
    if handler is not None:
        if action in _OWNER_ONLY_ACTIONS and not btn_access.is_owner:
            await interaction.followup.send("Owner only.", ephemeral=True)
            return
        await handler(bot, interaction, action, instance_id, btn_access)
        return

    # --- Generic query button dispatch (plan, build, review, etc.) ---
    channel_id = str(interaction.channel_id)
    source_msg_id = str(interaction.message.id) if interaction.message else None

    is_query = action in _QUERY_ACTIONS

    # Build ctx early so the usage-limit gate can see user info.
    lookup = bot._forums.thread_to_project(channel_id)
    t_info = lookup[1] if lookup else None
    ctx = bot._ctx(channel_id, session_id=t_info.session_id if t_info else None,
                    thread_info=t_info, access_result=btn_access)
    ctx.user_id = str(interaction.user.id)
    ctx.user_name = interaction.user.display_name

    # Usage-limit gate: during throttle windows, offer Run/Queue/Cancel
    # before spawning a Claude session.  Skipped when an instance is
    # already running on the channel — the existing pending UI
    # (Steer/Cancel) owns the mid-run case, and the gate would hide it.
    if is_query:
        from bot.engine.commands import _get_channel_lock as _peek_channel_lock
        if not _peek_channel_lock(channel_id).locked():
            handled = await bot._offer_usage_limit_choice_for_callback(
                ctx, action, instance_id, source_msg_id,
            )
            if handled:
                return

    # Cosmetic side-effects flip the thread to "active" — do this only
    # after we've decided the query is actually going to run.
    if is_query:
        bot._cancel_sleep(channel_id)
        asyncio.create_task(bot._clear_thread_sleeping(interaction.channel))
        asyncio.create_task(bot._set_thread_active_tag(interaction.channel, True))
        asyncio.create_task(bot._refresh_dashboard())

    if t_info:
        bot._forums.attach_session_callbacks(ctx, t_info, channel_id)

    # Acquire channel lock for query actions to prevent concurrent spawns
    # (matches the serialization in _run_query for text messages).
    # Mid-run button taps register an interactive Queued entry with Steer/Cancel.
    if is_query:
        from bot.engine.commands import (
            _finish_pending_on_acquire, _get_channel_lock,
            _enqueue_with_pending_ui,
        )
        lock = _get_channel_lock(channel_id)
        # Buttons trigger callbacks rather than raw prompts — capture the
        # callback args in structured fields so Steer can re-dispatch without
        # string encoding.  ``_enqueue_with_pending_ui`` no-ops when the lock
        # is free.
        pending = await _enqueue_with_pending_ui(
            ctx, "",
            callback_action=action,
            callback_instance_id=instance_id,
            callback_source_msg_id=source_msg_id,
        )
        async with lock:
            if await _finish_pending_on_acquire(ctx, pending):
                return
            try:
                await commands.handle_callback(ctx, action, instance_id, source_msg_id)
            finally:
                await bot._after_turn(ctx, channel_id, pending_thread=True)
    else:
        try:
            await commands.handle_callback(ctx, action, instance_id, source_msg_id)
        finally:
            bot._forums.persist_ctx_settings(ctx)
            if action.startswith("mode_"):
                asyncio.create_task(bot._refresh_dashboard())
                # Refresh forum tag immediately so the mode tag matches the
                # toggle without waiting for the next run to finish.
                asyncio.create_task(bot._try_apply_tags_after_run(channel_id))


# --- Individual handlers ---


async def _strip_choice_row(interaction: discord.Interaction) -> None:
    """Take the /choices row off the tapped card, leaving its other rows."""
    message = interaction.message
    if message is None:
        return
    try:
        view = view_without_rows(message, choices_mod.CHOICE_PREFIX)
        if view is not _UNCHANGED:
            await interaction.edit_original_response(view=view)
    except Exception:
        log.debug("Could not strip choice row", exc_info=True)


async def _handle_choice_tap(
    bot: ClaudeBot, interaction: discord.Interaction, arg: str,
    btn_access: AccessResult,
) -> None:
    """A tap on a /choices button: send its label as the tapper's next message.

    The label is looked up in the stored offer (the id holds only its index),
    and claimed with no await in between, so a double tap runs once. The turn
    goes through ``commands.on_text`` like typed text: usage gate, budget gate,
    rate limit, channel lock and Queued card all apply. Guest bookkeeping runs
    as for a typed message, so a guest's tap keeps the thread confined.
    """
    instance_id, _, idx_raw = arg.rpartition(":")
    try:
        idx = int(idx_raw)
    except ValueError:
        idx = -1
    try:
        await interaction.response.defer()
    except discord.NotFound:
        return
    except discord.InteractionResponded:
        pass
    channel_id = str(interaction.channel_id)
    msg_id = str(interaction.message.id) if interaction.message else None
    offer, label = choices_mod.claim_for_tap(
        bot._store, channel_id, instance_id, idx, msg_id=msg_id,
    )
    await _strip_choice_row(interaction)
    if offer is None or label is None:
        _record_tap(interaction, btn_access, stale=True)
        try:
            await interaction.followup.send(choices_mod.STALE_TAP_TEXT, ephemeral=True)
        except Exception:
            pass
        return
    choices_mod.record(
        "tapped", channel_id=channel_id, instance_id=instance_id,
        repo=offer.get("repo"), index=idx,
        seconds=choices_mod._age(offer),
    )
    _record_tap(interaction, btn_access, label=label)  # before the line it causes
    name = discord.utils.escape_mentions(
        discord.utils.escape_markdown(interaction.user.display_name))
    shown = discord.utils.escape_mentions(discord.utils.escape_markdown(label))
    try:
        await send_line(
            interaction.channel, f"{name} picked: **{shown}**", silent=True,
            allowed_mentions=discord.AllowedMentions.none(),
        )
    except Exception:
        log.debug("Could not post the picked line", exc_info=True)

    lookup = bot._forums.thread_to_project(channel_id)
    t_info = lookup[1] if lookup else None
    repo_name = None
    if lookup and lookup[0].repo_name != "_default":
        repo_name = lookup[0].repo_name
    if t_info is not None:
        bot._track_thread_user(t_info, interaction.user.id)
    ctx = bot._ctx(
        channel_id, session_id=t_info.session_id if t_info else None,
        repo_name=repo_name, thread_info=t_info, access_result=btn_access,
        source="choice_tap",
    )
    ctx.user_id = str(interaction.user.id)
    ctx.user_name = interaction.user.display_name
    ctx.inbound_logged = True  # the tap is what started this turn
    if t_info is not None:
        bot._forums.attach_session_callbacks(ctx, t_info, channel_id)
    bot._cancel_sleep(channel_id)
    asyncio.create_task(bot._clear_thread_sleeping(interaction.channel))
    asyncio.create_task(bot._set_thread_active_tag(interaction.channel, True))
    asyncio.create_task(bot._refresh_dashboard())
    try:
        await commands.on_text(ctx, choices_mod.tap_text(offer, idx, label))
    finally:
        await bot._after_turn(ctx, channel_id)


async def _handle_watch_stop(
    bot: ClaudeBot, interaction: discord.Interaction, watch_id: str,
) -> None:
    """Stop watching a job. Disarming leaves the job itself alone: it only
    means "stop resuming me when it ends"."""
    watch = bot._store.get_watch(watch_id)
    if watch is None:
        # Strip the button too: Discord keeps components live until the
        # message is edited, so leaving it means a tap that keeps failing.
        try:
            await interaction.message.edit(view=None)
        except Exception:
            log.debug("watch stop stale-button strip failed", exc_info=True)
        await settle(interaction, "That watch has already finished or been stopped.")
        return
    bot._store.delete_watch(watch.id)
    label = watch.label or (f"pid {watch.pid}" if watch.pid else "the job")
    log.info("Watch %s stopped by user in thread %s", watch.id, watch.channel_id)
    try:
        await interaction.message.edit(
            content=f"\u23f9 Stopped watching **{label}** \u2014 the job itself is untouched.",
            view=None,
        )
    except Exception:
        log.debug("watch stop edit failed", exc_info=True)
    # The thread is no longer busy, so let the ordinary tag/idle rules
    # resume: without this it keeps the "active" tag it was holding.
    try:
        from bot.discord import tags
        await tags.try_apply_tags_after_run(bot, str(interaction.channel_id))
    except Exception:
        log.debug("watch stop tag refresh failed", exc_info=True)


async def _handle_fleet(
    bot: ClaudeBot, interaction: discord.Interaction, action: str, token: str,
) -> None:
    """Fleet ship roster (Confirm / Cancel)."""
    from bot.discord import fleet
    await fleet.handle_fleet_button(bot, interaction, action, token)


async def _handle_new_repo_select(
    bot: ClaudeBot, interaction: discord.Interaction, btn_access: AccessResult,
) -> None:
    """Same picker as the new_repo buttons, as Select menus, used once the
    repos outgrow one View of buttons. The repo is the selected value."""
    values = interaction.data.get("values", []) if interaction.data else []
    if values:
        await _handle_new_repo(bot, interaction, values[0], btn_access)


async def _handle_sync_cli(
    bot: ClaudeBot, interaction: discord.Interaction, repo_name: str,
) -> None:
    """Sync CLI sessions into threads (control room button)."""
    created, populated = await bot._forums.sync_cli_sessions(3)
    parts_msg = []
    if created:
        parts_msg.append(f"Created {len(created)} threads")
    if populated:
        parts_msg.append(f"Updated {len(populated)} threads")
    if not parts_msg:
        parts_msg.append("No sessions found")
    await interaction.followup.send(
        f"Synced `{repo_name}`: " + ", ".join(parts_msg), ephemeral=True,
    )


async def _handle_refresh_control(
    bot: ClaudeBot, interaction: discord.Interaction, repo_name: str,
) -> None:
    await bot._forums.refresh_control_room(repo_name)
    await interaction.followup.send("Refreshed.", ephemeral=True)


async def _handle_refresh_user_control(
    bot: ClaudeBot, interaction: discord.Interaction,
) -> None:
    await bot._forums.refresh_user_control_room(str(interaction.user.id))
    await interaction.followup.send("Refreshed.", ephemeral=True)


async def _handle_cancel_cooldown(
    bot: ClaudeBot, interaction: discord.Interaction, instance_id: str,
) -> None:
    """Cancel a cooldown auto-retry (lightweight, no channel lock needed)."""
    inst = bot._store.get_instance(instance_id)
    if not (inst and inst.cooldown_retry_at):
        await interaction.followup.send("No pending auto-retry.", ephemeral=True)
        return
    inst.cooldown_retry_at = None
    inst.cooldown_channel_id = None
    bot._store.update_instance(inst)
    # Edit the cooldown message in-place, removing the button
    try:
        await interaction.message.edit(content="Auto-retry cancelled.", view=None)
    except Exception:
        await interaction.followup.send("Auto-retry cancelled.")


async def _handle_hold_merge(
    bot: ClaudeBot, interaction: discord.Interaction, instance_id: str,
) -> None:
    """Hold an auto-merge veto (lightweight, no channel lock needed)."""
    if not bot._store.hold_scheduled_merge(instance_id):
        await interaction.followup.send(
            "No pending auto-merge to hold (already merged or cancelled).",
            ephemeral=True,
        )
        return
    waiting.notify_changed()
    try:
        await interaction.message.edit(
            content="Auto-merge held \u2014 merge manually with the Merge "
            "button or `/merge` when you're ready.",
            view=None,
        )
    except Exception:
        await interaction.followup.send("Auto-merge held.", ephemeral=True)


async def _handle_pending_action(
    bot: ClaudeBot,
    interaction: discord.Interaction,
    action: str,
    pending_id: str,
    btn_access: AccessResult,
) -> None:
    """Dispatch Steer / Cancel taps on a Queued embed.

    Steer: kill the currently-running instance, wait for finalize, then
    re-spawn the pending prompt (or re-invoke the pending callback) with
    a steering header prepended so Claude knows the prior turn was
    interrupted.  Idempotent: second taps no-op via handled_by_steer.

    Cancel: mark as cancelled and delete the embed.  The lock-holder's
    post-lock path sees ``cancelled`` and skips execution.
    """
    from bot.engine import commands as commands_mod
    from bot.engine import pending as pending_mod
    from bot.engine.commands import _get_channel_lock, _execute_query

    pending = pending_mod.get(pending_id)
    if not pending:
        # Already processed (e.g., prior run finished and lock-holder dequeued
        # it before the tap arrived). Best-effort clean-up of the embed.
        try:
            msg = interaction.message
            if msg:
                await msg.delete()
        except Exception:
            pass
        await interaction.followup.send(
            "This pending prompt is no longer active.", ephemeral=True,
        )
        return

    if action == "cancel_pending":
        pending.cancelled = True
        try:
            if pending.message_id:
                await bot.messenger.delete_message(
                    pending.channel_id, pending.message_id,
                )
        except Exception:
            pass
        pending_mod.clear(pending_id)
        return

    # --- Steer ---
    if pending.handled_by_steer:
        return  # second tap
    if not bot._runner.provider.supports_steer:
        await interaction.followup.send(
            "Steer isn't supported by the current provider.", ephemeral=True,
        )
        return

    pending.handled_by_steer = True
    # Update the embed to show progress
    try:
        if pending.message_id:
            await bot.messenger.edit_text(
                pending.channel_id, pending.message_id,
                "Steering current run…", None,
            )
    except Exception:
        pass

    # Resolve the live active instance at tap-time rather than trusting the
    # snapshot taken when pending was enqueued.  With queue depth > 1, the
    # original lock-holder may have already finished and a newer run (from an
    # earlier-queued pending) could be holding the lock now — we want to kill
    # whoever is running right now, not the stale reference.
    live_active = (
        bot._runner.active_instance_for_session(pending.session_id)
        or pending.active_instance_id
    )
    if live_active:
        try:
            outcome = await bot._runner.kill_and_wait(live_active, reason="steer")
            # FORCE_CLEARED: lifecycle was wedged and never ran finalize, so
            # the instance stays in RUNNING status. Flip it manually before
            # the replacement run starts — otherwise stale RUNNING state
            # confuses dashboards and channel-lock recovery.
            from bot.claude.types import InstanceStatus, KillOutcome
            if outcome == KillOutcome.FORCE_CLEARED:
                stuck_inst = bot._store.get_instance(live_active)
                if stuck_inst and stuck_inst.status == InstanceStatus.RUNNING:
                    stuck_inst.status = InstanceStatus.KILLED
                    stuck_inst.finished_at = datetime.now(timezone.utc).isoformat()
                    bot._store.update_instance(stuck_inst, critical=True)
        except Exception:
            log.exception("kill_and_wait failed during Steer")

    # Delete the "Steering..." message so the real run can render clean progress
    try:
        if pending.message_id:
            await bot.messenger.delete_message(
                pending.channel_id, pending.message_id,
            )
    except Exception:
        pass

    channel_id = pending.channel_id
    lookup = bot._forums.thread_to_project(channel_id)
    t_info = lookup[1] if lookup else None
    # Carry the thread's bound repo into the steered query — without this, the
    # engine falls through to store.get_active_repo() and silently runs the
    # steered prompt against whichever repo the user last switched to. See
    # bot.engine.commands._run_query: when ctx.repo_name is None on a forum
    # thread, the rebind guard refuses the query with an explicit error.
    repo_name = lookup[0].repo_name if lookup else None
    # A guest's queued prompt runs as the guest even when the owner taps Steer:
    # the words are theirs, whoever pressed the button.
    run_access = btn_access if pending.is_owner else bot._guest_access(pending.user_id, channel_id)
    ctx = bot._ctx(channel_id,
                   session_id=t_info.session_id if t_info else pending.session_id,
                   repo_name=repo_name,
                   thread_info=t_info, access_result=run_access,
                   source=pending.source or "system")
    ctx.user_id = pending.user_id or str(interaction.user.id)
    ctx.user_name = pending.user_name or interaction.user.display_name
    if t_info:
        bot._forums.attach_session_callbacks(ctx, t_info, channel_id)

    # Dispatch: re-run the pending payload. Two flavors:
    #   1. Raw user prompt → prepend STEER_HEADER and run as a query
    #   2. Structured callback → re-invoke the original button handler
    #      (can't easily steer a callback — just rerun it)
    lock = _get_channel_lock(channel_id)
    async with lock:
        try:
            pending_mod.clear(pending_id)
            # Last-chance cancel check: user may have tapped Cancel during
            # kill_and_wait.  Once Steer fires we've already killed the prior
            # run, but we can still honor the cancel by not dispatching.
            if pending.cancelled:
                return
            if pending.callback_action and pending.callback_instance_id:
                await commands_mod.handle_callback(
                    ctx,
                    pending.callback_action,
                    pending.callback_instance_id,
                    pending.callback_source_msg_id,
                )
            else:
                steered = f"{pending_mod.STEER_HEADER}\n\n{pending.prompt_text}"
                # Double-checked locking mirror from commands._run_query
                if not ctx.session_id and ctx.resolve_session_id is not None:
                    fresh = ctx.resolve_session_id()
                    if fresh:
                        ctx.session_id = fresh
                await _execute_query(ctx, steered)
        finally:
            # Always run cleanup, including after cancel-early-return: the
            # prior task was killed so the thread is idle and needs its sleep
            # timer (re)scheduled and tags refreshed.
            await bot._after_turn(ctx, channel_id, pending_thread=True)


async def _handle_usage_action(
    bot: ClaudeBot,
    interaction: discord.Interaction,
    action: str,
    qid: str,
) -> None:
    """Dispatch Run / Queue / Cancel clicks from the usage-limit gate."""
    msg = interaction.message

    # "Already resolved" paths never overwrite the message content — the
    # winning path (auto-fire, another click) has already rendered the
    # correct final state.  We only edit the message when THIS click wins.

    if action == "usage_cancel":
        removed = await bot._usage_queue_remove(qid)
        if removed:
            if removed.get("source") in ("spawn_dispatch", "parent_reply"):
                # The weekly brake held a child's turn. Without it the child
                # never reports, so its wave must hear that it is not coming.
                parent = bot._stamp_brake_time(removed["channel_id"], "held_cancelled_at")
                if parent:
                    from bot.discord import orchestrator
                    asyncio.create_task(orchestrator.evaluate_wave_now(bot, parent))
            from bot.discord.attachments import unlink_image_paths
            unlink_image_paths(removed.get("image_paths", []), site="cancel")
            if msg:
                try:
                    await msg.edit(content="Cancelled.", view=None)
                except Exception:
                    pass
        else:
            await interaction.followup.send(
                "This prompt was already resolved.", ephemeral=True,
            )
        return

    if action == "usage_queue":
        updated = await bot._usage_queue_update(qid, status="queued")
        if not updated:
            await interaction.followup.send(
                "This prompt was already resolved.", ephemeral=True,
            )
            return
        from bot.discord.usage_notifier import next_window_end_utc
        unlock_ts = int(next_window_end_utc().timestamp())
        # Show which button was queued so users skimming a thread can tell
        # stacked entries apart.  Text prompts use the generic "Queued".
        if updated.get("type") == "callback":
            queued_label = f"{action_label(updated.get('action', ''))} queued"
        else:
            queued_label = "Queued"
        if msg:
            try:
                await msg.edit(
                    content=f"⏸ {queued_label} — will run at <t:{unlock_ts}:t>.",
                    view=None,
                )
            except Exception:
                pass
        return

    # action == "usage_run"
    if bot._runner.is_draining and any(
        e.get("qid") == qid and replay_queue.is_brake(e) for e in bot._read_usage_queue()
    ):
        # A restart is waiting for the sessions to end and would refuse this
        # start. The entry is safe in the file.
        await interaction.followup.send(
            "The bot is about to restart. Tap Run now again after it.", ephemeral=True,
        )
        return
    removed = await bot._usage_queue_remove(qid)
    if not removed:
        await interaction.followup.send(
            "This prompt was already resolved.", ephemeral=True,
        )
        return

    # That removal ended the reaper's queue exemption for this entry's
    # uploads, and there are Discord round-trips between here and the replay.
    # Restart their retention clock before awaiting anything, or a sweep
    # landing in that gap can delete a picture this click just promised to
    # look at.
    from bot.discord.attachments import prepare_replayed_prompt, refresh_image_retention
    refresh_image_retention(removed.get("image_paths", []))

    if msg:
        try:
            await msg.edit(content="Running now…", view=None)
        except Exception:
            pass

    channel_id = removed["channel_id"]
    # Held by the weekly brake: this tap starts this one piece of work, whatever
    # the brake says, and is no consent for the usage gate.
    held = replay_queue.waits_for_brake(removed)
    if held:
        log.info("Usage brake: Run now on %s in %s", qid, channel_id)
        bot._stamp_brake_time(channel_id, "brake_released_at")
    else:
        # Quiet the gate for this thread for the rest of the throttle window:
        # one Run Now click consents to bypass everything until the window ends.
        from bot.discord.usage_notifier import next_window_end_utc
        bot._usage_gate_bypass[channel_id] = next_window_end_utc()

    # Dispatch by entry type.  Callback entries replay the original button
    # action via _replay_callback (no images involved).  Text entries replay
    # the prompt, re-arming the retention clock on whatever uploads it still
    # references — see prepare_replayed_prompt.
    if removed.get("type", "text") == "callback":
        asyncio.create_task(bot._replay_callback(removed))
    elif removed.get("type") == "chain":
        asyncio.create_task(bot._replay_chain(removed))
    else:
        prompt = removed["prompt"]
        repo_name = removed.get("repo_name")
        image_paths = removed.get("image_paths", [])

        async def _run_replay() -> None:
            cleaned = prepare_replayed_prompt(prompt, image_paths)
            try:
                await bot._replay_to_thread(
                    channel_id, cleaned, repo_name=repo_name,
                    is_owner=removed.get("is_owner"), user_id=removed.get("user_id"),
                    user_name=removed.get("user_name"),
                    source=replay_queue.replay_source(removed), owner_started=held,
                )
            except Exception:
                # Fire-and-forget: without this the traceback is swallowed as
                # an unretrieved task exception and Run Now just does nothing.
                log.exception("Run Now replay failed for %s", channel_id)

        # No cleanup here on purpose.  This used to unlink the upload when
        # _replay_to_thread returned — which also happens when the run is
        # KILLED mid-read by a Steer, so the replacement run inherited a
        # transcript pointing at a file deleted a second earlier.  The
        # retention reaper owns these files now.
        # Fire-and-forget so the interaction handler returns promptly; the
        # lock inside _replay_to_thread serializes any concurrent spawn.
        asyncio.create_task(_run_replay())


async def _handle_repo_switch(
    bot: ClaudeBot, interaction: discord.Interaction, btn_access: AccessResult,
) -> None:
    if not btn_access.is_owner:
        await interaction.response.send_message("Owner only", ephemeral=True)
        return
    values = interaction.data.get("values", []) if interaction.data else []
    if values:
        repo_name = values[0]
        current, _ = bot._store.get_active_repo()
        if repo_name == current:
            await interaction.response.edit_message(
                content=f"**{repo_name}** is already active.", view=None,
            )
        elif bot._store.switch_repo(repo_name):
            _, path = bot._store.get_active_repo()
            await interaction.response.edit_message(
                content=f"Switched to **{repo_name}**: `{path}`", view=None,
            )
        else:
            await interaction.response.edit_message(
                content=f"Repo '{repo_name}' not found.", view=None,
            )


def _thread_settings(bot: ClaudeBot, thread_id: str) -> tuple[ThreadInfo | None, str, str]:
    """The thread's state, and its effective mode and effort.

    Read from the thread (falling back to the deployment default), never from
    the welcome embed's field labels: an embed posted before the Effort field
    existed, or one whose label wording changed, would otherwise rebuild the
    buttons on the wrong value.
    """
    lookup = bot._forums.thread_to_project(thread_id)
    info = lookup[1] if lookup else None
    mode = (info.mode if info else None) or bot._store.mode
    effort = (info.effort if info else None) or bot._store.effort
    return info, mode, effort


async def _redraw_session_controls(
    interaction: discord.Interaction, mode: str, effort: str,
) -> None:
    """Show *mode* and *effort* on the welcome embed and its buttons."""
    if not (interaction.message and interaction.message.embeds):
        await interaction.response.defer()
        return
    embed = interaction.message.embeds[0]
    embed.color = discord.Color(MODE_COLOR.get(mode, 0x5865F2))
    for name, value in (("Mode", mode_name(mode)), ("Effort", effort_name(effort))):
        idx = next((i for i, f in enumerate(embed.fields) if f.name == name), None)
        if idx is None:
            embed.add_field(name=name, value=value, inline=True)
        else:
            embed.set_field_at(idx, name=name, value=value, inline=True)
    view = channels.session_controls_view(mode, effort)
    await interaction.response.edit_message(embed=embed, view=view)


async def _handle_mode_set(
    bot: ClaudeBot, interaction: discord.Interaction,
    target_mode: str, btn_access: AccessResult,
) -> None:
    if not btn_access.is_owner:
        target_mode = cap_mode(target_mode, btn_access.mode_ceiling)
    thread_id = str(interaction.channel_id)
    info, _, effort = _thread_settings(bot, thread_id)
    if info:
        info.mode = target_mode
        bot._forums.save_forum_map()
    elif btn_access.is_owner:
        bot._store.mode = target_mode
    await _redraw_session_controls(interaction, target_mode, effort)
    asyncio.create_task(bot._try_apply_tags_after_run(thread_id))
    log.info("Mode set to %s via welcome button", target_mode)


async def _handle_effort_set(
    bot: ClaudeBot, interaction: discord.Interaction,
    target_effort: str, btn_access: AccessResult,
) -> None:
    thread_id = str(interaction.channel_id)
    info, mode, _ = _thread_settings(bot, thread_id)
    if info:
        info.effort = target_effort
        bot._forums.save_forum_map()
    elif btn_access.is_owner:
        bot._store.effort = target_effort
    await _redraw_session_controls(interaction, mode, target_effort)
    log.info("Effort set to %s via welcome button", target_effort)


async def _handle_load_history(
    bot: ClaudeBot, interaction: discord.Interaction, cli_session_id: str,
) -> None:
    thread_id = str(interaction.channel_id)
    lookup = bot._forums.thread_to_project(thread_id)
    ch = interaction.channel
    if lookup and isinstance(ch, (discord.TextChannel, discord.Thread)):
        proj, info = lookup
        info.session_id = cli_session_id
        info.origin = "cli"
        bot._forums.save_forum_map()
        await bot._forums.populate_thread_history(
            ch, cli_session_id, thread_id,
            force=True, cli_label=True, messenger=bot.messenger,
        )
        log.info("Loaded CLI history %s into thread %s", cli_session_id[:12],
                 getattr(ch, "name", thread_id))
    try:
        await interaction.message.delete()
    except Exception:
        pass
    try:
        await interaction.delete_original_response()
    except Exception:
        pass


async def _handle_new_repo(
    bot: ClaudeBot, interaction: discord.Interaction,
    repo_name: str, btn_access: AccessResult,
) -> None:
    user_id = None
    user_name = None
    if not btn_access.is_owner:
        user_id = str(interaction.user.id)
        user_name = interaction.user.display_name
    else:
        uf = bot._resolve_user_forum_context(interaction)
        if uf:
            user_id, user_name = uf[0], uf[1]
    await bot._create_new_session(
        interaction, repo_name, redirect=True,
        user_id=user_id, user_name=user_name,
    )
    asyncio.create_task(bot._forums.refresh_control_room(repo_name))
    if user_id:
        asyncio.create_task(bot._forums.refresh_user_control_room(user_id))


async def _handle_resume_latest(
    bot: ClaudeBot, interaction: discord.Interaction, repo_name: str,
) -> None:
    proj = bot._forums.forum_projects.get(repo_name)
    if not proj or not proj.threads:
        await interaction.followup.send(
            "No sessions yet — start one with **New Session**.", ephemeral=True,
        )
        return
    latest_tid = max(
        (tid for tid, info in proj.threads.items()
         if info.session_id and tid != (proj.control_thread_id or "")),
        key=lambda t: int(t),
        default=None,
    )
    if not latest_tid:
        await interaction.followup.send(
            "No sessions yet — start one with **New Session**.", ephemeral=True,
        )
        return
    info = proj.threads[latest_tid]
    topic = info.topic or "session"
    await interaction.followup.send(
        f"Resuming: <#{latest_tid}> — {topic[:60]}", ephemeral=True,
    )
    try:
        thread = await bot.fetch_channel(int(latest_tid))
        if isinstance(thread, discord.Thread) and thread.archived:
            await thread.edit(archived=False)
    except Exception:
        pass


async def _handle_stop_all(
    bot: ClaudeBot, interaction: discord.Interaction,
    repo_name: str, btn_access: AccessResult,
) -> None:
    if not btn_access.is_owner:
        await interaction.followup.send("Owner only.", ephemeral=True)
        return
    from bot.claude.types import InstanceStatus
    instances = bot._store.list_instances()
    running = [i for i in instances if i.repo_name == repo_name
               and i.status == InstanceStatus.RUNNING]
    if not running:
        await interaction.followup.send("No running instances.", ephemeral=True)
        return
    count = len(running)
    await interaction.followup.send(
        f"Stopping {count} instance{'s' if count != 1 else ''}...", ephemeral=True,
    )
    from bot.engine.commands import stop_instances
    killed = await stop_instances(bot._store, bot._runner, running)
    asyncio.create_task(bot._forums.refresh_control_room(repo_name))
    asyncio.create_task(bot._refresh_dashboard())
    log.info("Stop all: killed %d/%d instances for %s", killed, count, repo_name)


async def _handle_sess_resume(
    bot: ClaudeBot, interaction: discord.Interaction,
    session_id: str, btn_access: AccessResult,
) -> None:
    from bot.engine import workflows

    topic = "session"
    repo_name = None
    session_list = await asyncio.to_thread(
        sessions_mod.scan_sessions, 10, bot._store.list_repos(),
    )
    for s in session_list:
        if s["id"] == session_id:
            topic = s["topic"]
            repo_name = s.get("project")
            break

    repo_name = repo_name or "_default"
    # Stamped so a guest's thread is recognised as theirs from its first run.
    creator = None if btn_access.is_owner else str(interaction.user.id)
    thread = await bot._forums.get_or_create_session_thread(
        repo_name, session_id, topic,
        user_id=creator, user_name=interaction.user.display_name if creator else None,
    )
    if thread:
        try:
            await interaction.delete_original_response()
        except Exception:
            pass
        asyncio.create_task(bot._send_redirect(thread))
        lookup_info = bot._forums.thread_to_project(str(thread.id))
        ti = lookup_info[1] if lookup_info else None
        ctx = bot._ctx(
            str(thread.id), session_id=session_id,
            repo_name=repo_name if repo_name != "_default" else None,
            thread_info=ti,
            access_result=btn_access,
        )
        ctx.user_id = str(interaction.user.id)
        ctx.user_name = interaction.user.display_name
        source_msg_id = str(interaction.message.id) if interaction.message else None
        await workflows.on_sess_resume(ctx, session_id, source_msg_id)


async def _handle_branch(
    bot: ClaudeBot, interaction: discord.Interaction,
    instance_id: str, btn_access: AccessResult,
) -> None:
    """Fork the session JSONL at this message and open a new thread there.

    The fork lives in the destination project dir keyed by the repo's CURRENT
    path (looked up via ``store.list_repos()``), so ``--resume`` works even if
    the instance's frozen ``repo_path`` has since been moved or renamed.
    """
    from bot import config
    from bot.engine import workflows
    from bot.claude.session_fork import (
        encode_project_path, fork_session, get_last_assistant_uuid,
    )

    inst = bot._store.get_instance(instance_id)
    if not inst:
        await interaction.followup.send("Instance not found.", ephemeral=True)
        return
    if not inst.session_id:
        await interaction.followup.send(
            "Can't branch — this instance has no session.", ephemeral=True,
        )
        return

    # Resolve the CURRENT repo path (instance.repo_path is frozen at creation
    # and may be stale if the user moved/re-registered the repo).
    repo_name = inst.repo_name or ""
    current_repo_path = bot._store.list_repos().get(repo_name) if repo_name else None
    repo_path = current_repo_path or inst.repo_path
    if not repo_path:
        await interaction.followup.send(
            "Can't branch — no repo path for this session.", ephemeral=True,
        )
        return

    dest_dir = config.CLAUDE_PROJECTS_DIR / encode_project_path(repo_path)
    src_path = dest_dir / f"{inst.session_id}.jsonl"
    if not src_path.exists():
        # Fall back to a global search (handles encoding mismatches, and a
        # session that lives under a non-primary account's projects root).
        found = await asyncio.to_thread(sessions_mod.find_session_file, inst.session_id)
        if not found:
            await interaction.followup.send(
                "Can't branch — source session file not found.", ephemeral=True,
            )
            return
        src_path = found
        # Write the fork beside its source. Sending it to the primary account
        # instead would strand it: sessions are pinned to the account that
        # started them, so --resume would look in the source's dir and miss.
        dest_dir = src_path.parent

    source_msg_id = str(interaction.message.id) if interaction.message else None
    target_uuid = inst.jsonl_uuid_by_msg_id.get(source_msg_id) if source_msg_id else None
    if not target_uuid:
        # Fallback: anchor at the most recent assistant uuid in the source.
        target_uuid = await asyncio.to_thread(get_last_assistant_uuid, src_path)
        if not target_uuid:
            await interaction.followup.send(
                "Can't branch — no fork point recorded.", ephemeral=True,
            )
            return

    fork_result = await asyncio.to_thread(fork_session, src_path, target_uuid, dest_dir)
    if not fork_result:
        await interaction.followup.send(
            "Branch failed — see bot logs for details.", ephemeral=True,
        )
        return
    new_session_id, _new_path = fork_result
    log.info(
        "Branched session %s -> %s at uuid %s",
        inst.session_id[:8], new_session_id[:8], target_uuid[:8],
    )

    # Build a topic for the new thread (60-char cap; emoji prefix stays well
    # under Discord's 100-char channel-name limit).
    base = (inst.summary or inst.prompt or "branched session").strip()
    first_line = base.splitlines()[0] if base else "branched"
    topic = f"\U0001f33f {first_line[:60]}"

    forum_repo_name = repo_name or "_default"
    creator = None if btn_access.is_owner else str(interaction.user.id)
    thread = await bot._forums.get_or_create_session_thread(
        forum_repo_name, new_session_id, topic, origin="branch",
        user_id=creator, user_name=interaction.user.display_name if creator else None,
    )
    if not thread:
        await interaction.followup.send(
            "Branch failed — couldn't create thread.", ephemeral=True,
        )
        return

    lookup_info = bot._forums.thread_to_project(str(thread.id))
    ti = lookup_info[1] if lookup_info else None
    if ti is not None:
        ti.branched_from = str(interaction.channel_id)
        bot._forums.save_forum_map()

    asyncio.create_task(bot._send_redirect(thread))
    ctx = bot._ctx(
        str(thread.id), session_id=new_session_id,
        repo_name=repo_name if repo_name else None,
        thread_info=ti,
        access_result=btn_access,
    )
    ctx.user_id = str(interaction.user.id)
    ctx.user_name = interaction.user.display_name

    try:
        await interaction.followup.send(
            f"\U0001f33f Branched into <#{thread.id}>.", ephemeral=True,
        )
    except Exception:
        pass

    await workflows.on_sess_resume(ctx, new_session_id, source_msg_id=None)


async def _handle_new_session(
    bot: ClaudeBot, interaction: discord.Interaction, btn_access: AccessResult,
) -> None:
    thread_id = str(interaction.channel_id)
    lookup = bot._forums.thread_to_project(thread_id)
    repo_name = lookup[0].repo_name if lookup else None
    user_id = None
    user_name = None
    if not btn_access.is_owner:
        user_id = str(interaction.user.id)
        user_name = interaction.user.display_name
        if not repo_name:
            cfg = load_access_config()
            ua = cfg.users.get(user_id)
            if ua and ua.repos:
                granted = [r for r in ua.repos if r in bot._forums.forum_projects]
                if granted:
                    repo_name = granted[0]
    else:
        uf = bot._resolve_user_forum_context(interaction)
        if uf:
            user_id, user_name = uf[0], uf[1]
            if not repo_name:
                repo_name = uf[2]
    if not repo_name:
        repo_name, _ = bot._store.get_active_repo()
    await bot._create_new_session(
        interaction, repo_name,
        user_id=user_id, user_name=user_name,
    )
    try:
        await interaction.delete_original_response()
    except Exception:
        pass


async def _handle_sync_git(
    bot: ClaudeBot, interaction: discord.Interaction, repo_name: str,
) -> None:
    """Bidirectional git sync, run by ``git_sync.sync_repo``."""
    from bot.engine import git_sync

    text, refresh = await git_sync.sync_repo(
        bot._store, bot._runner, repo_name, str(interaction.channel_id),
    )
    await interaction.followup.send(text, ephemeral=True)
    if refresh:
        # Refresh control room to reflect any version/ref changes
        asyncio.create_task(bot._forums.refresh_control_room(repo_name))
