"""Slash command registration for Discord bot."""

from __future__ import annotations

import asyncio
import logging
import time as _time
from pathlib import Path as _Path
from typing import TYPE_CHECKING

import discord
from discord import app_commands

from bot import vault
from bot.app_server.service import AppProblem
from bot.discord import access as access_mod
from bot.discord import channels
from bot.discord import inbound
from bot.discord import secret_door
from bot.discord.access import (
    load_access_config, check_user_access, has_any_access,
    effective_mode as access_effective_mode,
)
from bot.claude.types import InstanceStatus
from bot.discord.modals import SecretAddModal
from bot.discord.monitoring import monitor_setup
from bot.engine import commands, fresh_start, sandbox_cmds, schedules
from bot.engine import sessions as sessions_mod
from bot.platform.formatting import (
    EFFORT_USAGE, MODE_DISPLAY, VALID_MODES, format_age, model_suggestions,
    normalize_model, short_model_label,
)
from bot.store import history as history_mod
from bot.textutil import clip, match_name, parse_iso_utc
from bot.fsutil import atomic_write_json, read_repo_config

if TYPE_CHECKING:
    from bot.app_server.service import AppServer
    from bot.discord.bot import ClaudeBot

log = logging.getLogger(__name__)

_DISCORD_EPOCH_MS = 1420070400000


def _snowflake_age(snowflake_id: int) -> str:
    """Human-readable age from a Discord snowflake ID."""
    created_ms = (snowflake_id >> 22) + _DISCORD_EPOCH_MS
    from datetime import datetime, timezone
    created = datetime.fromtimestamp(created_ms / 1000, tz=timezone.utc)
    return format_age(datetime.now(timezone.utc) - created)


def setup(bot: ClaudeBot) -> None:
    """Register all slash commands on the bot's command tree."""
    guild_obj = discord.Object(id=bot._guild_id)

    async def _refused(interaction: discord.Interaction, *, owner_only: bool = False) -> bool:
        """Reply "Unauthorized" and return True unless this user may run the command.

        The owner always may. Anyone else needs an access grant for the
        channel, and owner-only commands accept no grant at all.
        """
        uid = interaction.user.id
        if bot._is_owner(uid):
            return False
        if not owner_only and bot._check_access(
                uid, channel_id=str(interaction.channel_id)).allowed:
            return False
        await interaction.response.send_message("Unauthorized", ephemeral=True)
        return True

    @bot.tree.command(name="status", description="Health dashboard", guild=guild_obj)
    async def cmd_status(interaction: discord.Interaction):
        if await _refused(interaction):
            return
        await bot._run_slash(interaction, commands.on_status)

    @bot.tree.command(
        name="auth",
        description="Claude account status — who's signed in, who's sidelined",
        guild=guild_obj,
    )
    async def cmd_auth(interaction: discord.Interaction):
        if await _refused(interaction, owner_only=True):
            return
        # Same ephemeral panel the Ark's "Claude Login" button opens — this is
        # just a way to reach it from anywhere without hunting for the button.
        from bot.discord.wizard import _handle_claude_login
        await _handle_claude_login(bot, interaction)

    @bot.tree.command(name="cost", description="Spending breakdown", guild=guild_obj)
    async def cmd_cost(interaction: discord.Interaction):
        if await _refused(interaction):
            return
        await bot._run_slash(interaction, commands.on_cost)

    @bot.tree.command(name="evals", description="Recurring session-quality flags and what owns them", guild=guild_obj)
    @app_commands.describe(days="Window in days (default 7)")
    async def cmd_evals(interaction: discord.Interaction, days: int = 7):
        if await _refused(interaction):
            return
        await bot._run_slash(interaction, lambda ctx: commands.on_evals(ctx, days))

    @bot.tree.command(name="promptreview", description="Propose prompt-block edits from the eval record", guild=guild_obj)
    @app_commands.describe(days="Window in days (default 7)")
    async def cmd_prompt_review(interaction: discord.Interaction, days: int = 0):
        # Owner only: it reads the whole eval record and opens a build against
        # the bot's own instructions.
        if not bot._is_owner(interaction.user.id):
            await interaction.response.send_message("Owner only.", ephemeral=True)
            return
        await interaction.response.defer(ephemeral=True)
        from bot.discord.prompt_review import run_review
        window = max(1, min(days, 90)) if days else None
        await interaction.followup.send(
            "Prompt review starting. It posts into the **Prompt Review** "
            "thread in The Ark.", ephemeral=True,
        )
        try:
            outcome = await run_review(bot, window)
        except Exception:
            log.exception("/promptreview failed")
            outcome = "Prompt review failed. See the log."
        try:
            await interaction.followup.send(outcome, ephemeral=True)
        except discord.HTTPException:
            log.debug("/promptreview outcome follow-up failed", exc_info=True)

    @bot.tree.command(name="usage", description="Token usage & rate limit estimates", guild=guild_obj)
    @app_commands.describe(force="Force refresh (bypass cache)")
    async def cmd_usage(interaction: discord.Interaction, force: bool = False):
        if await _refused(interaction):
            return
        # Dedicated ephemeral flow — bypasses _run_slash so the response
        # appears as a private interaction reply, never blocks on subprocess.
        await interaction.response.defer(ephemeral=True)
        try:
            channel_id = str(interaction.channel_id)
            lookup = bot._forums.thread_to_project(channel_id)
            info = lookup[1] if lookup else None
            ar = bot._check_access(interaction.user.id, channel_id=channel_id)
            ctx = bot._ctx(channel_id, thread_info=info, access_result=ar)
            ctx.user_id = str(interaction.user.id)
            ctx.user_name = interaction.user.display_name
            text = await commands.on_usage(ctx, force=force)
            if len(text) > 2000:
                text = text[:1997] + "..."
            await interaction.followup.send(text, ephemeral=True)
        except Exception:
            log.exception("/usage failed")
            try:
                await interaction.followup.send(
                    "Usage data unavailable \u2014 check logs.", ephemeral=True,
                )
            except Exception:
                pass

    @bot.tree.command(name="list", description="Show instances", guild=guild_obj)
    @app_commands.describe(scope="Show all instances or just recent")
    async def cmd_list(interaction: discord.Interaction, scope: str = ""):
        if await _refused(interaction):
            return
        await bot._run_slash(interaction, lambda ctx: commands.on_list(ctx, scope))

    @bot.tree.command(name="bg", description="Background task (build mode)", guild=guild_obj)
    @app_commands.describe(prompt="Task description")
    async def cmd_bg(interaction: discord.Interaction, prompt: str):
        if await _refused(interaction, owner_only=True):
            return
        await bot._run_slash(interaction, lambda ctx: commands.on_bg(ctx, prompt))

    @bot.tree.command(name="release", description="Cut a versioned release", guild=guild_obj)
    @app_commands.describe(level="patch, minor, major, or explicit version (default: patch)")
    async def cmd_release(interaction: discord.Interaction, level: str = "patch"):
        if await _refused(interaction, owner_only=True):
            return
        await bot._run_slash(interaction, lambda ctx: commands.on_release(ctx, level))

    @bot.tree.command(name="kill", description="Terminate instance", guild=guild_obj)
    @app_commands.describe(target="Instance ID or name")
    async def cmd_kill(interaction: discord.Interaction, target: str):
        if await _refused(interaction):
            return
        await bot._run_slash(interaction, lambda ctx: commands.on_kill(ctx, target))

    @bot.tree.command(name="retry", description="Re-run instance", guild=guild_obj)
    @app_commands.describe(target="Instance ID or name")
    async def cmd_retry(interaction: discord.Interaction, target: str):
        if await _refused(interaction):
            return
        channel_id = str(interaction.channel_id)
        run = bot._store.get_instance(target.strip())
        if run and run.channel_id == channel_id and bot._store.chain_stopped_at(run.id):
            # Its chain goes on, under the thread's lock and with its callbacks:
            # that is the button's way, and this command has neither.
            await interaction.response.defer(ephemeral=True)
            try:
                await interaction.delete_original_response()  # it can run for hours
            except discord.HTTPException:
                pass
            await inbound.run_starting_action(bot, inbound.Pressed(
                channel_id=channel_id, user_id=interaction.user.id,
                user_name=interaction.user.display_name,
                access=bot._check_access(interaction.user.id, channel_id=channel_id),
                action="retry", instance_id=run.id, source_msg_id=None,
            ), interaction.channel)
            return
        await bot._run_slash(interaction, lambda ctx: commands.on_retry(ctx, target))

    @bot.tree.command(name="log", description="Full output", guild=guild_obj)
    @app_commands.describe(target="Instance ID or name")
    async def cmd_log(interaction: discord.Interaction, target: str):
        if await _refused(interaction):
            return
        await bot._run_slash(interaction, lambda ctx: commands.on_log(ctx, target))

    @bot.tree.command(name="export", description="Export session as HTML transcript", guild=guild_obj)
    @app_commands.describe(target="Instance ID or name")
    async def cmd_export(interaction: discord.Interaction, target: str):
        if await _refused(interaction):
            return
        await bot._run_slash(interaction, lambda ctx: commands.on_share(ctx, target))

    @bot.tree.command(name="diff", description="Git diff", guild=guild_obj)
    @app_commands.describe(target="Instance ID or name")
    async def cmd_diff(interaction: discord.Interaction, target: str):
        if await _refused(interaction):
            return
        await bot._run_slash(interaction, lambda ctx: commands.on_diff(ctx, target))

    @bot.tree.command(name="merge", description="Merge branch", guild=guild_obj)
    @app_commands.describe(target="Instance ID or name")
    async def cmd_merge(interaction: discord.Interaction, target: str):
        if await _refused(interaction):
            return

        # Resolve session_id from the thread (or from the merge target) so we
        # can clear any paused chain queue before merging.
        channel_id = str(interaction.channel_id)
        lookup = bot._forums.thread_to_project(channel_id)
        info = lookup[1] if lookup else None
        session_id = info.session_id if info else None
        if not session_id:
            tgt_inst = bot._store.get_instance(target)
            session_id = tgt_inst.session_id if tgt_inst else None

        async def _run(ctx):
            from bot.engine.commands import _clear_chain_on_manual_finalize
            _clear_chain_on_manual_finalize(bot._store, session_id, "/merge")
            await commands.on_merge(ctx, target)

        await bot._run_slash(interaction, _run)

    @bot.tree.command(name="discard", description="Delete branch", guild=guild_obj)
    @app_commands.describe(target="Instance ID or name")
    async def cmd_discard(interaction: discord.Interaction, target: str):
        if await _refused(interaction):
            return
        await bot._run_slash(interaction, lambda ctx: commands.on_discard(ctx, target))

    @bot.tree.command(name="branches", description="List orphaned branches", guild=guild_obj)
    async def cmd_branches(interaction: discord.Interaction):
        if await _refused(interaction, owner_only=True):
            return
        await bot._run_slash(interaction, commands.on_branches)

    @bot.tree.command(
        name="fleet",
        description="Ship all sessions: merge committed work, deploy, verify back",
        guild=guild_obj,
    )
    async def cmd_fleet(interaction: discord.Interaction):
        if await _refused(interaction, owner_only=True):
            return
        from bot.discord import fleet
        await fleet.handle_fleet_command(bot, interaction)

    @bot.tree.command(name="mode", description="View/set mode", guild=guild_obj)
    @app_commands.describe(mode="explore or build")
    async def cmd_mode(interaction: discord.Interaction, mode: str = ""):
        if await _refused(interaction):
            return
        await bot._run_slash(interaction, lambda ctx: commands.on_mode(ctx, mode))
        # Mirror the button-click path: refresh the forum mode tag instantly
        # so users don't have to wait for the next run for the tag to match.
        if mode.strip():
            asyncio.create_task(
                bot._try_apply_tags_after_run(str(interaction.channel_id))
            )

    @bot.tree.command(name="verbose", description="Progress detail level", guild=guild_obj)
    @app_commands.describe(level="0, 1, or 2")
    async def cmd_verbose(interaction: discord.Interaction, level: str = ""):
        if await _refused(interaction):
            return
        await bot._run_slash(interaction, lambda ctx: commands.on_verbose(ctx, level))

    @bot.tree.command(name="quiet", description="Quiet hours: sessions decide instead of asking", guild=guild_obj)
    @app_commands.describe(window="HH:MM-HH:MM, off, or default; empty shows status")
    async def cmd_quiet(interaction: discord.Interaction, window: str = ""):
        if await _refused(interaction, owner_only=True):
            return
        await bot._run_slash(interaction, lambda ctx: commands.on_quiet(ctx, window))

    @bot.tree.command(name="brake", description="Weekly usage brake: keep the last part of the week for you", guild=guild_obj)
    @app_commands.describe(setting="0-50 (percent to keep), off, or on; empty shows status")
    async def cmd_brake(interaction: discord.Interaction, setting: str = ""):
        if await _refused(interaction, owner_only=True):
            return
        await bot._run_slash(interaction, lambda ctx: commands.on_brake(ctx, setting))

    @bot.tree.command(name="effort", description="Reasoning effort level", guild=guild_obj)
    @app_commands.describe(level=EFFORT_USAGE)
    async def cmd_effort(interaction: discord.Interaction, level: str = ""):
        if await _refused(interaction):
            return
        await bot._run_slash(interaction, lambda ctx: commands.on_effort(ctx, level))

    async def model_autocomplete(
        interaction: discord.Interaction, current: str,
    ) -> list[app_commands.Choice[str]]:
        """Suggest models this deployment actually runs, plus 'default'.

        Never a closed list: whatever the user types is still submitted, so a
        model released after this build still works by typing its name.
        """
        typed = current.strip().lower()
        names = ["default", *model_suggestions(bot._store)]
        out: list[app_commands.Choice[str]] = []
        for name in names:
            if typed and typed not in name:
                continue
            label = "default (normal routing)" if name == "default" else short_model_label(name)
            out.append(app_commands.Choice(name=f"{label} — {name}"[:100], value=name))
        # A model released after this build matches nothing above, and an
        # autocomplete showing zero options is near-unusable on a phone. Only
        # then offer what the user typed: while they are still typing toward a
        # name that IS listed, a second row holding their half-finished text is
        # a mis-tap waiting to happen.
        if not out:
            exact = normalize_model(typed) if typed else None
            if exact:
                out.append(app_commands.Choice(name=f"Use “{exact}”"[:100], value=exact))
        return out[:25]

    @bot.tree.command(name="model", description="Model for this thread", guild=guild_obj)
    @app_commands.describe(name="Model name, or 'default' to clear the pin")
    @app_commands.autocomplete(name=model_autocomplete)
    async def cmd_model(interaction: discord.Interaction, name: str = ""):
        if await _refused(interaction):
            return
        await bot._run_slash(interaction, lambda ctx: commands.on_model(ctx, name))

    @bot.tree.command(name="provider", description="View or switch CLI provider", guild=guild_obj)
    @app_commands.describe(name="Provider: claude, cursor")
    async def cmd_provider(interaction: discord.Interaction, name: str = ""):
        if not bot._is_owner(interaction.user.id):
            await interaction.response.send_message("Owner only", ephemeral=True)
            return
        await bot._run_slash(interaction, lambda ctx: commands.on_provider(ctx, name))

    @bot.tree.command(name="context", description="Pinned context", guild=guild_obj)
    @app_commands.describe(args="set <text> | clear")
    async def cmd_context(interaction: discord.Interaction, args: str = ""):
        if await _refused(interaction):
            return
        await bot._run_slash(interaction, lambda ctx: commands.on_context(ctx, args))

    @bot.tree.command(name="repo", description="Repo management", guild=guild_obj)
    @app_commands.describe(args="add|switch|list [name] [path]")
    async def cmd_repo(interaction: discord.Interaction, args: str = ""):
        if await _refused(interaction, owner_only=True):
            return
        stripped = args.strip()
        # The menu is a picker, so it shows what you actually work on. A
        # hidden repo is still switchable by typing its name.
        repos = bot._store.list_active_repos()
        hidden_count = len(bot._store.list_dormant_repos())
        if len(repos) >= 2 and stripped in ("", "switch"):
            active, _ = bot._store.get_active_repo()
            view, shown = channels.repo_select_view(
                [(name, path[:80]) for name, path in repos.items()],
                "repo_switch_select", "Switch repo...", default=active,
            )
            lines = []
            for name, path in repos.items():
                marker = " \\*" if name == active else ""
                lines.append(f"`{name}`{marker} → `{path}`")
            notes = []
            if shown < len(repos):
                notes.append(f"-# {len(repos) - shown} not in the menu"
                             " · `/repo switch <name>` reaches any of them")
            if hidden_count:
                notes.append(
                    f"-# {hidden_count} hidden · `/repo list` to see them")
            # The notes are the part that explains what is missing, so the
            # listing is what gets cut to keep the message under 2000 chars.
            tail = "\n".join(notes)
            body = clip("\n".join(lines), 2000 - len(tail) - 1)
            await interaction.response.send_message(
                "\n".join([body, tail]) if tail else body, view=view, ephemeral=True,
            )
            return
        # _run_slash builds its ctx without a repo, so /repo desc would default
        # to the globally active repo and write the sentence into the wrong
        # repo's .claude/repo.json. Resolve the channel's own repo here rather
        # than in _run_slash: every other slash command shares that ctx, and
        # /bg would start running against a different repo than it does today.
        async def _run(ctx):
            if not ctx.repo_name:
                ctx.repo_name = bot._forums.repo_for_channel(
                    str(interaction.channel_id), interaction.channel)
            await commands.on_repo(ctx, args)

        await bot._run_slash(interaction, _run)

    @bot.tree.command(name="session", description="List/resume sessions", guild=guild_obj)
    @app_commands.describe(args="resume <id> | drop")
    async def cmd_session(interaction: discord.Interaction, args: str = ""):
        if await _refused(interaction, owner_only=True):
            return
        await bot._run_slash(interaction, lambda ctx: commands.on_session(ctx, args))

    @bot.tree.command(name="schedule", description="Recurring tasks", guild=guild_obj)
    @app_commands.describe(args="every|at|list|delete ...")
    async def cmd_schedule(interaction: discord.Interaction, args: str = ""):
        if await _refused(interaction, owner_only=True):
            return
        await bot._run_slash(interaction, lambda ctx: commands.on_schedule(ctx, args))

    @bot.tree.command(
        name="tldr",
        description="Explain this thread's last turn in plain language",
        guild=guild_obj,
    )
    async def cmd_tldr(interaction: discord.Interaction):
        """Typed twin of the [TL;DR] button.

        Both land on workflows.on_tldr with the same source instance, so the
        two surfaces cannot drift on prompt, mode or permission floor. The
        only extra work here is resolving what the button already knows: the
        instance whose card it was sitting on.
        """
        inst = await _last_turn(interaction, "/tldr", "to recap")
        if inst is None:
            return

        from bot.engine import workflows
        await bot._run_slash(
            interaction, lambda ctx: workflows.on_tldr(ctx, inst.id),
        )

    async def _last_turn(interaction: discord.Interaction, command: str, to_do: str):
        """The last turn of the thread it was typed in, for a command about it.
        None when there is none, after saying so."""
        if await _refused(interaction):
            return None
        lookup = bot._forums.thread_to_project(str(interaction.channel_id))
        if lookup is None:
            await interaction.response.send_message(
                f"This isn't a session thread, so there is nothing for {command} {to_do}.",
                ephemeral=True,
            )
            return None
        inst = bot._store.latest_instance_for_session(lookup[1].session_id)
        if inst is None:
            await interaction.response.send_message(
                f"Nothing has run in this thread yet, so there is nothing {to_do}.",
                ephemeral=True,
            )
        return inst

    @bot.tree.command(
        name="where",
        description="Where are we? What is done, what still comes, what waits for you",
        guild=guild_obj,
    )
    async def cmd_where(interaction: discord.Interaction):
        """The app has a button for this. A card in Discord has no row left for one."""
        inst = await _last_turn(interaction, "/where", "to look up")
        if inst is None:
            return

        from bot.engine import workflows
        await bot._run_slash(
            interaction, lambda ctx: workflows.on_where(ctx, inst.id),
        )

    @bot.tree.command(
        name="stepback",
        description="Read-only look at where a repo's recent work is heading",
        guild=guild_obj,
    )
    @app_commands.describe(repo="Repo to step back from")
    async def cmd_stepback(interaction: discord.Interaction, repo: str):
        if await _refused(interaction, owner_only=True):
            return
        await bot._run_slash(interaction, lambda ctx: commands.on_stepback_command(ctx, repo))

    @bot.tree.command(
        name="missed",
        description="Mark finished work as having got past everything",
        guild=guild_obj,
    )
    @app_commands.describe(note="What was missed (optional)")
    async def cmd_missed(interaction: discord.Interaction, note: str = ""):
        if await _refused(interaction, owner_only=True):
            return
        await bot._run_slash(interaction, lambda ctx: commands.on_missed_command(ctx, note))

    @bot.tree.command(name="alias", description="Command shortcuts", guild=guild_obj)
    @app_commands.describe(args="set|delete|list ...")
    async def cmd_alias(interaction: discord.Interaction, args: str = ""):
        if await _refused(interaction, owner_only=True):
            return
        await bot._run_slash(interaction, lambda ctx: commands.on_alias(ctx, args))

    @bot.tree.command(name="budget", description="Budget info/reset", guild=guild_obj)
    @app_commands.describe(args="reset")
    async def cmd_budget(interaction: discord.Interaction, args: str = ""):
        if await _refused(interaction, owner_only=True):
            return
        await bot._run_slash(interaction, lambda ctx: commands.on_budget(ctx, args))

    @bot.tree.command(name="report", description="Session quality report", guild=guild_obj)
    @app_commands.describe(days="Number of days to cover (default: 1)")
    async def cmd_report(interaction: discord.Interaction, days: int = 1):
        if await _refused(interaction, owner_only=True):
            return
        await interaction.response.defer(ephemeral=True)
        from bot.engine.report import full_report
        # Same clamp and off-thread hop as /evals, which reads the same files:
        # an unbounded window scans the whole eval directory, and doing that
        # synchronously stalls every other session's progress updates.
        days = max(1, min(days, 90))
        try:
            text = await asyncio.to_thread(full_report, days=days)
        except Exception as exc:
            log.warning("Report generation failed", exc_info=True)
            text = f"Report generation failed: {exc}"
        await interaction.followup.send(embed=discord.Embed(
            title=f"Session Report ({days}d)",
            description=text[:4096],
            color=0x5865F2,
        ), ephemeral=True)

    @bot.tree.command(name="new", description="Start fresh conversation", guild=guild_obj)
    @app_commands.describe(
        repo="Repo name (default: active repo)",
        mode="Permission mode for the session",
    )
    @app_commands.choices(mode=[
        app_commands.Choice(name=name, value=key)
        for key, name in MODE_DISPLAY.items()
    ])
    async def cmd_new(interaction: discord.Interaction, repo: str = "", mode: str = ""):
        is_owner = bot._is_owner(interaction.user.id)
        if not is_owner:
            # Not tied to this channel: it offers only the repos the user holds.
            if not has_any_access(load_access_config(), str(interaction.user.id)):
                await interaction.response.send_message("Unauthorized", ephemeral=True)
                return

        user_id = None if is_owner else str(interaction.user.id)
        user_name = None if is_owner else interaction.user.display_name
        mode = mode.strip().lower()
        new_thread_mode = mode if mode and mode in VALID_MODES else None

        if is_owner:
            available_repos = list(bot._store.list_repos().keys())
        else:
            cfg = load_access_config()
            ua = cfg.users.get(str(interaction.user.id))
            if ua and ua.global_access:
                available_repos = list(bot._store.list_repos().keys())
            elif ua:
                all_repos = bot._store.list_repos()
                available_repos = [r for r in ua.repos if r in all_repos]
            else:
                available_repos = []
            if new_thread_mode:
                grant = check_user_access(cfg, str(interaction.user.id), repo.strip() or None)
                if grant:
                    new_thread_mode = access_effective_mode(grant, new_thread_mode)

        # Hidden repos drop out of the *picker* but stay startable by name:
        # naming one explicitly is intent, and the repo un-hides itself as
        # soon as the session starts.
        pickable_repos = [r for r in available_repos
                          if not bot._store.is_repo_dormant(r)]

        repo = repo.strip()
        if repo:
            repo_name = match_name(repo, available_repos)
            if not repo_name:
                await interaction.response.send_message(
                    f"Repo '{repo}' not found.", ephemeral=True,
                )
                return
            await interaction.response.defer(ephemeral=True)
            await bot._create_new_session(
                interaction, repo_name, mode=new_thread_mode,
                user_id=user_id, user_name=user_name,
            )
        else:
            if len(pickable_repos) == 0:
                await interaction.response.send_message("No repos available.", ephemeral=True)
            elif len(pickable_repos) == 1:
                await interaction.response.defer(ephemeral=True)
                await bot._create_new_session(
                    interaction, pickable_repos[0], mode=new_thread_mode,
                    user_id=user_id, user_name=user_name,
                )
            else:
                # Buttons while they fit in one View, Select menus past that:
                # a 26th button makes Discord reject the whole message.
                view = channels.repo_button_view(pickable_repos, "new_repo")
                text = "Pick a repo:"
                if view is None:
                    view, shown = channels.repo_select_view(
                        [(name, "") for name in pickable_repos],
                        "new_repo_select", "Pick a repo...",
                    )
                    if shown < len(pickable_repos):
                        text += (f"\n-# {len(pickable_repos) - shown} more not shown"
                                 " · `/new repo:<name>` starts any of them")
                await interaction.response.send_message(
                    text, view=view, ephemeral=True,
                )

    @bot.tree.command(name="history", description="Recent completed sessions", guild=guild_obj)
    @app_commands.describe(count="Number of entries (default 10, max 25)")
    async def cmd_history(interaction: discord.Interaction, count: int = 10):
        if await _refused(interaction):
            return
        await interaction.response.defer()
        count = max(1, min(count, 25))

        # Resolve repo context from the current thread/forum
        repo_name: str | None = None
        channel_id = str(interaction.channel_id)
        lookup = bot._forums.thread_to_project(channel_id)
        if lookup:
            repo_name = lookup[0].repo_name
        elif isinstance(interaction.channel, discord.Thread):
            parent = interaction.channel.parent
            if parent and isinstance(parent, discord.ForumChannel):
                proj = bot._forums.forum_by_channel_id(str(parent.id))
                if proj:
                    repo_name = proj.repo_name

        entries = history_mod.load_recent(repo=repo_name, limit=count, dedupe_thread=True)
        if not entries:
            label = f" for **{repo_name}**" if repo_name else ""
            await interaction.followup.send(f"No session history{label} yet.")
            return

        guild_id = bot._guild_id
        lines: list[str] = []
        for e in entries:
            status = e.get("status", "?")
            icon = "\u2705" if status == "completed" else "\u274c"
            eid = e.get("id", "?")
            topic = e.get("topic", "")[:50]
            thread_id = e.get("thread_id", "")

            # Relative age from finished timestamp
            age = ""
            finished_dt = parse_iso_utc(e.get("finished"))
            if finished_dt is not None:
                from datetime import datetime, timezone
                age = format_age(datetime.now(timezone.utc) - finished_dt)

            # Thread link if available
            if thread_id:
                link = f"[{eid}](https://discord.com/channels/{guild_id}/{thread_id})"
            else:
                link = f"`{eid}`"

            line = f"{icon} {link} {topic}"
            if age:
                line += f"  *{age}*"
            lines.append(line)

        title = "Recent Sessions"
        if repo_name:
            title += f" — {repo_name}"
        embed = discord.Embed(
            title=title,
            description="\n".join(lines),
            color=discord.Color.blue(),
        )
        await interaction.followup.send(embed=embed)

    @bot.tree.command(name="sync", description="Sync sessions from CLI", guild=guild_obj)
    @app_commands.describe(count="Number of sessions to sync (0 = this thread only)")
    async def cmd_sync(interaction: discord.Interaction, count: int = 0):
        if await _refused(interaction, owner_only=True):
            return
        await interaction.response.defer(ephemeral=True)
        thread_id = str(interaction.channel_id)
        if count == 0:
            lookup = bot._forums.thread_to_project(thread_id)
            if lookup:
                await bot._forums.sync_single_thread(thread_id, bot.messenger)
                await interaction.followup.send("Thread synced.", ephemeral=True)
                return
            count = 5
        log.info("Discord /sync count=%d by %s", count, interaction.user)
        created, populated = await bot._forums.sync_cli_sessions(count)
        parts = []
        if created:
            links = ", ".join(f"<#{t.id}>" for t in created)
            parts.append(f"Created {len(created)}: {links}")
        if populated:
            links = ", ".join(f"<#{ch.id}>" for ch in populated)
            parts.append(f"Updated {len(populated)}: {links}")
        if not parts:
            parts.append("No sessions found")
        await interaction.followup.send("\n".join(parts), ephemeral=True)

    @bot.tree.command(name="reset", description="Unbind this thread's CLI session and start fresh here", guild=guild_obj)
    async def cmd_reset(interaction: discord.Interaction):
        """Escape hatch for a thread bound to a session the CLI can't load.

        Keeps the thread (and its Discord history, which is what the next
        turn's cold priming reads); drops only the session binding.
        """
        if await _refused(interaction):
            return
        thread_id = str(interaction.channel_id)
        if not bot._forums.thread_to_project(thread_id):
            await interaction.response.send_message(
                "This isn't a session thread.", ephemeral=True,
            )
            return
        # Checked BEFORE the unbind, while the thread still names a session.
        # A turn in flight writes its own session_id back when it finishes
        # (lifecycle.should_bind_session), so a reset underneath one silently
        # doesn't stick — and the whole point of this command is the case
        # where the user has already watched the thread fail twice.
        busy = bot._runner.active_instance_for_channel(thread_id)
        dropped = bot._forums.clear_thread_session(thread_id)
        if not dropped:
            await interaction.response.send_message(
                "This thread has no session bound — your next message already "
                "starts fresh.", ephemeral=True,
            )
            return
        msg = (
            f"Session `{dropped[:12]}…` unbound. Your next message starts a "
            "fresh session in this thread, primed with recent history."
        )
        if busy:
            msg += (
                f"\n\n⚠️ `{busy}` is still running here and will re-bind its "
                "own session when it finishes — /kill it first if you want "
                "this reset to stick."
            )
        await interaction.response.send_message(msg, ephemeral=True)

    @bot.tree.command(name="sync-channel", description="Refresh this thread's session history", guild=guild_obj)
    async def cmd_sync_channel(interaction: discord.Interaction):
        if await _refused(interaction):
            return
        thread_id = str(interaction.channel_id)
        lookup = bot._forums.thread_to_project(thread_id)
        if not lookup:
            await interaction.response.send_message("This isn't a session thread.", ephemeral=True)
            return
        await interaction.response.defer(ephemeral=True)
        proj, info = lookup
        session_id = info.session_id
        if not session_id:
            await interaction.followup.send("No session mapped to this thread.", ephemeral=True)
            return
        repo_name = proj.repo_name
        repo_path = bot._store.list_repos().get(repo_name, "") if repo_name and repo_name != "_default" else ""
        if repo_path:
            latest = await asyncio.to_thread(sessions_mod.find_latest_session_for_repo, repo_path)
            if latest and latest["id"] != session_id:
                old_short = session_id[:12]
                session_id = latest["id"]
                info.session_id = session_id
                info.origin = "cli"
                info._synced_msg_count = 0
                bot._forums.save_forum_map()
                log.info("sync-channel updated thread %s session %s -> %s",
                         thread_id, old_short, session_id[:12])
        ch = interaction.channel
        if isinstance(ch, (discord.TextChannel, discord.Thread)):
            await bot._forums.populate_thread_history(ch, session_id, thread_id, messenger=bot.messenger)
        await interaction.followup.send(f"Synced session `{session_id[:12]}…`", ephemeral=True)

    @bot.tree.command(name="done", description="Wrap up — commit, changelog, release", guild=guild_obj)
    async def cmd_done(interaction: discord.Interaction):
        if await _refused(interaction):
            return

        channel_id = str(interaction.channel_id)
        lookup = bot._forums.thread_to_project(channel_id)
        if not lookup:
            await interaction.response.send_message("Not in a session thread.", ephemeral=True)
            return

        _, info = lookup
        if not info.session_id:
            await interaction.response.send_message("No session found for this thread.", ephemeral=True)
            return

        # Find the most recent instance for this session
        source_inst = None
        now = fresh_start.current(bot._store)
        for inst in bot._store.list_instances():
            if now(inst.session_id) == info.session_id:
                source_inst = inst
                break

        if not source_inst:
            await interaction.response.send_message("No recent instance found.", ephemeral=True)
            return

        # Guard: refuse if the latest instance is still active
        if source_inst.status in (InstanceStatus.RUNNING, InstanceStatus.QUEUED):
            await interaction.response.send_message(
                "Instance is still running — `/kill` it first, then `/done`.",
                ephemeral=True,
            )
            return

        # Log when wrapping up from a non-success state
        if source_inst.status in (InstanceStatus.FAILED, InstanceStatus.KILLED):
            log.info("/done wrapping up from %s source instance %s",
                     source_inst.status.value, source_inst.display_id())

        await interaction.response.defer()

        # Mark thread as active (matches button handler in interactions.py)
        bot._cancel_sleep(channel_id)
        asyncio.create_task(bot._clear_thread_sleeping(interaction.channel))
        asyncio.create_task(bot._set_thread_active_tag(interaction.channel, True))
        asyncio.create_task(bot._refresh_dashboard())

        ar = bot._check_access(interaction.user.id, channel_id=channel_id)
        ctx = bot._ctx(channel_id, session_id=info.session_id, thread_info=info,
                       access_result=ar, by_person=True)
        ctx.user_id = str(interaction.user.id)
        ctx.user_name = interaction.user.display_name
        bot._forums.attach_session_callbacks(ctx, info, channel_id)

        # Cancel any pending cooldown auto-retry for this instance
        if source_inst.cooldown_retry_at:
            bot._store.drop_planned_retry(source_inst)

        # Acquire channel lock to prevent concurrent spawns
        from bot.engine.commands import _clear_chain_on_manual_finalize, _get_channel_lock
        lock = _get_channel_lock(channel_id)
        async with lock:
            _clear_chain_on_manual_finalize(
                bot._store, info.session_id, "/done",
            )
            try:
                from bot.engine import workflows
                await workflows.on_done(ctx, source_inst.id)
            except Exception:
                log.exception("/done failed for instance %s", source_inst.display_id())
                try:
                    await ctx.messenger.send_text(
                        ctx.channel_id, "Done failed — try `/done` again or wrap up manually.",
                    )
                except Exception:
                    pass
            finally:
                await bot._after_turn(ctx, channel_id, pending_thread=True)

        try:
            await interaction.delete_original_response()
        except Exception:
            pass

    @bot.tree.command(name="help", description="Show available commands", guild=guild_obj)
    async def cmd_help(interaction: discord.Interaction):
        if await _refused(interaction):
            return
        await bot._run_slash(interaction, commands.on_help)

    @bot.tree.command(name="clear", description="Archive old instances", guild=guild_obj)
    async def cmd_clear(interaction: discord.Interaction):
        if await _refused(interaction, owner_only=True):
            return
        await bot._run_slash(interaction, commands.on_clear)

    @bot.tree.command(name="logs", description="Bot log", guild=guild_obj)
    async def cmd_logs(interaction: discord.Interaction):
        if await _refused(interaction, owner_only=True):
            return
        await bot._run_slash(interaction, commands.on_logs)

    @bot.tree.command(name="shutdown", description="Stop the bot", guild=guild_obj)
    async def cmd_shutdown(interaction: discord.Interaction):
        if await _refused(interaction, owner_only=True):
            return
        await bot._run_slash(interaction, commands.on_shutdown)

    @bot.tree.command(name="reboot", description="Restart the bot (apply code changes)", guild=guild_obj)
    async def cmd_reboot(interaction: discord.Interaction):
        if await _refused(interaction, owner_only=True):
            return
        await bot._run_slash(interaction, commands.on_reboot)

    # --- /ref: reference another thread's context ---

    async def thread_autocomplete(
        interaction: discord.Interaction, current: str,
    ) -> list[app_commands.Choice[str]]:
        choices: list[tuple[int, str, str]] = []
        current_tid = str(interaction.channel_id)
        for proj in bot._forums.forum_projects.values():
            for tid, info in proj.threads.items():
                if tid == current_tid or not info.session_id:
                    continue
                topic = info.topic or f"Thread #{tid[-6:]}"
                age = _snowflake_age(int(tid))
                label = f"[{proj.repo_name}] {topic}"[:85] + f" ({age})"
                if current.lower() in label.lower():
                    choices.append((int(tid), label[:100], tid))
        choices.sort(key=lambda x: x[0], reverse=True)
        return [app_commands.Choice(name=c[1], value=c[2]) for c in choices[:25]]

    @bot.tree.command(name="ref", description="Reference another thread's context", guild=guild_obj)
    @app_commands.describe(thread="Thread to reference", messages="Messages to include (default 6)")
    @app_commands.autocomplete(thread=thread_autocomplete)
    async def cmd_ref(interaction: discord.Interaction, thread: str, messages: int = 6):
        if await _refused(interaction):
            return
        messages = max(1, min(messages, 20))
        lookup = bot._forums.thread_to_project(thread)
        if not lookup:
            await interaction.response.send_message("Thread not found.", ephemeral=True)
            return
        proj, info = lookup
        if not info.session_id:
            await interaction.response.send_message("No session in that thread.", ephemeral=True)
            return
        await interaction.response.defer()

        fpath = await asyncio.to_thread(sessions_mod.find_session_file, info.session_id)
        if not fpath:
            await interaction.followup.send("Session file not found.", ephemeral=True)
            return
        msgs = await asyncio.to_thread(sessions_mod.read_session_messages, fpath, messages)
        if not msgs:
            await interaction.followup.send("No messages in that session.", ephemeral=True)
            return

        embed = bot._forums.build_ref_embed(proj, info, msgs, thread)
        channel_id = str(interaction.channel_id)
        in_forum_thread = (
            isinstance(interaction.channel, discord.Thread)
            and isinstance(getattr(interaction.channel, "parent", None), discord.ForumChannel)
        )
        if in_forum_thread:
            context = bot._forums.build_ref_context(proj, info, msgs, thread)
            bot._pending_refs[channel_id] = (context, _time.time())
            bot._save_pending_refs()
            await interaction.followup.send(
                embed=embed,
                content="Context loaded \u2014 your next message will include this reference.",
            )
        else:
            await interaction.followup.send(embed=embed)

    @bot.tree.command(name="deferred", description="View/clear deferred review items", guild=guild_obj)
    @app_commands.describe(args="[repo_name] | clear [repo_name]")
    async def cmd_deferred(interaction: discord.Interaction, args: str = ""):
        if await _refused(interaction):
            return
        await bot._run_slash(interaction, lambda ctx: commands.on_deferred(ctx, args))

    # --- Monitor command group ---
    monitor_group = app_commands.Group(
        name="monitor", description="Live app monitoring dashboards", guild_ids=[bot._guild_id],
    )

    @monitor_group.command(name="setup", description="Enable a monitor (reads config from .env)")
    @app_commands.describe(
        name="Monitor name (e.g. aiagent)",
        repo="Repo to place monitor in (creates thread in repo forum)",
    )
    async def cmd_monitor_setup(interaction: discord.Interaction, name: str, repo: str | None = None):
        if await _refused(interaction, owner_only=True):
            return
        await interaction.response.defer(ephemeral=True)
        result = await monitor_setup(bot, name.lower(), repo_name=repo)
        await interaction.followup.send(result, ephemeral=True)

    @monitor_group.command(name="refresh", description="Fetch & update all monitors now")
    async def cmd_monitor_refresh(interaction: discord.Interaction):
        if await _refused(interaction, owner_only=True):
            return
        await interaction.response.defer(ephemeral=True)
        if not bot._monitor_service:
            await interaction.followup.send("Monitor service not initialized.", ephemeral=True)
            return
        count = await bot._monitor_service.refresh_all_now()
        await interaction.followup.send(f"Refreshed {count} monitor(s).", ephemeral=True)

    @monitor_group.command(name="remove", description="Disable a monitor (keeps channel)")
    @app_commands.describe(name="Monitor name")
    async def cmd_monitor_remove(interaction: discord.Interaction, name: str):
        if await _refused(interaction, owner_only=True):
            return
        await interaction.response.defer(ephemeral=True)
        if not bot._monitor_service:
            await interaction.followup.send("Monitor service not initialized.", ephemeral=True)
            return
        ok = await bot._monitor_service.remove_monitor(name.lower())
        if ok:
            await interaction.followup.send(f"Monitor **{name}** disabled.", ephemeral=True)
        else:
            await interaction.followup.send(f"Monitor **{name}** not found.", ephemeral=True)

    @monitor_group.command(name="list", description="Show all monitors with status")
    async def cmd_monitor_list(interaction: discord.Interaction):
        if await _refused(interaction, owner_only=True):
            return
        await interaction.response.defer(ephemeral=True)
        if not bot._monitor_service:
            await interaction.followup.send("Monitor service not initialized.", ephemeral=True)
            return
        monitors = bot._monitor_service.list_monitors()
        if not monitors:
            await interaction.followup.send("No monitors configured.", ephemeral=True)
            return
        lines = []
        for m in monitors:
            status = "on" if m["enabled"] else "off"
            attn = m.get("last_attention_level", "?")
            ch = f"<#{m['channel_id']}>" if m.get("channel_id") else "no channel"
            last = m.get("last_fetch_at", "never")
            last_dt = parse_iso_utc(last)
            if last_dt is not None:
                from datetime import timezone
                last = last_dt.astimezone(timezone.utc).strftime("%b %d, %H:%M UTC")
            fails = m.get("consecutive_failures", 0)
            fail_str = f" ({fails} failures)" if fails else ""
            lines.append(f"{status} **{m['name']}** — {attn} — {ch} — {last}{fail_str}")
        await interaction.followup.send("\n".join(lines), ephemeral=True)

    bot.tree.add_command(monitor_group)

    # --- Secret command group ---
    secret_group = app_commands.Group(
        name="secret", description="Keys pasted into chat, stored and used by name",
        guild_ids=[bot._guild_id],
    )

    async def _secret_reply(interaction: discord.Interaction, fn, *args, done: str, missing: str):
        """Run a vault call and answer ephemerally. Nothing here ever shows a value."""
        await interaction.response.defer(ephemeral=True)
        try:
            ok = await asyncio.to_thread(fn, *args)
        except vault.VaultUnavailable:
            await interaction.followup.send(
                "The secret vault file can't be read, so nothing changed.", ephemeral=True,
            )
            return
        await interaction.followup.send(done if ok else missing, ephemeral=True)

    @secret_group.command(name="list", description="Names, repos and last 4 characters, never values")
    async def cmd_secret_list(interaction: discord.Interaction):
        if await _refused(interaction, owner_only=True):
            return
        await interaction.response.defer(ephemeral=True)
        entries = await asyncio.to_thread(vault.list_entries)
        if not entries:
            await interaction.followup.send("No secrets stored.", ephemeral=True)
            return
        lines = []
        for e in entries:
            where = ", ".join(e["repos"]) or "no repo"
            ending = f", ending {e['tail']}" if e["tail"] else ""
            lines.append(f"`{e['name']}`: {where}{ending}")
        await interaction.followup.send("\n".join(lines)[:2000], ephemeral=True)

    @secret_group.command(name="add", description="Store a value through a form, with nothing in chat")
    async def cmd_secret_add(interaction: discord.Interaction):
        if await _refused(interaction, owner_only=True):
            return
        repo = secret_door.door_repo(bot, interaction.channel) if interaction.channel else None
        await interaction.response.send_modal(SecretAddModal(bot, repo))

    @secret_group.command(name="forget", description="Delete a stored secret")
    @app_commands.describe(name="Secret name")
    async def cmd_secret_forget(interaction: discord.Interaction, name: str):
        if await _refused(interaction, owner_only=True):
            return
        await _secret_reply(
            interaction, vault.forget, name,
            done=f"Forgot `{name}`.", missing=f"No secret called `{name}`.",
        )

    @secret_group.command(name="rename", description="Rename a stored secret")
    @app_commands.describe(name="Current name", new_name="New name")
    async def cmd_secret_rename(interaction: discord.Interaction, name: str, new_name: str):
        if await _refused(interaction, owner_only=True):
            return
        await interaction.response.defer(ephemeral=True)
        try:
            final = await asyncio.to_thread(vault.rename, name, new_name)
        except ValueError as exc:
            await interaction.followup.send(str(exc), ephemeral=True)
            return
        except vault.VaultUnavailable:
            await interaction.followup.send(
                "The secret vault file can't be read, so nothing changed.", ephemeral=True,
            )
            return
        await interaction.followup.send(f"Renamed `{name}` to `{final}`.", ephemeral=True)

    @secret_group.command(name="grant", description="Let a repo's sessions use a stored secret")
    @app_commands.describe(name="Secret name", repo="Repo (defaults to this thread's)")
    async def cmd_secret_grant(interaction: discord.Interaction, name: str, repo: str | None = None):
        if await _refused(interaction, owner_only=True):
            return
        target = repo or (secret_door.door_repo(bot, interaction.channel) if interaction.channel else None)
        if not target or target not in bot._store.list_repos():
            await interaction.response.send_message(
                "Name a registered repo, or run this inside one of its threads.", ephemeral=True,
            )
            return
        await _secret_reply(
            interaction, vault.grant, name, target,
            done=f"{target} can now use `{name}`, from its next run on.",
            missing=f"No secret called `{name}`.",
        )

    bot.tree.add_command(secret_group)

    # --- The own app: who may open it (docs/design/app-server.md) ---
    app_group = app_commands.Group(
        name="app", description="The own app: pair a phone, see who is in",
        guild_ids=[bot._guild_id],
    )

    async def _app_reply(interaction: discord.Interaction, answer) -> None:
        """Only ever shown to the owner: a pairing link lets a device in."""
        if await _refused(interaction, owner_only=True):
            return
        await interaction.response.defer(ephemeral=True)
        if bot._app_server is None:
            text = "The app's server is not running in this bot."
        else:
            try:
                text = await answer(bot._app_server)
            except AppProblem as exc:
                text = str(exc)
        await interaction.followup.send(text[:2000], ephemeral=True, suppress_embeds=True)

    @app_group.command(name="pair", description="A link that lets one device in, for five minutes")
    async def cmd_app_pair(interaction: discord.Interaction):
        async def answer(server: AppServer) -> str:
            offer = await server.pair()
            return (
                f"Open this on the device you want to pair, with Tailscale on:\n{offer.link}\n"
                f"Or type the code there: `{offer.code}`\n"
                "It works once, for five minutes. That device can then read your sessions, start "
                "new ones and write to them as you, and tap what you can tap here: merge and "
                "stop, approve and start deploys at any time, let a project use a stored key, update or "
                "restart the bot, and add projects, schedules and devices. Until you lock it out with `/app forget`."
                + ("\nA newer version of the app is being built. Reload in a few minutes."
                   if offer.outdated else "")
                + (f"\n{offer.note}" if offer.note else "")
            )
        await _app_reply(interaction, answer)

    @app_group.command(name="devices", description="The devices that can open the app")
    async def cmd_app_devices(interaction: discord.Interaction):
        async def answer(server: AppServer) -> str:
            devices, note = await server.devices()
            lines = [f"`{d.name}`: paired <t:{int(d.created_at)}:R>, last seen <t:{int(d.last_seen_at)}:R>"
                     + (f", added by `{d.added_by_name}`" if d.added_by_name else "")
                     for d in devices] or ["No device is paired. Run `/app pair`."]
            if devices:
                lines.append("They can read your sessions, write to them as you, merge and stop them, "
                             "approve and start deploys at any time, let a project use a stored key, update or "
                             "restart the bot, and add projects, schedules and devices.")
            return "\n".join([*lines, note] if note else lines)
        await _app_reply(interaction, answer)

    @app_group.command(name="forget", description="Lock a device out of the app")
    @app_commands.describe(device="Its name in /app devices")
    async def cmd_app_forget(interaction: discord.Interaction, device: str):
        async def answer(server: AppServer) -> str:
            done = server.forget(device)
            if done is None:
                return "No paired device has that name. See `/app devices`."
            said = ["It can no longer open the app."]
            if done.left:
                left = ", ".join(f"`{name}`" for name in done.left)
                said.append(f"These came in through it and still can: {left}. Forget them the same way if they are not yours.")
            if made := schedules.made_by(bot._store, done.ids):
                said.append("It made schedules that go on: " + ", ".join(f'"{name}"' for name in made)
                            + ". Pause or delete them on the app's Settings page, or with `/schedule delete`.")
            return " ".join(said)
        await _app_reply(interaction, answer)

    bot.tree.add_command(app_group)

    # --- Sandbox command group (owner-only) ---
    sandbox_group = app_commands.Group(
        name="sandbox", description="Per-repo session sandbox: off unless you turn it on",
        guild_ids=[bot._guild_id],
    )

    async def _sandbox_reply(interaction: discord.Interaction, fn, *args):
        if await _refused(interaction, owner_only=True):
            return
        await interaction.response.defer(ephemeral=True)
        text = await asyncio.to_thread(fn, *args)
        await interaction.followup.send(text[:1900], ephemeral=True)

    @sandbox_group.command(name="on", description="Sandbox a repo's sessions from their next run on")
    @app_commands.describe(repo="Registered repo name")
    async def cmd_sandbox_on(interaction: discord.Interaction, repo: str):
        await _sandbox_reply(
            interaction, sandbox_cmds.turn_on, bot._store, repo, bot._runner.provider.name,
        )

    @sandbox_group.command(name="off", description="Turn a repo's session sandbox off")
    @app_commands.describe(repo="Registered repo name")
    async def cmd_sandbox_off(interaction: discord.Interaction, repo: str):
        await _sandbox_reply(interaction, sandbox_cmds.turn_off, bot._store, repo)

    @sandbox_group.command(name="hosts", description="Replace the network hosts a sandboxed repo can reach")
    @app_commands.describe(repo="Registered repo name", hosts="Host names, separated by spaces")
    async def cmd_sandbox_hosts(interaction: discord.Interaction, repo: str, hosts: str = ""):
        await _sandbox_reply(interaction, sandbox_cmds.set_hosts, bot._store, repo, hosts.split())

    @sandbox_group.command(name="status", description="Which repos are sandboxed, and what they can reach")
    async def cmd_sandbox_status(interaction: discord.Interaction):
        await _sandbox_reply(interaction, sandbox_cmds.status, bot._store, bot._runner.provider.name)

    bot.tree.add_command(sandbox_group)

    # --- /access command group (owner-only) ---
    access_group = app_commands.Group(
        name="access", description="Manage user access to repos",
        guild_ids=[bot._guild_id],
    )

    @access_group.command(name="grant", description="Grant user access to a repo")
    @app_commands.describe(user="User to grant", repo="Repo name", mode="Mode ceiling (default: explore)")
    @app_commands.choices(mode=[
        app_commands.Choice(name="Explore (read-only)", value="explore"),
        app_commands.Choice(name="Plan (read-only + plan)", value="plan"),
        app_commands.Choice(name="Build (full access)", value="build"),
    ])
    async def cmd_access_grant(
        interaction: discord.Interaction, user: discord.Member,
        repo: str, mode: str = "explore",
    ):
        if not bot._is_owner(interaction.user.id):
            await interaction.response.send_message("Owner only", ephemeral=True)
            return
        await interaction.response.defer(ephemeral=True)
        canonical = match_name(repo, bot._store.list_repos())
        if not canonical:
            await interaction.followup.send(f"Repo `{repo}` not found.", ephemeral=True)
            return
        repo = canonical
        cfg = load_access_config()
        uid = str(user.id)
        if uid not in cfg.users:
            cfg.users[uid] = access_mod.UserAccess(user_id=uid, display_name=user.display_name)
        ua = cfg.users[uid]
        ua.display_name = user.display_name
        ua.repos[repo] = access_mod.RepoAccess(mode=mode)
        repo_names = list(ua.repos.keys())
        forum = await bot._forums.ensure_user_forum(user.id, user.display_name, repo_names)
        if forum:
            ua.forum_channel_id = str(forum.id)
        access_mod.save_access_config(cfg)

        # Auto-follow: add user to the repo's pinned threads. The startup pass
        # runs once per process, so it does not catch up on a grant made later.
        proj = bot._forums.forum_projects.get(repo)
        if proj:
            for tid in proj.post_ids:
                try:
                    ch = await bot.fetch_channel(int(tid))
                    if isinstance(ch, discord.Thread):
                        await ch.add_user(user)
                except Exception:
                    log.debug("Auto-follow failed for user %s thread %s", user.id, tid)

        await interaction.followup.send(
            f"Granted **{user.display_name}** access to `{repo}` "
            f"(mode: {mode})"
            + (f" in <#{forum.id}>" if forum else ""),
            ephemeral=True,
        )

    @access_group.command(name="revoke", description="Revoke user access")
    @app_commands.describe(user="User to revoke", repo="Repo name (omit for all)")
    async def cmd_access_revoke(
        interaction: discord.Interaction, user: discord.Member, repo: str = "",
    ):
        if not bot._is_owner(interaction.user.id):
            await interaction.response.send_message("Owner only", ephemeral=True)
            return
        await interaction.response.defer(ephemeral=True)
        cfg = load_access_config()
        uid = str(user.id)
        ua = cfg.users.get(uid)
        if not ua:
            await interaction.followup.send(
                f"**{user.display_name}** has no access grants.", ephemeral=True,
            )
            return
        if repo:
            ua.repos.pop(repo, None)
            msg = f"Revoked **{user.display_name}**'s access to `{repo}`."
        else:
            ua.repos.clear()
            msg = f"Revoked all access for **{user.display_name}**."
        if ua.forum_channel_id:
            if ua.repos:
                await bot._forums.sync_user_forum_tags(uid)
            else:
                guild = bot.get_guild(bot._guild_id)
                if guild:
                    forum = guild.get_channel(int(ua.forum_channel_id))
                    if forum and isinstance(forum, discord.ForumChannel):
                        try:
                            await forum.set_permissions(guild.get_member(user.id), overwrite=None)
                        except Exception:
                            pass
                msg += " Forum permissions removed."
        if not ua.repos and not ua.global_access:
            del cfg.users[uid]
        access_mod.save_access_config(cfg)
        await interaction.followup.send(msg, ephemeral=True)

    @access_group.command(name="list", description="Show all access grants")
    async def cmd_access_list(interaction: discord.Interaction):
        if not bot._is_owner(interaction.user.id):
            await interaction.response.send_message("Owner only", ephemeral=True)
            return
        await interaction.response.defer(ephemeral=True)
        cfg = load_access_config()
        if not cfg.users:
            await interaction.followup.send("No access grants.", ephemeral=True)
            return
        lines = []
        for uid, ua in cfg.users.items():
            forum_link = f" <#{ua.forum_channel_id}>" if ua.forum_channel_id else ""
            if not ua.control_room:
                forum_link += " (control room off)"
            if not ua.buttons:
                forum_link += " (buttons off)"
            if ua.global_access:
                lines.append(f"**{ua.display_name}** — all repos{forum_link}")
            else:
                for r, grant in ua.repos.items():
                    lines.append(
                        f"**{ua.display_name}** — `{r}` "
                        f"({grant.mode}, bash={grant.bash_policy}, "
                        f"limit={grant.max_daily_queries}/day){forum_link}"
                    )
        await interaction.followup.send("\n".join(lines) or "No grants.", ephemeral=True)

    async def _guest_entry(
        interaction: discord.Interaction, user: discord.Member,
    ) -> tuple[access_mod.AccessConfig, access_mod.UserAccess] | None:
        """Owner check, defer and lookup shared by the per-guest on/off switches."""
        if not bot._is_owner(interaction.user.id):
            await interaction.response.send_message("Owner only", ephemeral=True)
            return None
        await interaction.response.defer(ephemeral=True)
        cfg = load_access_config()
        ua = cfg.users.get(str(user.id))
        if not ua:
            await interaction.followup.send(
                f"**{user.display_name}** has no access grants.", ephemeral=True,
            )
            return None
        return cfg, ua

    _ON_OFF = [
        app_commands.Choice(name="on", value="on"),
        app_commands.Choice(name="off", value="off"),
    ]

    @access_group.command(
        name="control_room", description="Turn a guest's personal control room on or off",
    )
    @app_commands.describe(user="Guest to change", state="on or off")
    @app_commands.choices(state=_ON_OFF)
    async def cmd_access_control_room(
        interaction: discord.Interaction, user: discord.Member, state: str,
    ):
        found = await _guest_entry(interaction, user)
        if found is None:
            return
        cfg, ua = found
        uid = str(user.id)
        ua.control_room = state == "on"
        access_mod.save_access_config(cfg)
        if ua.control_room:
            await bot._forums.ensure_user_control_post(uid)
            msg = f"Control room on for **{user.display_name}**."
        elif await bot._forums.retire_user_control_room(uid):
            msg = f"Control room off for **{user.display_name}**, and removed."
        else:
            msg = (f"Control room off for **{user.display_name}**. Deleting the "
                   "existing one failed; the next restart tries again.")
        await interaction.followup.send(msg, ephemeral=True)

    @access_group.command(name="buttons", description="Turn every button on or off for a guest")
    @app_commands.describe(user="Guest to change", state="off hides all buttons in their threads")
    @app_commands.choices(state=_ON_OFF)
    async def cmd_access_buttons(
        interaction: discord.Interaction, user: discord.Member, state: str,
    ):
        found = await _guest_entry(interaction, user)
        if found is None:
            return
        cfg, ua = found
        uid = str(user.id)
        ua.buttons = state == "on"
        access_mod.save_access_config(cfg)
        await bot._forums.refresh_user_control_room(uid)
        if ua.buttons:
            note = "New cards in their threads carry buttons again; cards already posted stay bare."
        else:
            cleared = await bot.strip_hidden_buttons()
            note = f"New cards in their threads go out with no buttons; cleared {cleared} older ones."
        await interaction.followup.send(
            f"Buttons {state} for **{user.display_name}**. {note}", ephemeral=True,
        )

    @access_group.command(name="set", description="Change access settings")
    @app_commands.describe(
        user="User to modify", repo="Repo name",
        key="Setting to change", value="New value",
    )
    @app_commands.choices(key=[
        app_commands.Choice(name="mode", value="mode"),
        app_commands.Choice(name="bash", value="bash"),
        app_commands.Choice(name="daily_limit", value="daily_limit"),
    ])
    async def cmd_access_set(
        interaction: discord.Interaction, user: discord.Member,
        repo: str, key: str, value: str,
    ):
        if not bot._is_owner(interaction.user.id):
            await interaction.response.send_message("Owner only", ephemeral=True)
            return
        await interaction.response.defer(ephemeral=True)
        cfg = load_access_config()
        uid = str(user.id)
        ua = cfg.users.get(uid)
        if not ua or repo not in ua.repos:
            await interaction.followup.send(
                f"**{user.display_name}** has no grant for `{repo}`.", ephemeral=True,
            )
            return
        grant = ua.repos[repo]
        if key == "mode":
            if value not in ("explore", "plan", "build"):
                await interaction.followup.send("Mode must be explore, plan, or build.", ephemeral=True)
                return
            grant.mode = value
        elif key == "bash":
            if value not in ("allowlist", "full", "none"):
                await interaction.followup.send("Bash must be allowlist, full, or none.", ephemeral=True)
                return
            grant.bash_policy = value
        elif key == "daily_limit":
            try:
                grant.max_daily_queries = int(value)
            except ValueError:
                await interaction.followup.send("daily_limit must be a number.", ephemeral=True)
                return
        access_mod.save_access_config(cfg)
        await interaction.followup.send(
            f"Updated **{user.display_name}** `{repo}`: {key}={value}", ephemeral=True,
        )

    bot.tree.add_command(access_group)

    # --- Diagnostics toggle ---
    @bot.tree.command(
        name="diagnostics",
        description="Toggle diagnostic scaffolding for this repo",
        guild=guild_obj,
    )
    @app_commands.describe(toggle="on, off, or status")
    @app_commands.choices(toggle=[
        app_commands.Choice(name="on", value="on"),
        app_commands.Choice(name="off", value="off"),
        app_commands.Choice(name="status", value="status"),
    ])
    async def cmd_diagnostics(interaction: discord.Interaction, toggle: str = "status"):
        if await _refused(interaction):
            return
        await interaction.response.defer(ephemeral=True)

        # Resolve repo from current thread/forum
        repo_name: str | None = None
        channel_id = str(interaction.channel_id)
        lookup = bot._forums.thread_to_project(channel_id)
        if lookup:
            repo_name = lookup[0].repo_name
        elif isinstance(interaction.channel, discord.Thread):
            parent = interaction.channel.parent
            if parent and isinstance(parent, discord.ForumChannel):
                proj = bot._forums.forum_by_channel_id(str(parent.id))
                if proj:
                    repo_name = proj.repo_name

        if not repo_name:
            await interaction.followup.send("No repo linked to this channel.", ephemeral=True)
            return

        repo_path = bot._store.list_repos().get(repo_name, "")
        if not repo_path:
            await interaction.followup.send(f"Repo **{repo_name}** not found.", ephemeral=True)
            return

        test_json = _Path(repo_path) / ".claude" / "test.json"

        cfg = read_repo_config(repo_path, "test.json") or {}

        if toggle == "status":
            enabled = cfg.get("diagnostics", True)
            status = "**on**" if enabled else "**off**"
            await interaction.followup.send(
                f"Diagnostics: {status} for **{repo_name}**", ephemeral=True,
            )
            return

        # Update
        cfg["diagnostics"] = (toggle == "on")
        atomic_write_json(test_json, cfg)

        msg = (
            "build steps will scaffold diagnostic endpoints"
            if toggle == "on"
            else "build steps skip endpoint scaffolding"
        )
        await interaction.followup.send(
            f"Diagnostics **{toggle}** for **{repo_name}** — {msg}", ephemeral=True,
        )
