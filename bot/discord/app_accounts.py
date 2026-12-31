"""The Claude accounts in the own app: how they are, and signing in again.

What a tap does is in ``taps.py``, where the Auth panel in Discord gets it too, and
the signing in itself is in ``bot/services/account_login.py``. Here is only what an
account can do now, worked out again at the tap: anything else is ``stale``.

Nothing here hands a run to another account. A login that works takes the account
back the way a login at the PC does, and waiting work goes on as it would then.

Docs: docs/design/multi-account.md.
"""

from __future__ import annotations

import logging
import time
from datetime import datetime
from typing import TYPE_CHECKING

from bot.app_server.inbox import AccountAction, Accounts, ClaudeAccount, NotSent, SignIn
from bot.claude import auth_health
from bot.discord import account_alerts, taps
from bot.discord.app_closing import AppClosing
from bot.engine import notices, quiet, waiting
from bot.services import account_login
from bot.textutil import parse_iso_utc

if TYPE_CHECKING:
    from bot.discord.bot import ClaudeBot
    from bot.services.auth_sync import AccountStatus

log = logging.getLogger(__name__)

NOT_HERE = "Signing in from the app only works while the bot runs on Linux. Do it at the PC."
_ANOTHER = "Another sign-in is going on. Finish or stop that one first."
_CHANGED = "That can't be done about this account any more."
_NO_CODE_NOW = "This sign-in does not wait for a code any more."


def _epoch(value: datetime | str | None) -> float | None:
    when = parse_iso_utc(value) if isinstance(value, str) else value
    return when.timestamp() if when is not None else None


class AppAccounts(AppClosing):
    """The accounts, on top of the other taps."""

    def __init__(self, bot: ClaudeBot) -> None:
        super().__init__(bot)
        self._logins = account_login.AccountLogins(self._signed_in, self._not_held)

    async def accounts(self) -> Accounts:
        self._check_ready()
        found = await taps.account_statuses(self._bot)
        # Nothing is awaited from here, so all of it is of one moment.
        now, alerts, login = time.time(), self._bot._store.get_account_alerts(), self._logins.current
        going, can_sign_in = login is not None and login.going, account_login.can_sign_in()
        return Accounts(
            tuple(_account(folder, status, alerts.get(folder) or {}, now, can_sign_in and not going)
                  for folder, status in zip(auth_health.account_dirs(), found)),
            login and SignIn(login.id, auth_health.account_id(login.account), login.step, login.link,
                             login.text, login.until),
            None if can_sign_in else NOT_HERE)

    async def on_account(self, account: str, action: AccountAction) -> None:
        folder = next((f for f in auth_health.account_dirs() if auth_health.account_id(f) == account), None)
        now = await self.accounts()
        if folder is None:
            raise NotSent("not_found", "The bot does not have that account any more.")
        login = self._logins.current
        if action == "sign_in" and login is not None and login.going:
            if login.account == folder:
                return      # the answer to the first tap got lost
            raise NotSent("stale", _ANOTHER)
        if not any(action in one.can for one in now.accounts if one.id == account):
            raise NotSent("stale", _CHANGED)
        quiet.note_owner_seen(self._bot._store)
        log.info("App: %s for the account %s", action, auth_health.account_label(folder))
        if action == "sign_in":
            # Nothing was awaited since the look above.
            self._logins.start(folder)
            return
        if action == "check":
            taps.check_accounts(self._bot)
        else:
            tap = (taps.retry_account if action == "retry" else taps.snooze_account)(self._bot, folder)
            if not tap.done:
                raise NotSent("stale", tap.text.replace("`", ""))
        self._start_turn(account_alerts.look(self._bot))
        waiting.notify_changed()

    async def sign_in_code(self, sign_in: str, code: str) -> None:
        self._check_ready()
        if not self._logins.give_code(sign_in, code):
            raise NotSent("stale", _NO_CODE_NOW)
        quiet.note_owner_seen(self._bot._store)

    async def stop_sign_in(self, sign_in: str) -> None:
        self._logins.stop(sign_in)

    async def stop(self) -> None:
        self._stopping = True
        await self._logins.close()

    def _signed_in(self, folder: str) -> None:
        """What a login at the PC sets off within a minute, now."""
        taps.check_accounts(self._bot)
        taps.retry_account(self._bot, folder)
        notices.clear(self._bot._store, "login_not_held", auth_health.account_id(folder))
        self._start_turn(account_alerts.look(self._bot))
        waiting.notify_changed()

    def _not_held(self, folder: str) -> None:
        taps.check_accounts(self._bot)
        notices.keep(self._bot._store, "login_not_held", auth_health.account_id(folder),
                     f"{auth_health.account_label(folder)}: something that was still running on it wrote its old "
                     f"login back. Sign in again when nothing runs on it.")


def _account(folder: str, status: AccountStatus, alert: dict, now: float, sign_in: bool) -> ClaudeAccount:
    alert = {} if alert.get("resolved") else alert
    reason = status.sideline_reason or alert.get("reason") or (
        "" if status.logged_in else auth_health.unusable_reason(folder) or auth_health.REASON_UNREADABLE)
    limit = _epoch(status.cooldown_until)
    put_off = _epoch(alert.get("snooze_until"))
    put_off = put_off if put_off is not None and put_off > now else None
    can: list[AccountAction] = []
    if sign_in and reason not in auth_health.NO_LOGIN_REASONS:
        can.append("sign_in")
    if reason:
        can.append("check")
        if reason in auth_health.RUNTIME_REJECTION_REASONS:
            can.append("retry")
        if alert and put_off is None:
            can.append("wait")
    limited = not reason and limit is not None and limit > now
    return ClaudeAccount(
        id=auth_health.account_id(folder), label=status.label,
        state="out" if reason else "limit" if limited else "works",
        text=auth_health.describe_reason(reason) if reason else None,
        since=_epoch(alert.get("since")) if reason else None,
        until=limit if limited else None,
        ends=_epoch(status.login_expires), waits_until=put_off, can=tuple(can))
