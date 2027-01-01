"""Command-based deploys and the Reboot button, out of interactions.py.

The deploy gate (``missing_predecessor_release``) runs in ``execute_deploy``
ahead of the safety-net ``git push origin HEAD``: pushing first is the
irreversible half. See docs/design/release-ancestry.md, "A higher version
number is not proof the release is in there".
"""

from __future__ import annotations

import asyncio
import logging
import time
from typing import TYPE_CHECKING

import discord

from bot import config as bot_config
from bot.claude import sandbox
from bot.claude.runner import missing_predecessor_release
from bot.discord.reach import DiscordAway
from bot.discord.taps import Tap
from bot.engine import notices
from bot.engine.deploy import LastRun, what_runs
from bot.platform.redact import redact_secrets

if TYPE_CHECKING:
    from bot.discord.bot import ClaudeBot

log = logging.getLogger(__name__)


# --- Deploy status message management (keeps control rooms clean) ---

_deploy_status_msgs: dict[str, int] = {}  # repo_name → message_id

# Repos a deploy is going on for. Claimed with no await, so two taps, here or in
# the own app, cannot push and deploy the same repo twice.
_deploying: set[str] = set()


# How the last one of each repo went, whoever started it. In memory: a failure is
# also a notice, and that one is kept.
_last: dict[str, LastRun] = {}
OUTPUT_CHARS = 1500


def deploying() -> frozenset[str]:
    return frozenset(_deploying)


def last_runs() -> dict[str, LastRun]:
    return dict(_last)


class DeployStatus:
    """Manages a single editable deploy status message in a control room.

    Used only for command-based deploys (not self-managed reboots).
    Posted and edited by the bot itself, never through an interaction: a deploy can
    take longer than its 15 minutes, and one from the own app has none.
    """

    def __init__(self, channel: discord.abc.Messageable, msg: discord.Message,
                 repo_name: str, store: object | None = None):
        self._channel = channel
        self._msg = msg
        self._repo_name = repo_name
        self._store = store
        self.id = msg.id

    async def update(self, content: str) -> None:
        """Edit the status message. Cached object first, fetch fallback."""
        # Deploy output is a command's stdout: it can print an env or a key.
        content = redact_secrets(content)
        # Truncate to safe limit (leave room for formatting overhead)
        if len(content) > 1900:
            lines = content[:1850].rsplit("\n", 1)[0]
            if "```" in content and not lines.endswith("```"):
                lines += "\n```"
            content = lines
        try:
            await self._msg.edit(content=content)
        except DiscordAway:
            return  # the deploy itself goes on
        except (discord.NotFound, discord.HTTPException):
            try:
                self._msg = await self._channel.fetch_message(self.id)
                await self._msg.edit(content=content)
            except DiscordAway:
                return
            except (discord.NotFound, discord.HTTPException):
                # Message gone — send new one as fallback
                self._msg = await self._channel.send(content)
                self.id = self._msg.id
                _deploy_status_msgs[self._repo_name] = self.id

    async def delete(self) -> None:
        """Delete the status message. Persist ID to state on failure for startup cleanup."""
        _deploy_status_msgs.pop(self._repo_name, None)
        try:
            await self._msg.delete()
        except discord.NotFound:
            pass  # Already gone
        except Exception:
            # Rate limit, network error, etc. — try fetch fallback
            try:
                msg = await self._channel.fetch_message(self.id)
                await msg.delete()
            except discord.NotFound:
                pass  # Already gone
            except Exception:
                self._persist_for_cleanup()

    def _persist_for_cleanup(self) -> None:
        """Persist message ID to state.json for startup cleanup."""
        if not self._store:
            return
        try:
            state = self._store.get_platform_state("discord")
            pending = state.get("deploy_status_msgs", {})
            pending[self._repo_name] = self.id
            state["deploy_status_msgs"] = pending
            self._store.set_platform_state("discord", state, persist=True)
            log.warning("Persisted orphaned deploy status msg %s for cleanup", self.id)
        except Exception:
            log.debug("Failed to persist deploy status msg for cleanup", exc_info=True)


async def _start_deploy_status(
    channel: discord.abc.Messageable, repo_name: str, initial_text: str,
    store: object | None = None,
) -> DeployStatus | None:
    """Post the status message, after removing the previous one. None when Discord
    does not take it: a deploy does not wait for its own status line."""
    old_msg_id = _deploy_status_msgs.pop(repo_name, None)
    if old_msg_id:
        try:
            old_msg = await channel.fetch_message(old_msg_id)
            await old_msg.delete()
        except (discord.NotFound, discord.HTTPException):
            pass  # Already gone, and its entry with it
    try:
        msg = await channel.send(initial_text)
    except Exception:
        log.warning("Deploy: could not post the status for %s", repo_name, exc_info=True)
        return None
    _deploy_status_msgs[repo_name] = msg.id
    return DeployStatus(channel, msg, repo_name, store=store)


_CHANGED = "The deploy command changed. Look at it again."


async def approve_deploy(bot: ClaudeBot, repo_name: str, *, shown: tuple[str, str] | None = None) -> Tap:
    """Approve a file-sourced deploy config, so the repo can be deployed.

    ``shown`` is what the one who approves has read, see ``what_runs``. The file can
    change while they look at it, and then it is not what they said yes to.
    """
    config = bot._store.get_deploy_config(repo_name)
    if not config:
        return Tap("stale", "No deploy config found.")
    repo_path = bot._store.list_repos().get(repo_name)
    now = what_runs(config, repo_path or "")
    fingerprint = None
    if repo_path and sandbox.is_sandboxed(bot._store, repo_path):
        fingerprint = await asyncio.to_thread(sandbox.deploy_fingerprint, repo_path, config)
        config = bot._store.get_deploy_config(repo_name) or {}
    if what_runs(config, repo_path or "") != now or shown not in (None, now):
        return Tap("stale", _CHANGED)
    config["approved"] = True
    if fingerprint is not None:
        config["approved_fingerprint"] = fingerprint
    bot._store.set_deploy_config(repo_name, config)
    asyncio.create_task(bot._forums.refresh_control_room(repo_name))
    return Tap("done", f"Deploy approved for **{repo_name}**: `{now[0]}`")


async def _handle_approve_deploy(
    bot: ClaudeBot, interaction: discord.Interaction, repo_name: str,
) -> None:
    """Approve a file-sourced deploy config so the Reboot button becomes active."""
    tap = await approve_deploy(bot, repo_name)
    await interaction.followup.send(tap.text, ephemeral=True)


async def execute_deploy(
    bot: ClaudeBot,
    repo_name: str,
    deploy_config: dict,
    *,
    status_callback=None,
) -> tuple[bool, str, str]:
    """``_run_deploy``, and what stays of it: how it went, and for a failure the
    owner's notice, which stands until a good one. What a command prints can hold
    a key, so it is redacted here, before anything is cut."""
    success, output, error = await _run_deploy(
        bot, repo_name, deploy_config, status_callback=status_callback)
    output, error = redact_secrets(output).strip("\n"), redact_secrets(error)
    _note_last(bot, repo_name, success, error, output)
    return success, output[:OUTPUT_CHARS], error


def _note_last(bot: ClaudeBot, repo_name: str, ok: bool, error: str, output: str) -> None:
    """How it went, for the project's page and as a notice, so the two never say
    something else. ``error`` and ``output`` are redacted."""
    # The end, because that is where it says what went wrong.
    _last[repo_name] = LastRun(ok, error, output[-OUTPUT_CHARS:], time.time())
    if ok:
        notices.clear(bot._store, "deploy_failed", repo_name)
    else:
        notices.keep(bot._store, "deploy_failed", repo_name, error, name=repo_name, repo=repo_name)


async def _run_deploy(
    bot: ClaudeBot,
    repo_name: str,
    deploy_config: dict,
    *,
    status_callback=None,
) -> tuple[bool, str, str]:
    """Run a command-based deploy for a repo.

    Decoupled from discord.Interaction so it can be called from both
    button handlers and programmatic triggers (auto-fix redeploy).

    Returns (success, output, error_summary).
    """
    command = deploy_config["command"]
    repo_path = bot._store.list_repos().get(repo_name)
    if not repo_path:
        return False, "", f"Repo `{repo_name}` not found"

    _, cwd = what_runs(deploy_config, repo_path)

    async def _status(msg: str) -> None:
        if status_callback:
            await status_callback(msg)

    # A deploy runs outside the sandbox, and a session there can land a change to
    # the script it runs, so what the owner approved has to be what is on disk.
    if sandbox.is_sandboxed(bot._store, repo_path):
        fingerprint = await asyncio.to_thread(sandbox.deploy_fingerprint, repo_path, deploy_config)
        if deploy_config.get("approved_fingerprint") != fingerprint:
            stored = dict(deploy_config, approved=False)
            stored.pop("approved_fingerprint", None)
            bot._store.set_deploy_config(repo_name, stored)
            asyncio.create_task(bot._forums.refresh_control_room(repo_name))
            return False, "", (
                f"Deploy refused: **{repo_name}** is sandboxed and its deploy command or "
                "script changed since you approved it. Read the change, then approve it "
                "again on the project's page in the app or in the Control Room."
            )

    # Release containment gate. This runs before the push, not after: the
    # push is what publishes the revert, and a deploy that has already gone
    # out cannot be warned about usefully. A tree that does not contain its
    # own newest release ships older code under a newer version. Refusing
    # is recoverable (merge the tag in and press Deploy again), shipping it
    # is not.
    if bot_config.RELEASE_ANCESTRY_CHECK:
        missing = await asyncio.to_thread(
            missing_predecessor_release, repo_path, "HEAD",
        )
        if missing:
            log.error(
                "Deploy of %s blocked: HEAD does not contain release %s",
                repo_name, missing,
            )
            return False, "", (
                f"Release `{missing}` is not in `HEAD`, so deploying would revert it. "
                f"Merge that tag into the branch first, or delete it if it was "
                f"never meant to ship."
            )

    # Push to origin before deploying (safety net)
    await _status("\U0001f680 Pushing to origin...")
    try:
        push_proc = await asyncio.create_subprocess_exec(
            "git", "-C", repo_path, "push", "origin", "HEAD",
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.STDOUT,
        )
        push_out, _ = await asyncio.wait_for(
            push_proc.communicate(), timeout=30,
        )
        if push_proc.returncode != 0:
            push_output = push_out.decode(errors="replace")[:1500]
            await _status(
                f"Push failed (exit {push_proc.returncode}), deploying anyway...\n```\n{push_output}\n```"
            )
    except asyncio.TimeoutError:
        try:
            push_proc.kill()
        except ProcessLookupError:
            pass
        await _status("Push timed out (30s). Proceeding with deploy...")
    except Exception as e:
        await _status(f"Push error: {e}. Proceeding with deploy...")

    await _status(f"\U0001f680 Running: `{command}`...")

    ds = bot._store.get_deploy_state(repo_name)
    proc = None
    try:
        proc = await asyncio.create_subprocess_shell(
            command, cwd=cwd,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.STDOUT,
        )
        raw_timeout = deploy_config.get("timeout", 600)
        deploy_timeout = max(10, min(int(raw_timeout), 3600)) if isinstance(raw_timeout, (int, float)) else 600
        stdout, _ = await asyncio.wait_for(proc.communicate(), timeout=deploy_timeout)
        output = stdout.decode(errors="replace")

        if proc.returncode == 0:
            if ds:
                ds.last_deploy_error = None
                ds.boot_version = ds.current_version
                ds.boot_ref = ds.current_ref
                ds.pending_sessions.clear()
                ds.pending_changes.clear()
                ds.auto_fix_attempt = 0
                ds.auto_fix_thread_id = None
                bot._store.set_deploy_state(repo_name, ds)
                # Also reset generic auto-fix state for deploy trigger
                from bot.store.records import AutoFixState
                bot._store.set_auto_fix_state(repo_name, "deploy", AutoFixState())
            return True, output, ""
        else:
            err_summary = ""
            if output.strip():
                for line in reversed(output.strip().splitlines()):
                    line = line.strip()
                    if line and not line.startswith("---"):
                        err_summary = redact_secrets(line)[:200]
                        break
            err_summary = err_summary or f"Exit code {proc.returncode}"
            if ds:
                ds.last_deploy_error = err_summary
                bot._store.set_deploy_state(repo_name, ds)
            return False, output, err_summary
    except asyncio.TimeoutError:
        if proc:
            try:
                proc.kill()
            except ProcessLookupError:
                pass
        err = f"Timed out ({deploy_timeout}s)"
        if ds:
            ds.last_deploy_error = err
            bot._store.set_deploy_state(repo_name, ds)
        return False, "", err
    except Exception as e:
        err = str(e)[:200]
        if ds:
            ds.last_deploy_error = err
            bot._store.set_deploy_state(repo_name, ds)
        return False, "", err


async def _spawn_deploy_fix(
    bot: ClaudeBot,
    repo_name: str,
    deploy_config: dict,
    error_output: str,
    error_summary: str,
) -> None:
    """Auto-spawn a fix session after deploy failure.

    Delegates to the generic auto-fix primitive. If auto_fix_redeploy is
    enabled, re-runs the deploy after a successful merge.
    Syncs AutoFixState back to DeployState for control room display.
    """
    from bot.engine.auto_fix import spawn_fix_session

    command = deploy_config.get("command", "?")
    prompt = (
        f"The deploy command `{command}` failed.\n\n"
        f"**Error:** {error_summary}\n\n"
    )
    if error_output.strip():
        prompt += f"**Full output:**\n```\n{error_output}\n```\n\n"
    prompt += (
        "Diagnose the issue and fix it. The deploy command runs in the repo root. "
        "Focus on what would cause this specific error."
    )

    # Build redeploy callback if enabled
    on_success = None
    if deploy_config.get("auto_fix_redeploy"):
        async def _redeploy() -> None:
            await execute_deploy(bot, repo_name, deploy_config)
        on_success = _redeploy

    # Sync AutoFixState → DeployState for control room display
    def _sync_deploy_state(channel_id: str) -> None:
        ds = bot._store.get_deploy_state(repo_name)
        if ds:
            afs = bot._store.get_auto_fix_state(repo_name, "deploy")
            ds.auto_fix_attempt = afs.attempt
            ds.auto_fix_thread_id = afs.thread_id
            bot._store.set_deploy_state(repo_name, ds)

    await spawn_fix_session(
        bot, repo_name,
        trigger="deploy",
        fix_prompt=prompt,
        max_retries=deploy_config.get("auto_fix_retries", 1),
        max_cost_usd=2.0,
        on_success=on_success,
        on_started=_sync_deploy_state,
    )

    # Final sync after chain completes (thread_id now None)
    _sync_deploy_state("")


async def _post_deploy_healthcheck(
    bot: ClaudeBot,
    repo_name: str,
    deploy_config: dict,
    healthcheck: dict,
) -> bool:
    """Wait, then run health check commands. Trigger auto-fix if unhealthy.

    Returns True when all checks pass (or none are configured), False on
    any failure/timeout — fleet ship gates its verify-back fan-out on this.
    Existing callers fire-and-forget via create_task and ignore the value.
    """
    from bot.engine.auto_fix import spawn_fix_session

    delay = healthcheck.get("delay_secs", 30)
    commands = healthcheck.get("commands", [])
    if not commands:
        return True

    await asyncio.sleep(delay)

    repo_path = bot._store.list_repos().get(repo_name, "")

    def unwell(what: str, output: str = "") -> None:
        """The deploy itself worked, and what it put there does not."""
        _note_last(bot, repo_name, False, redact_secrets(what), redact_secrets(output).strip("\n"))

    for cmd in commands:
        try:
            proc = await asyncio.create_subprocess_shell(
                cmd, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT,
                cwd=repo_path or None,
            )
            stdout, _ = await asyncio.wait_for(proc.communicate(), timeout=30)
            if proc.returncode != 0:
                output = stdout.decode(errors="replace")
                error_output = output[:1500]
                log.warning("Health check failed for %s: %s (exit %d)",
                            repo_name, cmd, proc.returncode)
                unwell(f"The check after it failed (exit {proc.returncode}): {cmd}", output)

                if deploy_config.get("auto_fix"):
                    prompt = (
                        f"Post-deploy health check `{cmd}` failed (exit {proc.returncode}).\n\n"
                    )
                    if error_output.strip():
                        prompt += f"**Output:**\n```\n{error_output}\n```\n\n"
                    prompt += (
                        "Diagnose why this health check fails after a successful deploy. "
                        "Focus on recent changes that could cause this."
                    )

                    async def _redeploy() -> None:
                        await execute_deploy(bot, repo_name, deploy_config)

                    await spawn_fix_session(
                        bot, repo_name,
                        trigger="healthcheck",
                        fix_prompt=prompt,
                        max_retries=1,
                        max_cost_usd=1.5,
                        on_success=_redeploy if deploy_config.get("auto_fix_redeploy") else None,
                    )
                return False
        except asyncio.TimeoutError:
            log.warning("Health check timed out for %s: %s", repo_name, cmd)
            unwell(f"The check after it took too long: {cmd}")
            return False
        except Exception:
            log.exception("Health check error for %s: %s", repo_name, cmd)
            unwell(f"The check after it could not run: {cmd}")
            return False

    log.info("All health checks passed for %s", repo_name)
    return True


async def _handle_reboot_repo(
    bot: ClaudeBot, interaction: discord.Interaction, repo_name: str,
) -> None:
    """Execute a reboot/deploy for a repo based on its deploy config."""
    tap = start_deploy(bot, repo_name, interaction.channel, str(interaction.channel_id))
    # For a command the status message says it. Only who tapped sees the rest.
    if tap.text:
        await interaction.followup.send(tap.text, ephemeral=True)
    if tap.after:
        await tap.after()


def start_deploy(
    bot: ClaudeBot, repo_name: str, channel: discord.abc.Messageable, channel_id: str,
    *, shown: tuple[str, str] | None = None,
) -> Tap:
    """Reboot or deploy a repo, as its config says. ``channel`` is where the status
    goes, the repo's Control Room. ``shown`` is what whoever tapped has read, see
    ``what_runs``: another command by now does not run. Claims the repo: ``after``
    must be run. It gives whether the deploy worked and what went wrong, or None for
    a restart."""
    config = bot._store.get_deploy_config(repo_name)
    if not config or not config.get("approved"):
        return Tap("refused", "Deploy not configured or not approved.")
    if shown is not None and shown != what_runs(config, bot._store.list_repos().get(repo_name) or ""):
        return Tap("stale", _CHANGED)
    if repo_name in _deploying:
        return Tap("stale", "A deploy of this repo is already running.")
    if config.get("method", "command") == "self":
        # Not while already draining. A soft drain (a deferred reboot waiting on
        # running work) is let through: the tap is how the owner forces it, as
        # /reboot does.
        if bot._runner.is_draining and not bot._runner.is_soft_draining:
            return Tap("stale", "Reboot already in progress.")
        text, work = "Reboot initiated.", _reboot_self(bot, repo_name, channel_id)
    else:
        if not bot._store.list_repos().get(repo_name):
            return Tap("refused", f"Repo `{repo_name}` not found, the deploy config may be stale.")
        text, work = "", _deploy_with_command(bot, repo_name, config, channel)
    _deploying.add(repo_name)  # No await between the check and this line.

    async def go() -> tuple[bool, str] | None:
        try:
            return await work
        finally:
            _deploying.discard(repo_name)
            asyncio.create_task(bot._forums.refresh_control_room(repo_name))
            asyncio.create_task(bot._refresh_dashboard())

    return Tap("done", text, go)


async def _reboot_self(bot: ClaudeBot, repo_name: str, channel_id: str) -> None:
    """The bot's own deploy is a restart. Its status is in the Control Room's embed."""
    ds = bot._store.get_deploy_state(repo_name)
    msg = f"Reboot requested from control room ({repo_name})"
    if ds and ds.pending_changes:
        msg += f" ({len(ds.pending_changes)} pending changes)"

    if bot._runner.is_busy:
        ids = ", ".join(bot._runner.active_ids) or "(between steps)"
        await bot._forums.refresh_control_room(
            repo_name, drain_status=f"Waiting for active work: {ids}",
        )
        idle = await bot._runner.wait_until_idle(timeout=300)
        if not idle:
            remaining = ", ".join(bot._runner.active_ids)
            await bot._forums.refresh_control_room(repo_name, drain_status=(
                f"Timed out, force-rebooting with "
                f"{bot._runner.active_count} still running: {remaining}"
            ))

    # force=True: the owner asked, and the wait above already gave active work its
    # time, so the busy check is not for this one.
    bot._runner.request_reboot({
        "message": msg, "channel_id": channel_id, "platform": "discord",
    }, force=True)
    # NOTE: Do NOT reset deploy state here: capture_boot_baselines() does it on
    # the next startup, when it detects self_managed=True.


async def _deploy_with_command(
    bot: ClaudeBot, repo_name: str, config: dict, channel: discord.abc.Messageable,
) -> tuple[bool, str]:
    # One status message for the whole deploy, deleted at the end.
    status = await _start_deploy_status(channel, repo_name, "Pushing to origin…", store=bot._store)

    async def say(text: str) -> None:
        if status:
            await status.update(text)

    success, output, err_summary = await execute_deploy(
        bot, repo_name, config, status_callback=say,
    )
    shown = f"\n```\n{output}\n```" if output.strip() else ""
    if success:
        await say(f"\u2705 Deploy successful.{shown}")
        healthcheck = config.get("healthcheck")
        if healthcheck:
            asyncio.create_task(_post_deploy_healthcheck(bot, repo_name, config, healthcheck))
    else:
        await say(f"\u274c Deploy failed.{shown}" if shown else f"\u274c Deploy failed: {err_summary}")
        if config.get("auto_fix"):
            asyncio.create_task(_spawn_deploy_fix(bot, repo_name, config, output, err_summary))
    if status:
        await status.delete()
    return success, err_summary
