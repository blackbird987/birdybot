"""DiscordMessenger — implements the Messenger protocol for Discord."""

from __future__ import annotations

import asyncio
import io
import logging
from collections.abc import Callable
from pathlib import Path

import aiohttp
import discord

from bot.discord import formatter as discord_fmt
from bot.discord import mirror
from bot.discord.formatter import apply_discord_safety
from bot.discord.reach import DiscordAway
from bot.platform.base import ButtonSpec, CardSpec, MessageHandle, PageSpec
from bot.platform.formatting import FinalizeInfo
from bot.platform.outgoing import text_to_send
from bot.platform.recording import Owed, may_send, owed_text, send_line
from bot.platform.redact import redact_secrets
from bot.store import event_log

log = logging.getLogger(__name__)

# --- The outbound secret filter's exit point ---------------------------------
#
# Every method below that puts session-derived text on Discord runs it through
# redact_secrets first: embed descriptions, titles, fields, footers, captions,
# and the text of uploaded files. Call sites redact too; the filter is
# idempotent, so a value hidden twice reads the same. See
# docs/design/secret-intake.md, "Outbound filter".
#
# Direct ``channel.send`` / ``thread.send`` calls outside this class that carry
# session output redact on their own: prompt_review.py (the reviewer's report),
# forums.py (the archive entry and the session transcript fallback),
# app_inbox.py (what the owner sent from the own app),
# log_triage.py (the verdict) and deploy_flow.py (deploy output). Left out on
# purpose: alerts.py and monitoring.py (bot-built status lines), wizard.py and
# slash_commands.py (setup prompts and command replies the bot writes),
# interactions.py followups (button acknowledgements), dashboard.py (counts and
# names), forums.py's one-time archive channel migration (re-posts messages the
# bot already posted), memes.py (a video file, binary) and peer_link.py (its own
# confinement and redaction, bot/peer_export.py).


def _redacted(text):
    """redact_secrets for an optional string."""
    return redact_secrets(text) if text else text


def _safe(text: str, limit: int = 4096) -> str:
    """Hide secrets, then make the text Discord-safe. Never the other way
    round: the safety pass truncates, which could cut a key in half."""
    return apply_discord_safety(redact_secrets(text or ""), limit=limit)


def _with_names(text: str, message: discord.Message) -> str:
    """What someone wrote, and what they put next to it."""
    names = ", ".join(a.filename for a in message.attachments)
    return f"{text}\n[attached: {names}]".strip() if names else text


def _upload(file_path: str, filename: str) -> discord.File:
    """A Discord attachment, text filtered in memory. The file on disk is
    never modified: it is the bot's own record of what the session wrote."""
    try:
        text = text_to_send(Path(file_path))
    except OSError:
        text = None
    return discord.File(file_path if text is None else io.BytesIO(text), filename=filename)


# Button style map: action prefix -> Discord button style
_STYLE_MAP = {
    "merge:": discord.ButtonStyle.success,     # Green
    "build:": discord.ButtonStyle.success,
    "commit:": discord.ButtonStyle.success,
    "done:": discord.ButtonStyle.success,
    "kill:": discord.ButtonStyle.danger,       # Red
    "discard:": discord.ButtonStyle.danger,
    "cancel_pending:": discord.ButtonStyle.danger,  # Red — matches Cancel intent
    "steer:": discord.ButtonStyle.primary,     # Blue — matches other action buttons
    "retry:": discord.ButtonStyle.primary,     # Blue
    "plan:": discord.ButtonStyle.primary,        # Blue
    "review_plan:": discord.ButtonStyle.primary,
    "apply_revisions:": discord.ButtonStyle.primary,
    "review_code:": discord.ButtonStyle.primary,
    "mode_build:": discord.ButtonStyle.success,    # Green
    "mode_plan:": discord.ButtonStyle.primary,     # Blue
    "mode_explore:": discord.ButtonStyle.primary,  # Blue
    "autopilot:": discord.ButtonStyle.success,     # Green
    "autopilot_hold:": discord.ButtonStyle.primary,  # Blue — test before merge
    "build_and_ship:": discord.ButtonStyle.success, # Green
    "continue_autopilot:": discord.ButtonStyle.success,  # Green
    "continue_ppu:": discord.ButtonStyle.danger,           # Red — signals cost
    "resolve_merge:": discord.ButtonStyle.primary,         # Blue — primary action on merge-failed
    "resolve_cancel:": discord.ButtonStyle.danger,         # Red — cancels in-flight resolver
    "secret_forget:": discord.ButtonStyle.danger,
    "secret_replace:": discord.ButtonStyle.primary,
    "secret_hold_yes:": discord.ButtonStyle.primary,
    "secret_hold_pk:": discord.ButtonStyle.danger,
    "secret_allow:": discord.ButtonStyle.success,
    "secret_deny:": discord.ButtonStyle.danger,
    "choice:": discord.ButtonStyle.primary,      # Blue: an answer to the question above
}


def _button_style(callback_data: str) -> discord.ButtonStyle:
    """Determine button style from callback data prefix."""
    for prefix, style in _STYLE_MAP.items():
        if callback_data.startswith(prefix):
            return style
    return discord.ButtonStyle.secondary  # Gray default


def _buttons_to_view(
    buttons: list[list[ButtonSpec]] | None,
) -> discord.ui.View | None:
    """Convert ButtonSpec rows to a discord.py View. Discord max is 5 rows."""
    if not buttons:
        return None
    view = discord.ui.View(timeout=None)
    for row_idx, row in enumerate(buttons[:5]):  # Discord limit: 5 rows
        for btn_spec in row:
            button = discord.ui.Button(
                label=btn_spec.label,
                custom_id=btn_spec.callback_data,
                style=_button_style(btn_spec.callback_data),
                row=row_idx,
            )
            view.add_item(button)
    return view


_UNCHANGED = object()


def view_without_rows(message: discord.Message, prefix: str):
    """The message's buttons less every row holding a button whose id starts
    with ``prefix``. ``_UNCHANGED`` when no such row exists, None when nothing
    is left (Discord removes the component area on ``view=None``)."""
    view = discord.ui.View.from_message(message, timeout=None)
    rows = {
        item.row for item in view.children
        if str(getattr(item, "custom_id", "") or "").startswith(prefix)
    }
    if not rows:
        return _UNCHANGED
    for item in list(view.children):
        if item.row in rows:
            view.remove_item(item)
    return view if view.children else None


_CARD_COLORS = {
    "green": discord.Color.green,
    "gold": discord.Color.gold,
    "blurple": discord.Color.blurple,
    "red": discord.Color.red,
}
# Discord's attachment ceiling for a bot without boosts.
_CARD_IMAGE_MAX_BYTES = 8 * 1024 * 1024


def _for_later(content: str | None, embed: discord.Embed | None, not_here: list[str]) -> Owed:
    """The same message as plain data, for the copy that is made when Discord is back
    (bot/discord/late_copies.py). Its buttons are left out."""
    owed = owed_text(content, not_here)
    if embed is not None and owed.piece:
        shown = embed.to_dict()
        owed.piece["embed"] = {k: shown[k] for k in ("title", "description", "color", "fields", "footer") if k in shown}
    return owed


def _card_image(card: CardSpec) -> discord.File | None:
    """The card's picture, ready to attach. None when there is none to show."""
    if not card.image_path:
        return None
    try:
        path = Path(card.image_path)
        if path.is_file() and path.stat().st_size <= _CARD_IMAGE_MAX_BYTES:
            return discord.File(str(path), filename="recap" + path.suffix.lower())
        log.warning("End card picture is gone or too big: %s", path)
    except Exception:
        log.warning("End card picture unusable: %s", card.image_path, exc_info=True)
    return None


class DiscordMessenger:
    """Implements Messenger protocol for Discord."""

    def __init__(self, bot: discord.Client) -> None:
        self._bot = bot

    def _shown(
        self, channel_id: str | None, buttons: list[list[ButtonSpec]] | None,
    ) -> list[list[ButtonSpec]] | None:
        """The buttons to put on a message in *channel_id*: none where a guest has them off.

        The one place every card's buttons pass, so result, running, queued,
        stall and every other card follow the guest's switch alike. Fails open.
        """
        if not buttons:
            return buttons
        hidden = getattr(self._bot, "_buttons_hidden", None)
        try:
            if callable(hidden) and hidden(channel_id) is True:
                return None
        except Exception:
            log.debug("Button check failed for %s", channel_id, exc_info=True)
        return buttons

    def find_channel_for_session(self, session_id: str) -> str | None:
        """Find the Discord channel/thread ID for a session. Returns None if not found."""
        result = self._bot._session_to_thread(session_id)
        return result[0] if result else None

    @property
    def platform_name(self) -> str:
        return "discord"

    async def _resolve_channel(self, channel_id: str) -> discord.abc.Messageable | None:
        """Resolve channel/thread ID, fetching from API if not cached (archived threads)."""
        ch = self._bot.get_channel(int(channel_id))
        if ch is not None:
            return ch
        try:
            ch = await self._bot.fetch_channel(int(channel_id))
            return ch
        except discord.NotFound:
            log.warning("Channel %s not found", channel_id)
            return None
        except discord.Forbidden:
            log.warning("No access to channel %s", channel_id)
            return None

    async def _for_edit(self, channel_id: str) -> discord.abc.Messageable | None:
        """The same for what may be left out: an edit that can't be made is no fault."""
        try:
            return await self._resolve_channel(channel_id)
        except DiscordAway:
            return None

    async def _deliver(
        self, channel_id: str, *, upload: Callable[[], dict] | None = None,
        not_here: list[str] | None = None, **message,
    ) -> str:
        """Send one message and return its id: "" in a channel that is gone, and an
        ``Owed`` when Discord gets it later. ``upload`` reads what goes along, off the
        event loop: filtering a multi-megabyte log takes a while."""
        try:
            if await may_send(channel_id):
                channel = await self._resolve_channel(channel_id)
                if not channel:
                    return ""
                files = await asyncio.to_thread(upload) if upload else {}
                return str((await channel.send(**message, **files)).id)
        except DiscordAway:
            if not event_log.active():
                raise   # nobody would know that it still has to go out
        return _for_later(message.get("content"), message.get("embed"), not_here or [])

    async def send_thinking(
        self, channel_id: str, text: str,
        buttons: list[list[ButtonSpec]] | None = None,
    ) -> MessageHandle:
        """Send a thinking/progress message as a blue-sidebar embed.

        A fault of Discord or the network gives the same empty handle as a
        channel that is gone: the card is decoration and the run goes on without
        it. The event log sees the missing id and says it was not delivered.
        """
        nothing = MessageHandle(platform="discord", _data={})

        embed = discord.Embed(
            description=_safe(text),
            color=discord.Color.blurple(),
        )
        view = _buttons_to_view(self._shown(channel_id, buttons))
        try:
            channel = await self._resolve_channel(channel_id)
            if not channel:
                return nothing
            msg = await channel.send(embed=embed, view=view)
        except (discord.DiscordException, aiohttp.ClientError, OSError, asyncio.TimeoutError) as exc:
            log.warning("No progress card in %s: %s: %s", channel_id, type(exc).__name__, exc)
            return nothing
        return MessageHandle(
            platform="discord",
            _data={"channel_id": channel_id, "message_id": str(msg.id)},
        )

    async def edit_thinking(
        self, handle: MessageHandle, text: str,
        buttons: list[list[ButtonSpec]] | None = None,
        *, footer: str | None = None, severity: str | None = None,
    ) -> bool:
        """Edit a thinking/progress embed.

        *severity* controls color: None=blurple, "warn"=gold, "crit"=red.
        *footer* is rendered in the embed footer slot when provided.
        """
        channel_id = handle.get("channel_id")
        message_id = handle.get("message_id")
        if not channel_id or not message_id:
            return False

        channel = await self._for_edit(channel_id)
        if not channel:
            return False

        if severity == "crit":
            color = discord.Color.red()
        elif severity == "warn":
            color = discord.Color.gold()
        else:
            color = discord.Color.blurple()

        try:
            msg = await channel.fetch_message(int(message_id))
            embed = discord.Embed(
                description=_safe(text),
                color=color,
            )
            if footer:
                embed.set_footer(text=_redacted(footer)[:2048])
            view = _buttons_to_view(self._shown(channel_id, buttons))
            await msg.edit(embed=embed, view=view)
            return True
        except Exception:
            log.debug("Failed to edit thinking message %s", message_id, exc_info=True)
            return False

    async def send_text(
        self, channel_id: str, text: str,
        buttons: list[list[ButtonSpec]] | None = None,
        silent: bool = False,
    ) -> str:
        """Send a text message."""
        return await self._deliver(
            channel_id, content=_safe(text, limit=2000),
            view=_buttons_to_view(self._shown(channel_id, buttons)), silent=silent,
        )

    async def send_result(
        self, channel_id: str, text: str,
        metadata: dict | None = None,
        buttons: list[list[ButtonSpec]] | None = None,
        silent: bool = False,
        mention_user_id: str | None = None,
    ) -> str:
        """Send a result as a structured embed with inline fields."""
        # Determine embed color from status + mode
        color = discord.Color.green()
        if metadata:
            status = metadata.get("_status")
            mode = metadata.get("_mode")
            if status == "failed":
                color = discord.Color.red()
            elif status == "killed":
                color = discord.Color.orange()
            elif mode == "plan":
                color = discord.Color.blurple()
            elif mode == "build":
                color = discord.Color.green()
            else:
                color = discord.Color.blue()  # explore

        # Deferred revisions embed (from autopilot plan review loop)
        is_deferred = metadata.get("_deferred") if metadata else False
        if is_deferred:
            color = discord.Color.light_grey()

        # Check for structured finalize info (commit/done/release)
        finalize = metadata.get("_finalize") if metadata else None
        if finalize:
            embed = self._build_finalize_embed(finalize, color, metadata)
        else:
            embed = discord.Embed(
                description=_safe(text),
                color=color,
            )
            # Add metadata as inline fields (Duration, Cost, Repo, Branch)
            if metadata:
                for k, v in metadata.items():
                    if not k.startswith("_") and v:
                        embed.add_field(name=k, value=_redacted(str(v))[:1024], inline=True)

        if metadata:
            session_loc = metadata.get("_session_loc")
            if session_loc:
                embed.set_footer(text=_redacted(str(session_loc))[:2048])

        view = _buttons_to_view(self._shown(channel_id, buttons))
        # Include @mention as content alongside the embed to ping the user.
        # Force non-silent when mentioning so the notification actually fires.
        mention_content = self.format_mention(mention_user_id) if mention_user_id else None
        effective_silent = False if mention_content else silent
        return await self._deliver(
            channel_id, content=mention_content, embed=embed, view=view,
            silent=effective_silent,
        )

    async def send_card(
        self, channel_id: str, card: CardSpec,
        buttons: list[list[ButtonSpec]] | None = None,
        silent: bool = False,
        mention_user_id: str | None = None,
    ) -> str:
        """Send the end card as one embed, its picture attached inside it.

        A picture that is gone, too big or refused by Discord is left out, and
        the field about it too: no picture never means no card.
        """
        file = _card_image(card)
        if file is None:
            card = card.without_image()
        color = _CARD_COLORS.get(card.color, discord.Color.green)()
        embed = discord.Embed(
            title=_redacted(card.title or "")[:256] or None,
            description=_safe(card.description) if card.description else None,
            color=color,
        )
        for name, value in card.fields[:25]:
            if value:
                embed.add_field(
                    name=_redacted(name)[:256], value=_redacted(value)[:1024], inline=False,
                )
        if card.footer:
            embed.set_footer(text=_redacted(card.footer)[:2048])
        view = _buttons_to_view(self._shown(channel_id, buttons))
        mention_content = self.format_mention(mention_user_id) if mention_user_id else None
        kwargs = {
            "content": mention_content, "embed": embed, "view": view,
            "silent": False if mention_content else silent,
        }
        if file is not None:
            embed.set_image(url=f"attachment://{file.filename}")
            kwargs |= {"file": file, "not_here": [file.filename]}
        try:
            return await self._deliver(channel_id, **kwargs)
        except discord.HTTPException as exc:
            # Only when Discord refused it. After a fault of its own it may be there.
            if file is None or exc.status >= 500:
                raise
            log.warning("End card picture refused, sending the card without it",
                        exc_info=True)
            return await self.send_card(
                channel_id, card.without_image(), buttons=buttons, silent=silent,
                mention_user_id=mention_user_id)

    @staticmethod
    def _build_finalize_embed(
        finalize: FinalizeInfo,
        color: discord.Color,
        metadata: dict | None,
    ) -> discord.Embed:
        """Build a rich embed for commit/done/release results."""
        info = finalize

        # Title: version release or commit — clean, no emojis
        if info.version:
            title = f"Released {info.version}"
            color = discord.Color.gold()
        else:
            title = "Changes Committed"

        embed = discord.Embed(title=title, color=color)

        # Commit field (Discord field limit: 1024 chars)
        if info.commit_hash:
            commit_val = f"`{info.commit_hash}`"
            if info.commit_message:
                commit_val += f" {redact_secrets(info.commit_message)}"
            if len(commit_val) > 1024:
                commit_val = commit_val[:1021] + "..."
            embed.add_field(
                name="Commit",
                value=commit_val,
                inline=False,
            )

        # Changelog field
        if info.changelog_entries:
            entries = redact_secrets("\n".join(f"\u2022 {e}" for e in info.changelog_entries))
            if len(entries) > 1000:
                entries = entries[:997] + "..."
            embed.add_field(
                name="Changelog",
                value=entries,
                inline=False,
            )

        # Stats bar — compact single-line summary of session metrics
        if metadata:
            stats_parts = []
            for key in ("Duration", "Turns", "Tokens", "Cost"):
                val = metadata.get(key)
                if val:
                    stats_parts.append(f"**{key}** {val}")
            if stats_parts:
                embed.add_field(
                    name="Stats",
                    value=" \u2502 ".join(stats_parts),  # │ separator
                    inline=False,
                )
            # Deferred revisions from autopilot plan review
            deferred = metadata.get("_deferred_revisions")
            if deferred:
                items = redact_secrets("\n".join(f"\u2022 {d}" for d in deferred[:10]))
                if len(items) > 1000:
                    items = items[:997] + "..."
                embed.add_field(
                    name="Deferred Revisions",
                    value=items,
                    inline=False,
                )
            # Remaining metadata (Branch, Mode, etc.) as inline fields
            skip = {"Duration", "Turns", "Tokens", "Cost"}
            for k, v in metadata.items():
                if not k.startswith("_") and k not in skip and v:
                    embed.add_field(name=k, value=_redacted(str(v))[:1024], inline=True)

        return embed

    async def edit_text(
        self, channel_id: str, msg_id: str | None, text: str | None,
        buttons: list[list[ButtonSpec]] | None = None,
    ) -> bool:
        """Edit a message."""
        if not msg_id:
            return False
        channel = await self._for_edit(channel_id)
        if not channel:
            return False

        try:
            msg = await channel.fetch_message(int(msg_id))
            view = _buttons_to_view(self._shown(channel_id, buttons))
            if text is None:
                await msg.edit(view=view)
            elif msg.embeds:
                # Original was an embed — update embed description (4096 limit)
                embed = msg.embeds[0].copy()
                embed.description = _safe(text)
                await msg.edit(embed=embed, view=view)
            else:
                await msg.edit(
                    content=_safe(text, limit=2000), view=view,
                )
            return True
        except Exception:
            log.debug("Failed to edit message %s", msg_id, exc_info=True)
            return False

    def shows_buttons(self, channel_id: str) -> bool:
        """False only where ``_shown`` would drop a card's buttons. Fails open."""
        probe = [[ButtonSpec("x", "x")]]
        return self._shown(channel_id, probe) is not None

    async def strip_button_rows(
        self, channel_id: str, msg_id: str, prefix: str,
    ) -> bool:
        """Take away the rows holding a ``prefix`` button; every other row stays.

        Rebuilt from the message itself, never from specs, so a workflow row a
        later step already removed does not come back.
        """
        channel = await self._for_edit(channel_id)
        if not channel:
            return False
        try:
            msg = await channel.fetch_message(int(msg_id))
            view = view_without_rows(msg, prefix)
            if view is _UNCHANGED:
                return True
            await msg.edit(view=view)
            return True
        except Exception:
            log.debug("Failed to strip %s rows from %s", prefix, msg_id, exc_info=True)
            return False

    async def delete_message(self, channel_id: str, msg_id: str) -> bool:
        channel = await self._for_edit(channel_id)
        if not channel:
            return False
        try:
            msg = await channel.fetch_message(int(msg_id))
            await msg.delete()
            return True
        except discord.NotFound:
            return True  # already gone, which is what was asked for
        except Exception:
            log.debug("Failed to delete message %s", msg_id, exc_info=True)
            return False

    async def send_file(
        self, channel_id: str, file_path: str, filename: str,
        caption: str | None = None,
    ) -> str:
        return await self._deliver(
            channel_id, content=_redacted(caption),
            upload=lambda: {"file": _upload(file_path, filename)}, not_here=[filename],
        )

    async def send_files(
        self, channel_id: str, file_paths: list[str],
        caption: str | None = None,
    ) -> list[str]:
        """Batch upload — Discord takes up to 10 attachments per message."""
        if not (paths := file_paths[:10]):
            return []
        names = [Path(p).name for p in paths]
        sent = await self._deliver(
            channel_id, content=_redacted(caption),
            upload=lambda: {"files": [_upload(p, name) for p, name in zip(paths, names, strict=True)]},
            not_here=names,
        )
        return [sent] if sent or isinstance(sent, Owed) else []

    async def send_page(self, channel_id: str, page: PageSpec) -> str:
        """One line, and the picture. Discord never gets the page itself: it would
        open outside the app, with nothing around it that holds it."""
        title = discord_fmt.escape_discord(page.title)
        said = {"content": f"**{title}**: a page, opens in the app",
                "allowed_mentions": discord.AllowedMentions.none(), "suppress_embeds": True}
        if page.picture_path:
            path = page.picture_path
            name = Path(path).name
            try:
                return await self._deliver(
                    channel_id, **said, upload=lambda: {"file": _upload(path, name)}, not_here=[name])
            except (OSError, discord.HTTPException) as exc:
                if isinstance(exc, discord.HTTPException) and exc.status >= 500:
                    raise   # it may be there
                log.warning("A page goes out without its picture", exc_info=True)
        return await self._deliver(channel_id, **said)

    def markdown_to_markup(self, md: str) -> str:
        """Discord uses markdown natively — pass through."""
        return md

    def escape(self, text: str) -> str:
        return discord_fmt.escape_discord(text)

    def format_mention(self, user_id: str) -> str | None:
        return f"<@{user_id}>"

    def chunk_message(self, text: str) -> list[str]:
        """Split into Discord-safe chunks, measured AFTER the conversions.

        apply_discord_safety() rewrites tables and marked blocks at send time,
        which grows the text. Measuring before that meant a chunk could pass
        the 2000 check here and get cut on the way out.
        """
        return discord_fmt.chunk_message(discord_fmt.to_discord(text), limit=2000)

    async def on_repo_added(self, repo_name: str) -> None:
        """Create forum channel + control post for newly added repo."""
        forums = getattr(self._bot, "_forums", None)
        if forums:
            try:
                await forums.get_or_create_forum(repo_name)
                asyncio.create_task(forums.ensure_control_post(repo_name))
                asyncio.create_task(forums.ensure_archive_thread(repo_name))
            except Exception:
                log.warning("Failed to auto-create forum for %s", repo_name)
            refresh = getattr(self._bot, "_refresh_dashboard", None)
            if refresh:
                asyncio.create_task(refresh())

    async def on_repo_visibility_changed(self, repo_name: str, hidden: bool) -> None:
        """Park a hidden repo's forum in the archive category, or bring it back."""
        forums = getattr(self._bot, "_forums", None)
        if not forums:
            return
        try:
            if hidden:
                await forums.hide_repo_forum(repo_name)
            else:
                await forums.unhide_repo_forum(repo_name)
        except Exception:
            log.warning("Failed to move forum for %s (hidden=%s)",
                        repo_name, hidden, exc_info=True)
        refresh = getattr(self._bot, "_refresh_dashboard", None)
        if refresh:
            asyncio.create_task(refresh())

    async def on_deploy_state_changed(self, repo_name: str) -> None:
        """Refresh the control room embed for this repo."""
        forums = getattr(self._bot, "_forums", None)
        if forums:
            await forums.refresh_control_room(repo_name)

    async def set_near_limit(self, channel_id: str, apply: bool) -> None:
        """Apply or clear the thread's `near-limit` forum tag."""
        from bot.discord.tags import set_thread_near_limit_tag
        await set_thread_near_limit_tag(self._bot, channel_id, apply)

    async def on_repo_meta_changed(self, repo_name: str) -> None:
        """Redraw the control room after a repo's blurb changed."""
        forums = getattr(self._bot, "_forums", None)
        if forums:
            await forums.refresh_control_room(repo_name)

    async def owner_messages(self, channel_id: str) -> list[str] | None:
        """The owner's own messages in a thread, oldest first. None if unreadable.

        Read from the thread and not from the session, because a session's user
        turns also hold what the bot injected, including plans its author wrote.
        What the owner sent from the own app is posted by the bot, and counts as
        theirs by its stored id (bot/discord/mirror.py).
        """
        try:
            ch = await self._resolve_channel(channel_id)
            if ch is None:
                return None
            from_app = mirror.sent_from_app(getattr(self._bot, "_store", None), channel_id)
            out: list[str] = []
            at: dict[str, int] = {}  # where each app message started in ``out``
            async for m in ch.history(limit=None, oldest_first=True):
                if sent := from_app.get(str(m.id)):
                    text = redact_secrets(_with_names(mirror.words(m.content or ""), m))
                    if sent in at:
                        out[at[sent]] += f"\n{text}"
                    elif text:
                        at[sent] = len(out)
                        out.append(text)
                    continue
                if m.author.bot or not self._bot._is_owner(m.author.id):
                    continue
                if text := _with_names((m.content or "").strip(), m):
                    out.append(redact_secrets(text))
            return out
        except discord.HTTPException:
            log.warning("Could not read the owner's messages in %s", channel_id, exc_info=True)
            return None

    async def is_conversation_closed(self, channel_id: str) -> bool:
        """Return True if the Discord thread is archived (or no longer reachable)."""
        try:
            ch = await self._resolve_channel(channel_id)
        except Exception:
            return False
        if not ch:
            # Channel can't be resolved — treat as effectively closed so we
            # don't ping into the void.
            return True
        if isinstance(ch, discord.Thread):
            return bool(getattr(ch, "archived", False))
        return False

    async def close_conversation(self, channel_id: str, *, skip_mention: bool = False,
                                 again: bool = False) -> bool:
        """Archive a Discord forum thread, optionally mentioning participants.

        If *skip_mention* is True, the result embed already pinged the user
        so we skip the redundant mention (avoids double-ping).
        *again* is for a thread that was closed before and has its line in the
        archive already.
        Does not lock — users can reopen by posting (Discord auto-unarchives).
        """
        ch = await self._for_edit(channel_id)
        if not ch or not isinstance(ch, discord.Thread):
            return False
        if ch.archived:
            return True
        try:
            # Mention users who interacted with this thread (unless already pinged)
            if not skip_mention:
                thread_info = self._bot._forums.thread_to_project(channel_id)
                if thread_info:
                    _, info = thread_info
                    # Filter out the bot's own ID
                    bot_id = str(self._bot.user.id) if self._bot.user else None
                    user_ids = {uid for uid in info.user_ids if uid != bot_id}
                    if user_ids:
                        mentions = " ".join(f"<@{uid}>" for uid in user_ids)
                        await send_line(ch, f"Thread archived. {mentions}")
                        # Wait for Discord to fanout the notification before archiving
                        await asyncio.sleep(1.5)

            # Post to archive channel (isolated — never blocks archiving)
            if not again:
                try:
                    await self._bot._forums.post_archive_entry(channel_id)
                except Exception:
                    log.debug("Archive post failed for %s", channel_id, exc_info=True)

            await ch.edit(archived=True)
            log.info("Closed (archived) thread %s", channel_id)
            return True
        except Exception:
            log.debug("Failed to close thread %s", channel_id, exc_info=True)
            return False
