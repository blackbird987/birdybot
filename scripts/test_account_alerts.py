"""Tests for the signed-out-account notice in The Ark (t-6614).

The runner records "this account can't authenticate" as state; this module's
job is to make sure that state turns into exactly ONE Discord notice per
outage, with a usable fix, and exactly one all-clear when it recovers.

Covers:
  - the persisted alert state machine in StateStore (open / notify / snooze /
    resolve / drop), including the "never announced -> nothing to un-say" case
  - the notifier drain: one embed per outage, never a second one, all-clear
    posted then dropped, snoozed alerts stay quiet
  - the embed/view actually built: plain-language body, copy-pasteable
    re-auth command, and buttons that fit Discord's row limit
  - the notice copy staying honest: no raw reason strings or HTTP statuses in
    the prose, and no promising that work continues on an account that is
    itself signed out
  - an alert for an account removed from CLAUDE_ACCOUNTS being dropped rather
    than nagging forever about something the user deleted on purpose
  - the /auth panel the notice links to reporting the same account as signed
    out, even though its credentials file still reads as valid
  - the login end date: read from the file the CLI wrote, an expired one
    sidelining the account, exactly one heads-up a few days ahead, and one
    confirmation when a fresh login moves the date

No Discord connection — the channel is a stub that records what was sent.

Run: ``python scripts/test_account_alerts.py``  (exit 0 on pass).
"""

from __future__ import annotations

import _bootstrap  # noqa: F401  -- relaunches under .venv if deps are missing

import asyncio
import json
import shutil
import sys
import tempfile
from datetime import datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from bot import config
from bot.claude.auth_health import (
    REASON_BILLING_REFUSED,
    REASON_LOGIN_EXPIRED,
    REASON_NO_TOKEN,
    REASON_ORG_DISABLED,
    REASON_RUNTIME_401,
    account_label,
    login_expiry,
    unusable_reason,
)
from bot.claude.auth_health import clear_cache as auth_clear_cache
from bot.discord import account_alerts as alerts_mod
from bot.services.auth_sync import collect_account_statuses
from bot.store.state import StateStore

# portability: ok - synthetic identifiers, never resolved against disk
ACCT = "/home/q/.claude-klerk"
# portability: ok - synthetic identifiers, never resolved against disk
OTHER = "/home/q/.claude"


class _StubChannel:
    """Stands in for The Ark — records every send instead of hitting Discord."""

    def __init__(self):
        self.sent: list[tuple[str | None, object, object]] = []

    async def send(self, content=None, *, embed=None, view=None):
        self.sent.append((content, embed, view))


class _StubBot:
    def __init__(self, store, channel):
        self._store = store
        self._lobby_channel_id = "1234"
        self._channel = channel

    def get_channel(self, _id):
        return self._channel


def _fresh_store(tmp: str) -> StateStore:
    return StateStore(
        state_file=Path(tmp) / "state.json",
        results_dir=Path(tmp) / "results",
    )


def _test_state_machine(store: StateStore) -> list[str]:
    failures: list[str] = []

    if not store.set_account_alert(ACCT, REASON_NO_TOKEN, "2026-07-27T10:00:00+00:00"):
        failures.append("state: first set_account_alert should report 'new'")
    if store.set_account_alert(ACCT, REASON_NO_TOKEN, "2026-07-27T11:00:00+00:00"):
        failures.append(
            "state: re-marking an open alert reported 'new' — a burst of "
            "failed tasks would re-notify"
        )
    if store.get_account_alerts()[ACCT]["since"] != "2026-07-27T10:00:00+00:00":
        failures.append("state: re-marking overwrote the original 'since'")

    # Never announced -> resolving drops it outright (nothing to un-say).
    store.resolve_account_alert(ACCT)
    if ACCT in store.get_account_alerts():
        failures.append(
            "state: an unannounced alert should vanish on resolve, not linger "
            "as a pending all-clear for an outage nobody saw"
        )

    # Announced -> resolving leaves the all-clear pending.
    store.set_account_alert(ACCT, REASON_NO_TOKEN, "2026-07-27T12:00:00+00:00")
    store.mark_account_alert_notified(ACCT)
    store.resolve_account_alert(ACCT)
    rec = store.get_account_alerts().get(ACCT)
    if not rec or not rec.get("resolved"):
        failures.append("state: announced alert should be marked resolved")

    # Re-breaking before the all-clear went out re-opens the same record.
    store.set_account_alert(ACCT, REASON_NO_TOKEN, "2026-07-27T13:00:00+00:00")
    rec = store.get_account_alerts()[ACCT]
    if rec.get("resolved"):
        failures.append("state: re-breaking should clear the resolved flag")
    if not rec.get("notified"):
        failures.append(
            "state: re-opening lost the notified flag — the user would be "
            "told twice about one outage"
        )

    store.drop_account_alert(ACCT)
    if store.get_account_alerts():
        failures.append("state: drop_account_alert left a record behind")

    # The credentials fingerprint belongs to the verdict, not the reason.
    # If a re-open with the same reason kept the OLD fingerprint, the runner
    # would compare it against the current file, see a mismatch, read that as
    # "someone logged in", un-sideline the account, watch it fail again, and
    # repeat forever — one wasted spawn and an Ark notice per cycle.
    store.set_account_alert(ACCT, REASON_NO_TOKEN, "2026-07-27T15:00:00+00:00",
                            cred_fp="111:20")
    store.mark_account_alert_notified(ACCT)
    store.resolve_account_alert(ACCT)
    store.set_account_alert(ACCT, REASON_NO_TOKEN, "2026-07-27T16:00:00+00:00",
                            cred_fp="222:30")
    if store.get_account_alerts()[ACCT].get("cred_fp") != "222:30":
        failures.append(
            "state: re-opening an alert kept the stale credentials "
            "fingerprint — the account would flap in and out of the sideline"
        )
    # ...but a caller with no opinion must not blank it.
    store.set_account_alert(ACCT, REASON_NO_TOKEN, "2026-07-27T17:00:00+00:00")
    if store.get_account_alerts()[ACCT].get("cred_fp") != "222:30":
        failures.append(
            "state: a set_account_alert call without a fingerprint erased the "
            "recorded one — the sideline could never be retired by a /login"
        )

    store.drop_account_alert(ACCT)
    return failures


async def _test_drain(store: StateStore) -> list[str]:
    failures: list[str] = []
    channel = _StubChannel()
    bot = _StubBot(store, channel)

    saved = list(config.CLAUDE_ACCOUNTS)
    config.CLAUDE_ACCOUNTS[:] = [OTHER, ACCT]
    try:
        store.set_account_alert(ACCT, REASON_NO_TOKEN, "2026-07-27T10:00:00+00:00")
        await alerts_mod._drain_once(bot)
        if len(channel.sent) != 1:
            failures.append(
                f"drain: expected exactly 1 notice, got {len(channel.sent)}"
            )
        elif channel.sent[0][1] is None:
            failures.append("drain: notice was posted without an embed")

        # Second tick must stay silent.
        await alerts_mod._drain_once(bot)
        if len(channel.sent) != 1:
            failures.append(
                "drain: a second tick re-posted the notice — this would spam "
                "The Ark once a minute"
            )

        # Recovery -> one all-clear, then the record is gone.
        store.resolve_account_alert(ACCT)
        await alerts_mod._drain_once(bot)
        if len(channel.sent) != 2:
            failures.append("drain: no all-clear posted after recovery")
        elif not (channel.sent[1][0] or "").startswith("✅"):
            failures.append(
                f"drain: all-clear text looked wrong: {channel.sent[1][0]!r}"
            )
        if store.get_account_alerts():
            failures.append("drain: alert record survived its all-clear")

        await alerts_mod._drain_once(bot)
        if len(channel.sent) != 2:
            failures.append("drain: posted something after the record was dropped")

        # "Ignore for now" means later, not never: quiet while the snooze
        # runs, one reminder once it lapses, and snoozable again after that.
        store.set_account_alert(ACCT, REASON_NO_TOKEN, "2026-07-27T14:00:00+00:00")
        if not store.snooze_account_alert(ACCT, alerts_mod.snooze_deadline()):
            failures.append("snooze: refused to mute an open alert")
        await alerts_mod._drain_once(bot)
        if len(channel.sent) != 2:
            failures.append("drain: a snoozed alert still nagged")

        store.snooze_account_alert(ACCT, "2020-01-01T00:00:00+00:00")  # lapsed
        await alerts_mod._drain_once(bot)
        if len(channel.sent) != 3:
            failures.append(
                "drain: the snooze never lapsed — 'Ignore for now' silently "
                "became 'ignore forever'"
            )
        await alerts_mod._drain_once(bot)
        if len(channel.sent) != 3:
            failures.append(
                "drain: kept nagging after the post-snooze reminder — the "
                "lapsed snooze wasn't cleared when the notice went out"
            )
        if not store.snooze_account_alert(ACCT, alerts_mod.snooze_deadline()):
            failures.append("snooze: couldn't be re-armed after the reminder")

        # Nothing to mute once the account is healthy again.
        store.resolve_account_alert(ACCT)
        if store.snooze_account_alert(ACCT, alerts_mod.snooze_deadline()):
            failures.append(
                "snooze: claimed to mute an alert that was already resolved"
            )
    finally:
        config.CLAUDE_ACCOUNTS[:] = saved
    return failures


def _test_rendering() -> list[str]:
    failures: list[str] = []
    saved = list(config.CLAUDE_ACCOUNTS)
    config.CLAUDE_ACCOUNTS[:] = [OTHER, ACCT]
    try:
        embed = alerts_mod.build_alert_embed(ACCT, REASON_NO_TOKEN)
        body = (embed.description or "") + "".join(
            f.value or "" for f in embed.fields
        )
        if "klerk" not in body:
            failures.append("render: the notice never names the account")
        if "CLAUDE_CONFIG_DIR" not in body:
            failures.append("render: no copy-pasteable re-auth command")
        if "401" in body:
            failures.append("render: leaked the raw CLI error into the notice")
        if "```" not in body:
            failures.append("render: the command isn't in a code block to copy")

        view = alerts_mod.build_alert_view(ACCT, can_console=True)
        ids = [getattr(i, "custom_id", None) for i in view.children]
        if "ark:claude_login" not in ids:
            failures.append("render: no way to open the auth panel")
        if not any((i or "").startswith("auth:login:") for i in ids):
            failures.append("render: no 'log in on this PC' button")
        if not any((i or "").startswith("auth:snooze:") for i in ids):
            failures.append("render: no way to dismiss the notice")
        rows: dict[int, int] = {}
        for item in view.children:
            rows[getattr(item, "row", 0)] = rows.get(getattr(item, "row", 0), 0) + 1
        if len(rows) > 5 or any(n > 5 for n in rows.values()):
            failures.append(
                f"render: breaks Discord's 5-rows-of-5 button limit: {rows}"
            )
        # The notice never expires, so its buttons can outlive an .env edit.
        # The label rides along so the handler can refuse a stale index rather
        # than logging into whichever account now sits at that position.
        if not all(
            (i or "").endswith(":klerk")
            for i in ids
            if (i or "").startswith(("auth:login:", "auth:snooze:"))
        ):
            failures.append(
                "render: account buttons don't carry the account label, so a "
                "reordered CLAUDE_ACCOUNTS would silently retarget them"
            )
        if any(len(i or "") > 100 for i in ids):
            failures.append("render: custom_id exceeds Discord's 100-char cap")

        # Console-less host: the terminal button must disappear, not sit dead.
        view2 = alerts_mod.build_alert_view(ACCT, can_console=False)
        ids2 = [getattr(i, "custom_id", None) for i in view2.children]
        if any((i or "").startswith("auth:login:") for i in ids2):
            failures.append(
                "render: offered 'log in on this PC' on a host that can't "
                "open a terminal"
            )

        # An account no longer in CLAUDE_ACCOUNTS has no valid index to act on.
        config.CLAUDE_ACCOUNTS[:] = [OTHER]
        ids3 = [
            getattr(i, "custom_id", None)
            for i in alerts_mod.build_alert_view(ACCT, can_console=True).children
        ]
        if any((i or "").startswith(("auth:login:", "auth:snooze:")) for i in ids3):
            failures.append(
                "render: built index-based buttons for an account that is no "
                "longer configured — they would act on the wrong account"
            )
    finally:
        config.CLAUDE_ACCOUNTS[:] = saved
    return failures


def _test_notice_copy_is_honest() -> list[str]:
    """The notice must not read like a log line, or promise a survivor that isn't.

    Two separate ways this copy went wrong. The reason strings are written for
    the log, so dropping one straight into a sentence produced "is signed out —
    logged out — the CLI rejected its OAuth token (401)": a stutter, and an
    HTTP status aimed at a user on their phone. And the "work keeps running on
    <other>" line listed every *other* configured account without checking
    whether those were signed out too — so in a both-accounts outage each of
    the two notices calmly pointed at the other one as the survivor, while
    nothing could run at all.
    """
    failures: list[str] = []
    saved = list(config.CLAUDE_ACCOUNTS)
    config.CLAUDE_ACCOUNTS[:] = [OTHER, ACCT]
    try:
        body = alerts_mod.build_alert_embed(ACCT, REASON_RUNTIME_401).description or ""
        if "401" in body or "OAuth" in body:
            failures.append(
                f"copy: leaked the raw reason string at the user: {body!r}"
            )
        if "signed out — logged out" in body:
            failures.append("copy: 'is signed out — logged out — ...' stutter")
        if alerts_mod.account_label(OTHER) not in body:
            failures.append(
                "copy: didn't name the account still carrying the work"
            )
        if "Nothing has failed" not in body:
            failures.append(
                "copy: dropped the reassurance while a healthy account remains"
            )

        # Both down: no survivor to point at, and the "nothing needs your
        # attention" line would be flatly untrue.
        both = alerts_mod.build_alert_embed(
            ACCT, REASON_RUNTIME_401, {ACCT, OTHER},
        ).description or ""
        if "Work keeps running" in both:
            failures.append(
                "copy: promised work continues on an account that is itself "
                "signed out"
            )
        if "Nothing has failed" in both:
            failures.append(
                "copy: told the user nothing needs attention while no account "
                "could take a task"
            )
        if "Every configured account is sidelined" not in both:
            failures.append("copy: never says that everything is down")

        # A sidelined account that isn't ours doesn't change our story...
        one = alerts_mod.build_alert_embed(ACCT, REASON_RUNTIME_401, {ACCT}).description or ""
        if "Work keeps running" not in one:
            failures.append(
                "copy: treated the reporting account's own sideline as a "
                "second outage, hiding the healthy account"
            )

        # ...and a single-account setup has no survivor by definition.
        config.CLAUDE_ACCOUNTS[:] = [ACCT]
        solo = alerts_mod.build_alert_embed(ACCT, REASON_NO_TOKEN).description or ""
        if "only account configured" not in solo:
            failures.append("copy: single-account outage lost its wording")
    finally:
        config.CLAUDE_ACCOUNTS[:] = saved
    return failures


def _test_org_disabled_notice_gives_the_right_advice() -> list[str]:
    """An org-disabled account is signed in fine, so "sign in again" is wrong.

    Every other sideline is answered by a login, and this notice was hardwired
    for that: it opened "is signed out", handed over a CLAUDE_CONFIG_DIR
    command, and promised the account would rejoin "the moment it's signed in"
    for an account that never stopped being signed in.  Only an
    organization admin can undo this one, so the copy has to say so and the
    button has to offer the one thing the user can actually do from here.
    """
    failures: list[str] = []
    saved = list(config.CLAUDE_ACCOUNTS)
    config.CLAUDE_ACCOUNTS[:] = [OTHER, ACCT]
    try:
        embed = alerts_mod.build_alert_embed(ACCT, REASON_ORG_DISABLED)
        body = (embed.description or "") + "".join(
            f.value or "" for f in embed.fields
        )
        if "CLAUDE_CONFIG_DIR" in body or "/login" in body:
            failures.append(
                "org-disabled: told the user to sign in again, which provably "
                "cannot fix an account an admin switched off"
            )
        if "signed out" in body:
            failures.append(
                "org-disabled: called the account signed out, but it is signed "
                "in perfectly well, which is why a login does nothing"
            )
        if "admin" not in body.lower():
            failures.append(
                "org-disabled: never names the one person who can undo it"
            )
        if "klerk" not in body:
            failures.append("org-disabled: the notice never names the account")

        ids = [
            getattr(i, "custom_id", None)
            for i in alerts_mod.build_alert_view(
                ACCT, can_console=True, reason=REASON_ORG_DISABLED,
            ).children
        ]
        if any((i or "").startswith("auth:login:") for i in ids):
            failures.append(
                "org-disabled: offered a login terminal, the one button that "
                "cannot help here"
            )
        if not any((i or "").startswith("auth:retry:") for i in ids):
            failures.append(
                "org-disabled: no 'Try now' button, so the user's only option "
                "is to wait out the day-long retry after access comes back"
            )
        if not any((i or "").startswith("auth:snooze:") for i in ids):
            failures.append("org-disabled: no way to dismiss the notice")

        # The old notice must be untouched: a signed-out account really does
        # need a login, and losing that button is the opposite failure.
        ids_401 = [
            getattr(i, "custom_id", None)
            for i in alerts_mod.build_alert_view(
                ACCT, can_console=True, reason=REASON_RUNTIME_401,
            ).children
        ]
        if not any((i or "").startswith("auth:login:") for i in ids_401):
            failures.append(
                "org-disabled: the new branch swallowed the login button for "
                "an account that genuinely is signed out"
            )
    finally:
        config.CLAUDE_ACCOUNTS[:] = saved
    return failures


async def _test_unconfigured_account_is_dropped(store: StateStore) -> list[str]:
    """Removing an account from .env must not leave it nagging from The Ark.

    The runner only ever looks at configured accounts, so an alert for one the
    user has since deleted from CLAUDE_ACCOUNTS can never be resolved — it
    would sit in the table forever and, if the outage was never announced,
    announce itself on the next tick about an account that no longer exists.
    """
    failures: list[str] = []
    channel = _StubChannel()
    bot = _StubBot(store, channel)
    saved = list(config.CLAUDE_ACCOUNTS)
    try:
        config.CLAUDE_ACCOUNTS[:] = [OTHER]  # ACCT was removed from .env
        # Start from no record at all: re-opening the one the drain test left
        # behind would carry its "already announced" flag, and the silence
        # asserted below would prove nothing.
        store.drop_account_alert(ACCT)
        store.set_account_alert(ACCT, REASON_NO_TOKEN, "2026-07-27T10:00:00+00:00")
        await alerts_mod._drain_once(bot)
        if channel.sent:
            failures.append(
                "prune: announced an outage on an account the user had "
                "already removed from CLAUDE_ACCOUNTS"
            )
        if ACCT in store.get_account_alerts():
            failures.append(
                "prune: the record for an unconfigured account survived, so it "
                "would count against the usable-accounts total forever"
            )

        # With no rotation configured at all, CLAUDE_ACCOUNTS is empty for
        # reasons that have nothing to do with the alert — don't wipe the table.
        config.CLAUDE_ACCOUNTS[:] = []
        store.set_account_alert(ACCT, REASON_NO_TOKEN, "2026-07-27T11:00:00+00:00")
        await alerts_mod._drain_once(bot)
        if ACCT not in store.get_account_alerts():
            failures.append(
                "prune: an unset CLAUDE_ACCOUNTS wiped a live alert"
            )
        store.drop_account_alert(ACCT)
    finally:
        config.CLAUDE_ACCOUNTS[:] = saved
    return failures


async def _test_auth_panel_agrees_with_the_ark() -> list[str]:
    """The panel the outage notice links to must not contradict it.

    A server-rejected account leaves a perfectly valid-looking credentials
    file, so every on-disk check calls it signed in. The Ark says "signed out",
    the user taps through to the auth panel, and — before this — saw a green
    tick and a "Re-login" button next to the very account that just failed.

    The names it must agree on matter too, hence the realistic `.claude-x`
    directories: with plain names the panel's raw-directory label and the
    shared short label happen to coincide, and the disagreement this asserts
    on would be invisible.
    """
    failures: list[str] = []
    tmp = tempfile.mkdtemp(prefix="acct_panel_")
    try:
        good = Path(tmp, ".claude-good")
        rejected = Path(tmp, ".claude-rejected")
        for d in (good, rejected):
            d.mkdir()
            (d / ".credentials.json").write_text(
                '{"claudeAiOauth": {"refreshToken": "rt"}}', encoding="utf-8",
            )
        auth_clear_cache()
        dirs = [str(good), str(rejected)]

        baseline = await collect_account_statuses(dirs)
        if not all(s.logged_in for s in baseline):
            failures.append(
                "panel: the on-disk check alone should call both accounts "
                "signed in — this test no longer proves anything"
            )

        # The reasons ride along with the names: which button the panel may
        # offer depends on *why* an account is out, and passing a bare name
        # set (still supported) leaves every reason empty.
        statuses = await collect_account_statuses(
            dirs, None, {str(rejected): REASON_RUNTIME_401},
        )
        by_label = {s.label: s for s in statuses}
        expected = {account_label(d) for d in dirs}
        if set(by_label) != expected:
            failures.append(
                f"panel: names accounts {sorted(by_label)} where every other "
                f"surface (Ark notice, /status, dashboard, login terminal) "
                f"says {sorted(expected)} — the user has to work out that "
                f"they're the same account"
            )
            return failures
        if by_label["rejected"].logged_in:
            failures.append(
                "panel: showed a signed-out account as signed in, "
                "contradicting the Ark notice that links here"
            )
        if not by_label["good"].logged_in:
            failures.append(
                "panel: marked a healthy account signed out — the sideline "
                "leaked across accounts"
            )

        # The "Try now" button, and the one thing that can silently break it:
        # its custom_id carries a *position*, which the handler resolves back
        # through CLAUDE_ACCOUNTS. A view built from a differently ordered or
        # filtered list would point the button at the wrong account.
        from bot.discord.wizard import (
            _build_auth_panel_view, _resolve_auth_target,
        )

        saved_accounts = list(config.CLAUDE_ACCOUNTS)
        config.CLAUDE_ACCOUNTS[:] = dirs
        try:
            ids = [
                getattr(i, "custom_id", None)
                for i in _build_auth_panel_view(statuses, True).children
            ]
            retries = [i for i in ids if (i or "").startswith("auth:retry:")]
            if retries != ["auth:retry:1"]:
                failures.append(
                    "panel: expected one 'Try now' button, on the sidelined "
                    f"account at position 1, got {retries}; a healthy "
                    "account has no cooldown to clear"
                )
            else:
                target, problem = _resolve_auth_target(retries[0].split(":"))
                if problem or target != str(rejected):
                    failures.append(
                        "panel: the 'Try now' button resolves to "
                        f"{target or problem!r}, not the account it names"
                    )
            # A sideline the on-disk probe opened has no cooldown behind it,
            # so "Try now" would clear nothing and answer "already in
            # rotation" about an account the same panel draws with a cross.
            # Log in is the button that fixes that one, and it must survive.
            probe_out = await collect_account_statuses(
                dirs, None, {str(rejected): REASON_NO_TOKEN},
            )
            probe_ids = [
                getattr(i, "custom_id", None)
                for i in _build_auth_panel_view(probe_out, True).children
            ]
            if any((i or "").startswith("auth:retry:") for i in probe_ids):
                failures.append(
                    "panel: offered 'Try now' for an account with no saved "
                    "login, where it clears nothing"
                )
            if "auth:login:1" not in probe_ids:
                failures.append(
                    "panel: dropped the Log in button for an account whose "
                    "only fix is logging in"
                )

            # An org-disabled account is signed in fine, so a login terminal
            # is the one thing that cannot help it. Same rule as the Ark
            # notice, which links here.
            org_out = await collect_account_statuses(
                dirs, None, {str(rejected): REASON_ORG_DISABLED},
            )
            org_ids = [
                getattr(i, "custom_id", None)
                for i in _build_auth_panel_view(org_out, True).children
            ]
            if "auth:login:1" in org_ids:
                failures.append(
                    "panel: offered Log in for an org-disabled account, the "
                    "advice the Ark notice was fixed to stop giving"
                )
            if "auth:retry:1" not in org_ids:
                failures.append(
                    "panel: dropped 'Try now' for an org-disabled account, "
                    "the only action that helps once access returns"
                )
            if "auth:login:0" not in org_ids:
                failures.append(
                    "panel: the healthy account lost its own Log in button"
                )

            # Same for an account refused for an unpaid bill: signed in
            # fine, unblocked by paying, and Try now is for right after.
            bill_out = await collect_account_statuses(
                dirs, None, {str(rejected): REASON_BILLING_REFUSED},
            )
            bill_ids = [
                getattr(i, "custom_id", None)
                for i in _build_auth_panel_view(bill_out, True).children
            ]
            if "auth:login:1" in bill_ids:
                failures.append(
                    "panel: offered Log in for an account refused for an "
                    "unpaid bill, where signing in fixes nothing"
                )
            if "auth:retry:1" not in bill_ids:
                failures.append(
                    "panel: dropped 'Try now' for a billing-refused account"
                )

            rows: dict[int, int] = {}
            for item in _build_auth_panel_view(statuses, True).children:
                r = getattr(item, "row", 0)
                rows[r] = rows.get(r, 0) + 1
            if len(rows) > 5 or any(n > 5 for n in rows.values()):
                failures.append(
                    f"panel: breaks Discord's 5-rows-of-5 limit: {rows}"
                )
        finally:
            config.CLAUDE_ACCOUNTS[:] = saved_accounts
    finally:
        auth_clear_cache()
        shutil.rmtree(tmp, ignore_errors=True)
    return failures


def _test_billing_refused_notice_gives_the_right_advice() -> list[str]:
    """An account refused for an unpaid bill: pay, then Try now.

    The account is signed in fine, so the login copy and the login button are
    wrong for it in exactly the way they were for an org-disabled account.
    """
    failures: list[str] = []
    saved = list(config.CLAUDE_ACCOUNTS)
    config.CLAUDE_ACCOUNTS[:] = [OTHER, ACCT]
    try:
        embed = alerts_mod.build_alert_embed(ACCT, REASON_BILLING_REFUSED)
        body = (embed.description or "") + "".join(
            f.value or "" for f in embed.fields
        )
        if "CLAUDE_CONFIG_DIR" in body or "`/login`" in body:
            failures.append("billing: told the user to sign in again")
        if "signed out" in body:
            failures.append("billing: called a signed-in account signed out")
        if "claude.ai/settings/billing" not in body:
            failures.append("billing: never says where to pay")
        if "past due" not in body:
            failures.append("billing: never names the cause")
        if "klerk" not in body:
            failures.append("billing: the notice never names the account")

        ids = [
            getattr(i, "custom_id", None)
            for i in alerts_mod.build_alert_view(
                ACCT, can_console=True, reason=REASON_BILLING_REFUSED,
            ).children
        ]
        if any((i or "").startswith("auth:login:") for i in ids):
            failures.append("billing: offered a login terminal")
        if not any((i or "").startswith("auth:retry:") for i in ids):
            failures.append("billing: no 'Try now' button for after paying")
        if not any((i or "").startswith("auth:snooze:") for i in ids):
            failures.append("billing: no way to dismiss the notice")
    finally:
        config.CLAUDE_ACCOUNTS[:] = saved
    return failures


def _write_creds(account_dir: Path, expires: datetime | None, **extra) -> None:
    """A credentials file shaped like the CLI's, with a given login end date."""
    oauth = {"accessToken": "a", "refreshToken": "r", "expiresAt": 1}
    if expires is not None:
        oauth["refreshTokenExpiresAt"] = int(expires.timestamp() * 1000)
    oauth.update(extra)
    account_dir.mkdir(parents=True, exist_ok=True)
    (account_dir / ".credentials.json").write_text(
        json.dumps({"claudeAiOauth": oauth}), encoding="utf-8",
    )
    auth_clear_cache()


def _test_login_expiry_probe() -> list[str]:
    failures: list[str] = []
    tmp = Path(tempfile.mkdtemp(prefix="acct_expiry_probe_"))
    try:
        acct = tmp / ".claude-a"
        now = datetime.now(timezone.utc)
        ends = (now + timedelta(days=10)).replace(microsecond=0)
        _write_creds(acct, ends)
        got = login_expiry(acct)
        if got is None or abs((got - ends).total_seconds()) > 1:
            failures.append(f"probe: login end date read as {got}, want {ends}")
        if unusable_reason(acct) is not None:
            failures.append("probe: a login 10 days from its end read as unusable")

        # The verdict depends on the clock, so it must not be cached with
        # the file: the same untouched file has to flip once the date passes.
        if unusable_reason(acct, now=ends + timedelta(minutes=1)) != REASON_LOGIN_EXPIRED:
            failures.append(
                "probe: a login past its end date still read as usable - the "
                "picker would hand tasks to an account the CLI calls signed out"
            )

        # Past the end date the CLI can't renew, but the access token it
        # already holds keeps working until its own expiry. Calling the
        # account dead in that window would sideline it hours early.
        _write_creds(acct, ends, expiresAt=int(
            (ends + timedelta(hours=8)).timestamp() * 1000))
        if unusable_reason(acct, now=ends + timedelta(hours=1)) is not None:
            failures.append(
                "probe: an account still holding a live access token was "
                "called expired - the CLI would still run it"
            )
        if unusable_reason(acct, now=ends + timedelta(hours=9)) != REASON_LOGIN_EXPIRED:
            failures.append(
                "probe: still usable after both the login and its last access "
                "token ran out"
            )

        # An older CLI never wrote the field; garbage must not read as expired.
        for raw in (None, "soon", True, -5):
            _write_creds(acct, None, **({} if raw is None else
                                         {"refreshTokenExpiresAt": raw}))
            if login_expiry(acct) is not None or unusable_reason(acct) is not None:
                failures.append(
                    f"probe: refreshTokenExpiresAt={raw!r} was not treated as "
                    "'unknown'"
                )
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
        auth_clear_cache()
    return failures


async def _test_login_expiry_warning(store: StateStore) -> list[str]:
    failures: list[str] = []
    tmp = Path(tempfile.mkdtemp(prefix="acct_expiry_warn_"))
    channel = _StubChannel()
    bot = _StubBot(store, channel)
    saved = list(config.CLAUDE_ACCOUNTS)
    soon_dir, later_dir = tmp / ".claude-soon", tmp / ".claude-later"
    config.CLAUDE_ACCOUNTS[:] = [str(later_dir), str(soon_dir)]
    try:
        now = datetime.now(timezone.utc)
        _write_creds(soon_dir, now + timedelta(days=2))
        _write_creds(later_dir, now + timedelta(days=20))

        await alerts_mod._check_login_expiry(bot)
        if len(channel.sent) != 1:
            failures.append(
                f"expiry: expected one heads-up (only one login ends within "
                f"{alerts_mod.LOGIN_EXPIRY_WARN_DAYS}d), got {len(channel.sent)}"
            )
        else:
            embed = channel.sent[0][1]
            body = (getattr(embed, "description", "") or "")
            if "`soon`" not in body or "<t:" not in body:
                failures.append(
                    "expiry: heads-up didn't name the account and its end date"
                )
            fields = " ".join(f.value for f in getattr(embed, "fields", []))
            if "CLAUDE_CONFIG_DIR" not in fields:
                failures.append("expiry: heads-up carried no sign-in command")
            if "\u2014" in body or "\u2014" in fields:
                failures.append("expiry: heads-up copy contains an em dash")

        await alerts_mod._check_login_expiry(bot)
        if len(channel.sent) != 1:
            failures.append(
                "expiry: the heads-up repeated on the next tick - The Ark "
                "would get one a minute for three days"
            )

        # A token refresh rewrites the file with the SAME end date. That is
        # not a renewal, so it must stay quiet.
        _write_creds(soon_dir, now + timedelta(days=2))
        await alerts_mod._check_login_expiry(bot)
        if len(channel.sent) != 1:
            failures.append("expiry: a routine refresh was announced as a re-login")

        # A fresh /login moves the date weeks out: one confirmation, then quiet.
        _write_creds(soon_dir, now + timedelta(days=28))
        await alerts_mod._check_login_expiry(bot)
        if len(channel.sent) != 2 or not (channel.sent[-1][0] or "").startswith("✅"):
            failures.append("expiry: no confirmation after the login was renewed")
        if store.get_login_expiry_warnings():
            failures.append("expiry: warning record survived the renewal")
        await alerts_mod._check_login_expiry(bot)
        if len(channel.sent) != 2:
            failures.append("expiry: posted again after the renewal was confirmed")

        # An account already sidelined has its own notice; no second one.
        _write_creds(soon_dir, now + timedelta(days=1))
        store.set_account_alert(str(soon_dir), REASON_ORG_DISABLED,
                                now.isoformat())
        await alerts_mod._check_login_expiry(bot)
        if len(channel.sent) != 2:
            failures.append(
                "expiry: warned about an account that already has an outage "
                "notice open"
            )
        store.drop_account_alert(str(soon_dir))

        # Warned, then let it lapse, then signed in again: the outage notice
        # and its all-clear covered that, so the renewal is dropped silently.
        store.set_login_expiry_warned(
            str(soon_dir), (now - timedelta(hours=2)).isoformat(),
        )
        _write_creds(soon_dir, now + timedelta(days=28))
        await alerts_mod._check_login_expiry(bot)
        if len(channel.sent) != 2:
            failures.append(
                "expiry: a renewal after the login had lapsed got a second "
                "all-clear on top of the outage notice's"
            )
        if store.get_login_expiry_warnings():
            failures.append("expiry: lapsed warning record was never dropped")

        # An account taken out of rotation takes its record with it.
        store.set_login_expiry_warned("/gone/.claude-x", now.isoformat())
        await alerts_mod._check_login_expiry(bot)
        if "/gone/.claude-x" in store.get_login_expiry_warnings():
            failures.append("expiry: kept a record for an unconfigured account")

        # The auth panel shows the end date, flagged when it is close.
        _write_creds(soon_dir, now + timedelta(days=2))
        statuses = await collect_account_statuses(list(config.CLAUDE_ACCOUNTS))
        from bot.discord.wizard import _build_auth_panel_embed
        desc = _build_auth_panel_embed(statuses, True).description or ""
        if desc.count("login ends") != 2 or "⚠️ login ends" not in desc:
            failures.append(
                f"panel: login end dates missing or unflagged: {desc!r}"
            )
    finally:
        config.CLAUDE_ACCOUNTS[:] = saved
        shutil.rmtree(tmp, ignore_errors=True)
        auth_clear_cache()
    return failures


async def _amain() -> int:
    tmp = tempfile.mkdtemp(prefix="acct_alerts_")
    try:
        store = _fresh_store(tmp)
        all_failures = [
            ("state-machine", _test_state_machine(store)),
            ("drain", await _test_drain(store)),
            ("rendering", _test_rendering()),
            ("notice-copy", _test_notice_copy_is_honest()),
            ("org-disabled-advice",
             _test_org_disabled_notice_gives_the_right_advice()),
            ("billing-refused-advice",
             _test_billing_refused_notice_gives_the_right_advice()),
            ("unconfigured-dropped", await _test_unconfigured_account_is_dropped(store)),
            ("auth-panel-agrees", await _test_auth_panel_agrees_with_the_ark()),
            ("login-expiry-probe", _test_login_expiry_probe()),
            ("login-expiry-warning", await _test_login_expiry_warning(store)),
        ]
    finally:
        shutil.rmtree(tmp, ignore_errors=True)

    total = sum(len(f) for _, f in all_failures)
    if total:
        print("FAIL: account-alert tests")
        for name, fails in all_failures:
            for f in fails:
                print(f"  [{name}] {f}")
        return 1

    print("PASS: account-alert tests")
    for name, _ in all_failures:
        print(f"  - {name}")
    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(_amain()))
