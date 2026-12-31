"""Cross-instance Claude CLI credential sync via Discord messages.

Allows one bot instance to push its Claude CLI OAuth credentials to Discord,
and another instance to pull and apply them — fixing expired auth remotely.

Credentials are encrypted with Fernet using a key derived from DISCORD_GUILD_ID
(shared across all instances).  Messages use the format:

    [AUTH_SYNC:from=<pc_name>] <encrypted_base64_blob>

Security model:
- Encrypted in transit (Fernet symmetric)
- Stored briefly in a private Discord channel
- Deleted immediately after consumption
- Never touches git
"""

from __future__ import annotations

import asyncio
import base64
import hashlib
import json
import logging
import os
import shutil
import subprocess
import sys
import time
from collections.abc import Container, Mapping
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any

from bot import config
from bot.engine import notices
from bot.procutil import run_capture
from bot.claude.auth_health import account_label
from bot.claude.auth_health import clear_cache as clear_auth_cache
from bot.claude.auth_health import credentials_usable, login_expiry
from bot.fsutil import atomic_write_text

if TYPE_CHECKING:
    from bot.discord.bot import ClaudeBot

log = logging.getLogger(__name__)

CREDENTIALS_PATH = Path.home() / config.PROVIDER_DIR_NAME / ".credentials.json"
AUTH_PREFIX = "[AUTH_SYNC:from="

# ---------------------------------------------------------------------------
# Encryption helpers (Fernet via cryptography, with stdlib fallback)
# ---------------------------------------------------------------------------

def _derive_key(shared_secret: str) -> bytes:
    """Derive a 32-byte Fernet key from a shared secret (guild ID)."""
    digest = hashlib.sha256(shared_secret.encode()).digest()
    return base64.urlsafe_b64encode(digest)


def _has_cryptography() -> bool:
    try:
        from cryptography.fernet import Fernet  # noqa: F401
        return True
    except ImportError:
        return False


def encrypt(data: dict, shared_secret: str) -> str:
    """Encrypt credentials dict → base64 string."""
    raw = json.dumps(data).encode()
    if _has_cryptography():
        from cryptography.fernet import Fernet
        return Fernet(_derive_key(shared_secret)).encrypt(raw).decode()
    # Fallback: base64 only (still better than plaintext)
    log.warning("cryptography not installed — using base64 encoding (not encrypted)")
    return base64.urlsafe_b64encode(raw).decode()


def decrypt(payload: str, shared_secret: str) -> dict:
    """Decrypt base64 string → credentials dict."""
    if _has_cryptography():
        from cryptography.fernet import Fernet
        raw = Fernet(_derive_key(shared_secret)).decrypt(payload.encode())
        return json.loads(raw)
    # Fallback: base64 only
    raw = base64.urlsafe_b64decode(payload.encode())
    return json.loads(raw)


# ---------------------------------------------------------------------------
# Credential I/O
# ---------------------------------------------------------------------------

def read_credentials() -> dict | None:
    """Read local Claude CLI credentials. Returns None if missing."""
    if not CREDENTIALS_PATH.exists():
        return None
    try:
        return json.loads(CREDENTIALS_PATH.read_text(encoding="utf-8"))
    except Exception:
        log.exception("Failed to read credentials file")
        return None


def put_credentials(path: Path, data: dict) -> None:
    """Replace a credentials file in one step, for its owner's eyes only.

    Raises ``OSError``, and then the old one is still there. It is put back only when
    the new one did not arrive as it was written, with its old time, because the bot
    reads a newer one as "signed in again".
    """
    path = Path(os.path.realpath(path))     # a link stays one
    text = json.dumps(data, indent=2)
    try:
        old, times = path.read_text(encoding="utf-8", errors="replace"), path.stat()
    except FileNotFoundError:
        old, times = None, None
    atomic_write_text(path, text)
    try:
        arrived = path.read_text(encoding="utf-8") == text
    except (OSError, ValueError):
        arrived = False
    if arrived:
        return
    if old is None or times is None:
        path.unlink(missing_ok=True)
    else:
        atomic_write_text(path, old)
        os.utime(path, ns=(times.st_atime_ns, times.st_mtime_ns))
    raise OSError("the credentials did not arrive as they were written")


def write_credentials(data: dict) -> bool:
    """Write credentials to Claude CLI path. Creates dir if needed."""
    try:
        put_credentials(CREDENTIALS_PATH, data)
        # A pulled credential set makes a previously-dead account usable again;
        # drop the memoized probe so the picker sees it on the very next spawn.
        clear_auth_cache()
        log.info("Wrote credentials to %s", CREDENTIALS_PATH)
        return True
    except Exception:
        log.exception("Failed to write credentials")
        return False


def verify_cli() -> bool:
    """Check if Claude CLI can authenticate (runs `claude --version`)."""
    try:
        result = run_capture([config.CLAUDE_BINARY, "--version"], timeout=15)
        return result.returncode == 0
    except Exception:
        log.debug("CLI verify failed", exc_info=True)
        return False


def credentials_look_valid() -> bool:
    """Quick check: credentials file exists and has a refreshToken."""
    creds = read_credentials()
    if not creds:
        return False
    oauth = creds.get("claudeAiOauth", {})
    return bool(oauth.get("refreshToken"))


# ---------------------------------------------------------------------------
# Message format helpers
# ---------------------------------------------------------------------------

def build_message(source_pc: str, encrypted_payload: str) -> str:
    """Build the Discord message string."""
    return f"{AUTH_PREFIX}{source_pc}] {encrypted_payload}"


def parse_message(content: str) -> tuple[str, str] | None:
    """Parse an AUTH_SYNC message → (source_pc, encrypted_payload) or None."""
    if not content.startswith(AUTH_PREFIX):
        return None
    try:
        rest = content[len(AUTH_PREFIX):]
        bracket_idx = rest.index("]")
        source_pc = rest[:bracket_idx]
        payload = rest[bracket_idx + 2:]  # skip "] "
        return source_pc, payload.strip()
    except (ValueError, IndexError):
        return None


# ---------------------------------------------------------------------------
# Discord operations (async, require running bot)
# ---------------------------------------------------------------------------

async def push_credentials(bot: ClaudeBot, channel_id: int) -> str | None:
    """Read local credentials, encrypt, and post to a Discord channel.

    Returns the posted message content on success, None on failure.
    """
    creds = read_credentials()
    if not creds:
        return None

    secret = str(config.DISCORD_GUILD_ID)
    encrypted = encrypt(creds, secret)
    msg_text = build_message(config.PC_NAME, encrypted)

    try:
        channel = bot.get_channel(channel_id) or await bot.fetch_channel(channel_id)
        await channel.send(msg_text)
        log.info("Auth credentials pushed to channel %s", channel_id)
        return msg_text
    except Exception:
        log.exception("Failed to push auth credentials")
        return None


def _from_a_bot_of_ours(bot: ClaudeBot, message: Any) -> bool:
    """The key of these messages is no secret, so what counts is who wrote one: this
    bot, or the one of the other machine (docs/design/peer-link.md)."""
    ours = {getattr(bot.user, "id", None), config.PEER_BOT_ID or None} - {None}
    return message.author.id in ours and message.webhook_id is None


async def pull_credentials(
    bot: ClaudeBot, channel_id: int
) -> str | None:
    """Scan channel for AUTH_SYNC messages, consume if found.

    Reads only what this bot or the one of the other machine wrote.
    Skips messages from this PC_NAME (don't consume own push).
    Returns source PC name on success, None if nothing found.
    """
    try:
        channel = bot.get_channel(channel_id) or await bot.fetch_channel(channel_id)
        async for msg in channel.history(limit=50):
            parsed = parse_message(msg.content)
            if not parsed:
                continue
            source_pc, payload = parsed
            if source_pc == config.PC_NAME:
                continue  # skip own push
            if not _from_a_bot_of_ours(bot, msg):
                log.warning("AUTH_SYNC: left one alone that no bot of ours wrote")
                continue

            # Decrypt and write
            secret = str(config.DISCORD_GUILD_ID)
            try:
                creds = decrypt(payload, secret)
            except Exception:
                log.warning("Failed to decrypt AUTH_SYNC from %s", source_pc)
                continue

            if not write_credentials(creds):
                continue

            # Clean up the message
            try:
                await msg.delete()
                log.info("Deleted consumed AUTH_SYNC message from %s", source_pc)
            except Exception:
                log.warning("Failed to delete AUTH_SYNC message", exc_info=True)

            return source_pc

    except Exception:
        log.exception("Failed to pull auth credentials")

    return None


async def tell_restored(bot: ClaudeBot, source: str, ok: bool, msg: str) -> None:
    """A login came from the other machine: *msg* for Discord, a notice for the app."""
    notifier = getattr(bot, "_notifier", None)
    checked = "It works." if ok else "The check of it failed, so you may have to sign in again."
    await notices.tell(
        bot._store, "login_back", "default", f"It came from {source}. {checked}",
        send=(lambda: notifier.broadcast(msg)) if notifier else None)


async def startup_auth_check(bot: ClaudeBot) -> None:
    """Startup hook: if local auth looks broken, try to pull from Discord.

    Called once during bot startup, after Discord is ready.
    Non-fatal — exceptions are caught by the caller.
    Claude-specific — skipped for other providers.
    """
    if config.PROVIDER != "claude":
        log.debug("Auth sync skipped — not using Claude provider")
        return

    if credentials_look_valid():
        log.debug("Local CLI credentials look valid — skipping auth sync")
        return

    log.warning("Local CLI credentials missing or invalid — checking for AUTH_SYNC")

    if not bot._lobby_channel_id:
        log.warning("No lobby channel — cannot check for auth sync")
        return

    source = await pull_credentials(bot, bot._lobby_channel_id)
    if source:
        ok = verify_cli()
        status = "verified" if ok else "written but CLI verify failed"
        msg = f"\U0001f511 Auth restored on **{config.PC_NAME}** from {source} — {status}"
        log.info("Auth sync from %s: %s", source, status)
        await tell_restored(bot, source, ok, msg)
    else:
        log.info("No AUTH_SYNC messages found — credentials still missing")


# ---------------------------------------------------------------------------
# Multi-account status (per CLAUDE_CONFIG_DIR)
# ---------------------------------------------------------------------------

@dataclass
class AccountStatus:
    """Snapshot of a single CLAUDE_CONFIG_DIR's auth state."""
    path: str                          # absolute config dir path
    label: str                         # short display label (e.g. ".claude")
    logged_in: bool                    # credentials.json present + has refreshToken
    email: str | None = None           # from .claude.json oauthAccount
    org: str | None = None             # organizationName
    account_uuid: str | None = None    # accountUuid
    cooldown_until: datetime | None = None  # tz-aware UTC
    error: str | None = None           # any read error to surface
    # This account is sitting out with an open alert. Kept apart from
    # ``logged_in`` (which it also clears) because the two need different
    # advice: a missing token is fixed by signing in, a server-side rejection
    # may not be. ``sideline_reason`` is the ``REASON_*`` string behind it,
    # empty when the account is fine, and is what lets a surface offer the
    # action that can actually help.
    sidelined: bool = False
    sideline_reason: str = ""
    # When the saved login runs out (tz-aware UTC), None when unknown. The
    # CLI renews the access token on its own, but not past this date.
    login_expires: datetime | None = None


def _read_account_identity(account_dir: Path) -> tuple[str | None, str | None, str | None]:
    """Read (email, org, accountUuid) from <dir>/.claude.json. None on miss."""
    cfg_path = account_dir / ".claude.json"
    if not cfg_path.exists():
        return None, None, None
    try:
        data = json.loads(cfg_path.read_text(encoding="utf-8"))
    except Exception:
        log.debug("Failed to read %s", cfg_path, exc_info=True)
        return None, None, None
    oauth = data.get("oauthAccount") or {}
    return (
        oauth.get("emailAddress"),
        oauth.get("organizationName"),
        oauth.get("accountUuid"),
    )


def _check_credentials_file(account_dir: Path) -> bool:
    """True if <dir>/.credentials.json has a refreshToken.

    Delegates to the shared cached probe so the auth panel, the startup
    validation and the runner's account picker all answer this question the
    same way (t-6614).
    """
    return credentials_usable(account_dir)


async def collect_account_statuses(
    account_dirs: list[str],
    cooldowns: dict[str, datetime] | None = None,
    sidelined: Container[str] | Mapping[str, str] = (),
) -> list[AccountStatus]:
    """Build AccountStatus list for the given dirs (off the event loop).

    ``sidelined`` names accounts sitting out with an open alert. A
    server-rejected one's credentials file still parses, so the on-disk check
    says "signed in", and this is the panel the outage notice links to, so
    without this it would cheerfully show a green tick for the very account
    The Ark just reported as signed out, offering "Re-login" where the user
    needs "Log in".

    Pass ``StateStore.sidelined_account_reasons()`` (a mapping) rather than
    the bare name set to have each status carry *why*, which is what a caller
    needs to offer the right button. Any container still works and simply
    leaves the reason empty.
    """
    cooldowns = cooldowns or {}
    reasons = sidelined if isinstance(sidelined, Mapping) else {}

    def _build() -> list[AccountStatus]:
        out: list[AccountStatus] = []
        for raw in account_dirs:
            p = Path(raw).expanduser()
            # Same short name The Ark notice, /status, the dashboard and the
            # login terminal all use.  The raw directory name would show
            # `.claude-klerk` on the one panel the outage notice ("`klerk` is
            # signed out") links to — the user has to work out that those are
            # the same account, on the screen where they're least sure.
            label = account_label(p)
            try:
                is_sidelined = raw in sidelined or str(p) in sidelined
                reason = reasons.get(raw) or reasons.get(str(p)) or ""
                logged_in = _check_credentials_file(p) and not is_sidelined
                email, org, uuid_ = _read_account_identity(p)
                out.append(AccountStatus(
                    path=str(p),
                    label=label,
                    logged_in=logged_in,
                    sidelined=is_sidelined,
                    sideline_reason=reason,
                    email=email,
                    org=org,
                    account_uuid=uuid_,
                    cooldown_until=cooldowns.get(str(p)) or cooldowns.get(raw),
                    login_expires=login_expiry(p),
                ))
            except Exception as exc:
                out.append(AccountStatus(
                    path=str(p), label=label, logged_in=False, error=str(exc),
                ))
        return out

    return await asyncio.to_thread(_build)


# ---------------------------------------------------------------------------
# Console / login terminal helpers
# ---------------------------------------------------------------------------

def host_can_show_console() -> bool:
    """Best-effort: can this host pop up an interactive terminal window?

    On Windows we want all three: an active console session, the bot
    process is attached to an interactive window station (not Services-0x0),
    and SESSIONNAME is set (i.e. running as a logged-in user, not SYSTEM).
    On POSIX a DISPLAY/WAYLAND_DISPLAY is required for a GUI terminal.
    """
    if sys.platform == "win32":
        try:
            import ctypes
            session_id = ctypes.windll.wtsapi32.WTSGetActiveConsoleSessionId()
            if session_id == 0xFFFFFFFF:
                return False
            user32 = ctypes.windll.user32
            hwinsta = user32.GetProcessWindowStation()
            if not hwinsta:
                return False
            # SESSIONNAME unset on Service accounts
            if not os.environ.get("SESSIONNAME"):
                return False
            return True
        except Exception:
            log.debug("host_can_show_console: Windows probe failed", exc_info=True)
            return False
    # POSIX
    return bool(os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY"))


def launch_login_terminal(account_dir: str) -> bool:
    """Spawn an interactive terminal window running `claude /login` for *account_dir*.

    Returns True if the spawn was attempted successfully.  The user must
    complete the OAuth flow in that window — we do not block.
    """
    binary = config.CLAUDE_BINARY
    p = Path(account_dir).expanduser()
    try:
        if sys.platform == "win32":
            CREATE_NEW_CONSOLE = 0x00000010
            env = os.environ.copy()
            env["CLAUDE_CONFIG_DIR"] = str(p)
            cmd = f'cmd.exe /k "set CLAUDE_CONFIG_DIR={p} && \"{binary}\""'
            subprocess.Popen(
                cmd, shell=True, env=env, creationflags=CREATE_NEW_CONSOLE,
            )
            log.info("Spawned login terminal for %s", p)
            return True
        # POSIX — try common terminal emulators, newest conventions first.
        #
        # Each entry is (program, args-before-command). The flag is NOT
        # uniform: GNOME dropped `-e` in favour of `-- cmd…`, kgx/ptyxis
        # followed it, while konsole/xterm/xfce4-terminal still take `-e`.
        # Passing `-e` to a modern gnome-terminal makes it exit non-zero
        # without ever showing a window.
        env = os.environ.copy()
        env["CLAUDE_CONFIG_DIR"] = str(p)
        candidates = (
            ("gnome-terminal", ["--"]),
            ("kgx", ["--"]),
            ("ptyxis", ["--"]),
            ("konsole", ["-e"]),
            ("xfce4-terminal", ["-e"]),
            ("alacritty", ["-e"]),
            ("kitty", ["-e"]),
            ("x-terminal-emulator", ["-e"]),
            ("xterm", ["-e"]),
        )
        for term, flag in candidates:
            if not shutil.which(term):
                continue
            try:
                proc = subprocess.Popen([term, *flag, binary], env=env)
            except OSError:
                log.debug("Terminal %s failed to spawn", term, exc_info=True)
                continue
            # A terminal that launches and dies (wrong flag, no display,
            # missing font config) used to be reported as a success, so the
            # user was told login was open when nothing had happened. Give it
            # a moment, then judge by exit CODE — not by whether it exited.
            # gnome-terminal, kgx and ptyxis are D-Bus clients: they hand the
            # window to a separate server process and return 0 straight away,
            # so "already exited" alone would reject the terminals most likely
            # to be installed on this desktop.
            time.sleep(0.6)
            if proc.poll() is not None and proc.returncode != 0:
                log.debug(
                    "Terminal %s exited with rc=%s — trying next",
                    term, proc.returncode,
                )
                continue
            log.info("Spawned %s for login on %s", term, p)
            return True
        log.warning(
            "No usable terminal emulator for login on %s. Run manually: "
            "CLAUDE_CONFIG_DIR=%s %s",
            p, p, binary,
        )
        return False
    except Exception:
        log.exception("Failed to spawn login terminal for %s", p)
        return False
