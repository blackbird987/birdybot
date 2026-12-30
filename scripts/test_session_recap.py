#!/usr/bin/env python3
"""The end card: one compact card where a chain or a Done used to end in noise.

Pins the invariants in docs/design/session-recap.md:

  * parsing: the last ```recap block on the masked text, a block inside
    another session's ~~~ body is never read, "none" is nothing, caps on
    bullets, Next items, labels and the headline, a NEXT line without a pipe;
  * the card for every ending: shipped, held (with its branch row and
    reason), the verify preset, no code at all, the fallback with no recap,
    a failed tag push under "For you", the bot's own manual-check and
    not-delivered lines, leftovers and the decided line as notes only;
  * the facts come from git: the whole branch (``target...branch``), not the
    last step, the version from the release commit's subject, a commit hash
    the session named only once git confirms it;
  * the gate: a card with anything open never closes its thread, Close is the
    override, and every bot close goes through ``recap.close_thread``;
  * the record survives a StateStore reload, and month-old ones are pruned;
  * Next buttons send a full instruction (``messages``) and "Do all" one
    numbered list; the open items show in Needs you until someone writes;
  * the recap turn is read-only, on the RECAP origin, deletes its own status
    line and is skipped during a reboot drain;
  * the picture: the newest final check's on the same branch, from that check's
    own folder, else the one the recap names, else none and why; a failed recap
    turn or a removed worktree never costs it, neither "Look at" nor "No
    picture" is an open item, and "Look at" never stands on a card without its
    picture, also when Discord is what refuses it;
  * a Done's result card and a chain release's are left to the end card, and
    their status line names the version or commit instead;
  * everything stays inside Discord's limits (5 rows, 256-char title,
    1024-char fields, 80-char button labels).

Run: python scripts/test_session_recap.py
Exit 0 = all pass.
"""

from __future__ import annotations

import _bootstrap  # noqa: F401  -- relaunches under .venv if deps are missing

import asyncio
import inspect
import logging
import re
import shutil
import subprocess
import sys
import tempfile
import time
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from bot import config  # noqa: E402
from bot.claude.types import (  # noqa: E402
    Instance, InstanceOrigin, InstanceStatus, InstanceType,
)
from bot.engine import images, lifecycle, recap, waiting  # noqa: E402
from bot.engine.directives import choices  # noqa: E402
from bot.platform.base import ButtonSpec, CardSpec, RequestContext  # noqa: E402
from bot.store.state import StateStore  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]
FAILS: list[str] = []
PASSES = 0


def _check(name: str, cond: bool, detail: object = "") -> None:
    global PASSES
    if cond:
        PASSES += 1
    else:
        FAILS.append(f"{name}: {detail}" if detail != "" else name)
        print(f"FAIL {name} {detail}")


def _inst(iid: str = "t-1", **kw) -> Instance:
    base = dict(
        id=iid, name=None, instance_type=InstanceType.TASK, prompt="p",
        repo_name="bot", repo_path="/tmp", status=InstanceStatus.COMPLETED,
        session_id="sess-1",
    )
    base.update(kw)
    return Instance(**base)


class _Messenger:
    def __init__(self, cards: bool = True, owner: list[str] | None = None) -> None:
        self.sent: list[tuple[str, object, dict]] = []
        self.cards: list[tuple[CardSpec, object, dict]] = []
        self.closed: list[tuple[str, bool]] = []
        self.stripped: list[tuple[str, str]] = []
        self.edited: list[tuple[str, object, object]] = []
        self.deleted: list[str] = []
        self._owner = owner
        self._next = 500
        if not cards:
            self.send_card = None  # type: ignore[assignment]

    def _id(self) -> str:
        self._next += 1
        return str(self._next)

    async def send_card(self, _cid, card, buttons=None, silent=False,  # noqa: ANN001
                        mention_user_id=None):
        self.cards.append((card, buttons, {"silent": silent, "mention": mention_user_id}))
        return self._id()

    async def send_text(self, _cid, text, buttons=None, silent=False, **_kw):  # noqa: ANN001
        self.sent.append((text, buttons, {"silent": silent}))
        return self._id()

    async def send_result(self, _cid, text, metadata=None, buttons=None,  # noqa: ANN001
                          silent=False, mention_user_id=None):
        self.sent.append((text, buttons, {"silent": silent, "mention": mention_user_id}))
        return self._id()

    async def close_conversation(self, cid, *, skip_mention=False):  # noqa: ANN001
        self.closed.append((cid, skip_mention))

    async def strip_button_rows(self, _cid, msg_id, prefix):  # noqa: ANN001
        self.stripped.append((str(msg_id), prefix))

    async def edit_text(self, _cid, msg_id, text, buttons=None, **_kw):  # noqa: ANN001
        self.edited.append((str(msg_id), text, buttons))

    async def delete_message(self, _cid, msg_id):  # noqa: ANN001
        self.deleted.append(str(msg_id))

    async def owner_messages(self, _cid):  # noqa: ANN001
        return self._owner

    def shows_buttons(self, _cid):  # noqa: ANN001
        return True

    def markdown_to_markup(self, t):  # noqa: ANN001
        return t


class _Runner:
    def __init__(self, draining: bool = False, active: str | None = None) -> None:
        self.draining = draining
        self.active = active

    def check_spawn_allowed(self, by_person=False):
        return "Reboot in progress" if self.draining else None

    def active_instance_for_channel(self, _cid):  # noqa: ANN001
        return self.active


def _store(tmp: Path) -> StateStore:
    tmp.mkdir(parents=True, exist_ok=True)
    return StateStore(tmp / "state.json", tmp / "results")


def _ctx(store, messenger=None, runner=None, cid="chan-1") -> RequestContext:  # noqa: ANN001
    return RequestContext(
        messenger=messenger or _Messenger(), channel_id=cid, platform="discord",
        store=store, runner=runner or _Runner(), session_id="sess-1",
        repo_name="bot", user_id="owner-1",
    )


def _draft(facts=None, rec=None, final=None) -> recap.Draft:  # noqa: ANN001
    return recap.Draft(final=final or _inst(), facts=facts or recap.Facts(repo="bot"),
                       recap=rec)


def _ids(rows) -> list[list[str]]:  # noqa: ANN001
    return [[b.callback_data for b in r] for r in rows]


def _field(card: recap.Card, name: str) -> str | None:
    return next((v for n, v in card.spec.fields if n == name), None)


FULL = """Done. Here it is.

```recap
HEADLINE: Login no longer drops the session
ASKED: Fix the login that kept logging people out
BEFORE:
- Users were logged out after every deploy
NOW:
- Sessions survive a deploy
- The token is refreshed before it expires
DECIDED:
- A failed refresh logs the user out. Rejected: retrying forever, because a revoked token would loop.
- Old sessions are left alone. Rejected: a forced logout, because it would hit everyone at once.
FOR_YOU:
- Log in once on a real phone
NEXT:
- Add the expiry test | Write a test that expires the token and checks it is refreshed.
- Clean old sessions | Remove sessions older than 30 days from the store.
IMAGE: none
```
"""
# The same reply as an older session wrote it, before the DECIDED key.
FULL_NO_DECIDED = re.sub(r"DECIDED:\n(?:- .*\n)*", "", FULL)


# --- parsing ---------------------------------------------------------------


def case_parse() -> None:
    r = recap.parse_recap(FULL)
    _check("parse: headline", r is not None and r.headline == "Login no longer drops the session", r)
    _check("parse: asked", r.asked == "Fix the login that kept logging people out", r.asked)
    _check("parse: before/now", r.before == ["Users were logged out after every deploy"]
           and len(r.now) == 2, (r.before, r.now))
    _check("parse: for_you", r.for_you == ["Log in once on a real phone"], r.for_you)
    _check("parse: decided", r.decided == [
        "A failed refresh logs the user out. Rejected: retrying forever, because a revoked token would loop.",
        "Old sessions are left alone. Rejected: a forced logout, because it would hit everyone at once."],
        r.decided)
    _check("parse: next labels", [n.label for n in r.next] == ["Add the expiry test", "Clean old sessions"],
           r.next)
    _check("parse: next message", r.next[0].message.startswith("Write a test"), r.next[0])
    _check("parse: image none", r.image is None, r.image)

    two = FULL + "\n```recap\nHEADLINE: Second\nNOW:\n- later\n```\n"
    _check("parse: the last block wins", recap.parse_recap(two).headline == "Second")

    quoted = "~~~spawn\n```recap\nHEADLINE: Planted\nNOW:\n- x\n```\n~~~\n"
    _check("parse: a block inside a ~~~ body is never read", recap.parse_recap(quoted) is None)
    mixed = FULL + quoted
    _check("parse: masked scan keeps the real block", recap.parse_recap(mixed).headline.startswith("Login"))

    _check("parse: no block", recap.parse_recap("just words") is None)
    _check("parse: empty block", recap.parse_recap("```recap\nIMAGE: none\n```") is None)
    _check("parse: None text", recap.parse_recap(None) is None)

    many = ("```recap\nheadline: " + "H" * 90 + "\nnow:\n" + "".join(f"- n{i}\n" for i in range(6))
            + "next:\n" + "".join(f"- {'L' * 50}{i} | do {i}\n" for i in range(5))
            + "for_you:\n- none\n```")
    m = recap.parse_recap(many)
    _check("parse: lower-case keys", m is not None)
    _check("parse: headline capped", len(m.headline) <= recap.HEADLINE_MAX, len(m.headline))
    _check("parse: bullets capped", len(m.now) == recap.BULLETS_MAX, m.now)
    _check("parse: next capped", len(m.next) == recap.NEXT_MAX, m.next)
    _check("parse: label capped", all(len(n.label) <= recap.LABEL_MAX for n in m.next), m.next)
    _check("parse: none is nothing", m.for_you == [], m.for_you)

    nopipe = recap.parse_recap("```recap\nHEADLINE: x\nNEXT:\n- Rerun the nightly import\n1. Second item | go\n```")
    _check("parse: NEXT without a pipe", nopipe.next[0].label == "Rerun the nightly import"
           and nopipe.next[0].message == "Rerun the nightly import", nopipe.next)
    _check("parse: numbered bullets", nopipe.next[1].label == "Second item", nopipe.next)

    img = recap.parse_recap("```recap\nHEADLINE: x\nIMAGE: `docs/shot.png`\n```")
    _check("parse: image path unquoted", img.image == "docs/shot.png", img.image)

    # The phrasings a model writes for "nothing here" are nothing, and a real
    # item that merely starts with "No" is kept.
    for phrase in ("None.", "(none)", "Nothing for you.", "none needed", "nothing left",
                   "No open items", "no follow-ups", "No action needed from you",
                   "no next steps", "No further work.", "N/A", "-", "Nothing to do"):
        _check(f"parse: none phrasing {phrase!r}", recap._is_none(phrase))
    for real in ("No tests cover the parser; add them", "Nothing logs the retry, add a line",
                 "Log in on a phone", "None of the old tokens were revoked: revoke them"):
        _check(f"parse: real item {real!r} kept", not recap._is_none(real))
    nonep = recap.parse_recap("```recap\nHEADLINE: x\nFOR_YOU:\n- No action needed.\n"
                              "NEXT:\n- No further work\n```")
    _check("parse: none phrasing dropped from lists", nonep.for_you == [] and nonep.next == [],
           (nonep.for_you, nonep.next))

    # Decided: capped, lower-case key, "none" answers dropped, absent is empty.
    many = recap.parse_recap("```recap\nHEADLINE: x\ndecided:\n"
                             + "".join(f"- Call {i}. Rejected: other {i}\n" for i in range(5))
                             + "```")
    _check("parse: decided lower-case key", many is not None and many.decided[:1] == ["Call 0. Rejected: other 0"],
           many.decided if many else None)
    _check("parse: decided capped", len(many.decided) == recap.BULLETS_MAX, many.decided)
    for answer in ("- none", "- No decisions.", "none", "- no notable decisions", "- No judgment calls",
                   "- None worth noting.", "- No decisions were made", "- Nothing to report"):
        dn = recap.parse_recap(f"```recap\nHEADLINE: x\nDECIDED:\n{answer}\n```")
        _check(f"parse: decided {answer!r} is nothing", dn is not None and dn.decided == [],
               dn.decided if dn else None)
    _check("parse: a real decision starting with No is kept",
           not recap._is_none("No retry on a failed push. Rejected: retrying, it could push twice."))
    old = recap.parse_recap(FULL_NO_DECIDED)
    _check("parse: no DECIDED key is empty, the rest unchanged", "DECIDED" not in FULL_NO_DECIDED
           and old.decided == [] and len(old.now) == 2, (old.decided, old.now))
    _check("parse: a block with only DECIDED is no card",
           recap.parse_recap("```recap\nDECIDED:\n- Kept it small. Rejected: more.\n```") is None)

    token = "ghp_" + "A1b2C3d4E5f6G7h8I9j0K1l2M3n4O5p6Q7r8"
    dleak = recap.parse_recap("```recap\nHEADLINE: x\nDECIDED:\n- Used " + token + " here\n```")
    _check("parse: a secret in Decided is redacted", dleak is not None and dleak.decided
           and "ghp_" not in " ".join(dleak.decided), dleak.decided if dleak else None)
    leak = recap.parse_recap("```recap\nHEADLINE: x\nNOW:\n- " + "w " * 100
                             + token + "\n```")
    _check("parse: a secret is redacted before the clip", leak is not None
           and "ghp_" not in " ".join(leak.now), leak.now if leak else None)


# --- the card --------------------------------------------------------------


def case_cards() -> None:
    now = 1_000_000.0
    facts = recap.Facts(repo="bot", version="v1.2.3", commit="abc1234", subject="Login fix",
                        changelog=["Sessions survive deploys"], files=4, added=120, removed=8,
                        branch="claude-bot/t-1", target="master", model="claude-opus-5-5",
                        started_at=now - 3600)

    # Shipped, nothing open.
    clean = recap.Recap(headline="Login fixed", asked="Fix login", now=["Works"])
    c = recap.build_card(_draft(facts, clean), recap.EndState(kind="merged"), now=now)
    _check("shipped: status", c.spec.description.startswith("Shipped v1.2.3, merged into master"),
           c.spec.description)
    _check("shipped: size", "4 files, +120 -8" in c.spec.description, c.spec.description)
    _check("shipped: green", c.spec.color == "green", c.spec.color)
    _check("shipped: nothing open", c.open_items == [] and "open" not in c.spec.description)
    _check("shipped: footer", c.spec.footer.startswith("bot · 1h") and "abc1234" in c.spec.footer,
           c.spec.footer)
    rows = recap.card_buttons(c, "t-1", recap.EndState(kind="merged"))
    _check("shipped: only Missed", _ids(rows) == [["missed:t-1"]], _ids(rows))

    # Merged with open items: gold, counted, buttons.
    rec = recap.parse_recap(FULL)
    c = recap.build_card(_draft(facts, rec), recap.EndState(kind="merged"), now=now)
    _check("open: gold", c.spec.color == "gold")
    _check("open: count", "3 open" in c.spec.description, c.spec.description)
    _check("open: for you field", _field(c, "For you") == "• Log in once on a real phone",
           _field(c, "For you"))
    _check("open: next field numbered", (_field(c, "Next") or "").startswith("1. **Add the expiry test**"),
           _field(c, "Next"))
    rows = recap.card_buttons(c, "t-1", recap.EndState(kind="merged"))
    # Close on a row of its own: a tap strips its row whole, and Missed stays.
    _check("open: rows", _ids(rows) == [["choice:t-1:0", "choice:t-1:1", "choice:t-1:2"],
                                       ["recap_close:t-1"], ["missed:t-1"]], _ids(rows))
    _check("open: Do all label", rows[0][-1].label == recap.DO_ALL_LABEL)
    _check("open: field order", [n for n, _ in c.spec.fields] ==
           ["You asked", "Before", "Now", "Decided", "For you", "Next"], c.spec.fields)
    _check("open: decided field", (_field(c, "Decided") or "").startswith("• A failed refresh logs"),
           _field(c, "Decided"))
    _check("open: decided not counted", "3 open" in c.spec.description
           and not any("Rejected" in x for x in c.open_items), c.open_items)

    # No DECIDED key (old sessions): the card is exactly what it was.
    nod = recap.parse_recap(FULL_NO_DECIDED)
    c = recap.build_card(_draft(facts, nod), recap.EndState(kind="merged"), now=now)
    _check("no decided: field order as before", [n for n, _ in c.spec.fields] ==
           ["You asked", "Before", "Now", "For you", "Next"], c.spec.fields)
    _check("no decided: facts-only fallback has no Decided",
           _field(recap.build_card(_draft(facts, None), recap.EndState(kind="merged"), now=now),
                  "Decided") is None)

    # Only Decided: information, so nothing is open and nothing holds.
    only = recap.Recap(headline="Login fixed", asked="Fix login", now=["Works"],
                       decided=["Kept the old login page. Rejected: a redesign, out of scope."])
    c = recap.build_card(_draft(facts, only), recap.EndState(kind="merged"), now=now)
    _check("decided only: shown", _field(c, "Decided") == "• Kept the old login page. Rejected: a redesign, out of scope.",
           _field(c, "Decided"))
    _check("decided only: nothing open", c.open_items == [] and "open" not in c.spec.description,
           (c.open_items, c.spec.description))
    _check("decided only: green", c.spec.color == "green", c.spec.color)
    _check("decided only: no Close", _ids(recap.card_buttons(c, "t-1", recap.EndState(kind="merged")))
           == [["missed:t-1"]])

    # Held: branch row on the branch instance, reason line, Close.
    hf = recap.Facts(repo="bot", version="v1.2.3", branch="b", target="master",
                     hold_reason="it touches the release lock")
    c = recap.build_card(_draft(hf, clean), recap.EndState(kind="held", branch_instance_id="t-9"))
    _check("held: status", c.spec.description.startswith("v1.2.3 built, waiting for your merge"),
           c.spec.description)
    _check("held: reason", "Held: it touches the release lock" in c.spec.description)
    _check("held: reason on its own line", "\nHeld: " in c.spec.description,
           c.spec.description)
    _check("held: gold", c.spec.color == "gold")
    rows = recap.card_buttons(c, "t-1", recap.EndState(kind="held", branch_instance_id="t-9"))
    _check("held: rows", _ids(rows) == [["merge:t-9", "discard:t-9", "diff:t-9"],
                                       ["recap_close:t-1"], ["missed:t-1"]], _ids(rows))

    # A merge that went wrong: gold, and the status says what happened.
    sf = recap.Facts(repo="bot", version="v1.2.3", branch="b", target="master")
    c = recap.build_card(_draft(sf, clean), recap.EndState(kind="merge_stopped"))
    _check("stopped: status", c.spec.description.startswith(
        "Merged into master, stopped before deploy"), c.spec.description)
    _check("stopped: gold", c.spec.color == "gold", c.spec.color)
    c = recap.build_card(_draft(sf, clean), recap.EndState(kind="merge_failed"))
    _check("failed: status", c.spec.description.startswith("The merge did not land"),
           c.spec.description)
    _check("failed: gold", c.spec.color == "gold", c.spec.color)

    # Verify preset: held, no release.
    vf = recap.Facts(repo="bot", branch="b", target="master")
    c = recap.build_card(_draft(vf, clean), recap.EndState(kind="held", branch_instance_id="t-9"))
    _check("verify preset: status", c.spec.description.startswith("Built on its branch, waiting for your merge"),
           c.spec.description)

    # No code at all: research or a decision.
    research = recap.Recap(headline="Why the cache misses", asked="Why is it slow?",
                           before=["Nobody knew"], now=["The key includes a timestamp"])
    c = recap.build_card(_draft(recap.Facts(repo="bot"), research), recap.EndState(kind="local"))
    _check("no code: status", c.spec.description == "Nothing committed", c.spec.description)
    _check("no code: blurple", c.spec.color == "blurple", c.spec.color)
    _check("no code: no Close", _ids(recap.card_buttons(c, "q-1", recap.EndState())) == [["missed:q-1"]])

    # Committed in place.
    c = recap.build_card(_draft(recap.Facts(repo="bot", commit="deadbee"), clean),
                         recap.EndState(kind="local"))
    _check("local commit: status", c.spec.description == "Committed `deadbee`", c.spec.description)

    # Fallback: no recap at all.
    ff = recap.Facts(repo="bot", subject="Retry the webhook on 502", asked="the webhook keeps failing",
                     changelog=["Webhook retries on 502"], commit="abc1234")
    c = recap.build_card(_draft(ff, None), recap.EndState(kind="merged"))
    _check("fallback: title from subject", c.spec.title == "Retry the webhook on 502", c.spec.title)
    _check("fallback: asked from the owner", _field(c, "You asked") == "the webhook keeps failing")
    _check("fallback: now from changelog", _field(c, "Now") == "• Webhook retries on 502")
    c = recap.build_card(_draft(recap.Facts(repo="bot"), None), recap.EndState(kind="local"))
    _check("fallback: bare title", c.spec.title == "Work finished", c.spec.title)

    # Merge notes: problems under For you, noise dropped, the rest as notes.
    notes = ["Merged into master (3 commits)\nTags pushed: v1.2.3\n"
             "Tags not pushed: v1.2.3\n`remote: permission denied`\n"
             "ℹ️ No remote configured\nDeploy queued for bot"]
    c = recap.build_card(_draft(facts, clean), recap.EndState(kind="merged", merge_notes=notes))
    fy = _field(c, "For you") or ""
    _check("tag push: problem shown", "Tags not pushed: v1.2.3 (remote: permission denied)" in fy, fy)
    _check("tag push: counts as open", "1 open" in c.spec.description and c.spec.color == "gold",
           c.spec.description)
    nf = _field(c, "Notes") or ""
    _check("tag push: noise dropped", "Tags pushed" not in nf and "No remote" not in nf
           and "Merged into" not in nf, nf)
    _check("tag push: other note kept", "Deploy queued for bot" in nf, nf)
    secret_notes = ["Merged\nCould not push to https://x:ghp_A1b2C3d4E5f6G7h8I9j0K1l2M3n4O5p6Q7r8@github.com/a/b\n"
                    "`fatal: https://x:ghp_A1b2C3d4E5f6G7h8I9j0K1l2M3n4O5p6Q7r8@github.com denied`"]
    probs, _other = recap.split_merge_notes(secret_notes)
    _check("merge notes: redacted", probs and "ghp_A1b2" not in probs[0], probs)

    # The bot's own lines, leftovers and the decided line.
    bf = recap.Facts(repo="bot", commit="abc1234", manual_checks=["the phone layout"],
                     not_done=["the export button"], leftovers=2)
    c = recap.build_card(_draft(bf, clean), recap.EndState(kind="merged", decided_note="Merged on my own."))
    fy = _field(c, "For you") or ""
    _check("bot lines: manual check", "Check by hand: the phone layout" in fy, fy)
    _check("bot lines: not delivered", "Not delivered: the export button" in fy, fy)
    nf = _field(c, "Notes") or ""
    _check("notes: leftovers", "2 review leftovers filed in TODO.md" in nf, nf)
    _check("notes: decided", "Merged on my own." in nf, nf)
    _check("notes: not counted as open", "2 open" in c.spec.description, c.spec.description)

    # A merge that did not land.
    c = recap.build_card(_draft(facts, clean), recap.EndState(kind="merge_failed"))
    _check("merge failed: status", c.spec.description.startswith("The merge did not land"), c.spec.description)
    _check("merge failed: gold", c.spec.color == "gold")


def case_limits() -> None:
    long = "x" * 5000
    rec = recap.Recap(headline=long, asked=long, before=[long] * 3, now=[long] * 3,
                      decided=[long] * 3, for_you=[long] * 3,
                      next=[recap.NextItem("L" * 30, long) for _ in range(3)])
    facts = recap.Facts(repo="bot", manual_checks=[long] * 5, not_done=[long] * 5,
                        hold_reason=long, subject=long)
    c = recap.build_card(_draft(facts, rec), recap.EndState(
        kind="held", branch_instance_id="t-9", merge_notes=["Merged\n" + "\n".join([long] * 5)],
        decided_note=long))
    _check("limits: title", len(c.spec.title) <= 256, len(c.spec.title))
    _check("limits: fields", all(len(v) <= 1024 for _, v in c.spec.fields),
           [len(v) for _, v in c.spec.fields])
    _check("limits: field count", len(c.spec.fields) <= 25)
    _check("limits: description", len(c.spec.description) <= 4096, len(c.spec.description))

    def total(card: recap.Card) -> int:
        return len(card.spec.title) + len(card.spec.description) + len(card.spec.footer) + sum(
            len(n) + len(v) for n, v in card.spec.fields)
    _check("limits: whole embed under 6000", total(c) <= 6000, total(c))
    # The line above the picture is short and stays whole: the long fields
    # give way first.
    d = _draft(facts, rec)
    d.image_path, d.look_at = "shot.png", "The new button, at the top right. " * 6
    withpic = recap.build_card(d, recap.EndState(
        kind="held", branch_instance_id="t-9", merge_notes=["Merged\n" + "\n".join([long] * 5)],
        decided_note=long))
    _check("limits: the line above the picture stays whole",
           withpic.spec.fields[-1] == (recap.LOOK_AT_FIELD, d.look_at.strip()), withpic.spec.fields[-1])
    _check("limits: under 6000 with it", total(withpic) <= 6000, total(withpic))
    d.look_at = long
    withpic = recap.build_card(d, recap.EndState(kind="merged"))
    _check("limits: a long one is clipped",
           len(_field(withpic, recap.LOOK_AT_FIELD) or "") == recap.BULLET_CHARS)
    rows = recap.card_buttons(c, "t-1", recap.EndState(kind="held", branch_instance_id="t-9"))
    _check("limits: rows", len(rows) <= 5, len(rows))
    _check("limits: labels", all(len(b.label) <= 80 for r in rows for b in r))
    _check("limits: row width", all(len(r) <= 5 for r in rows))


# --- facts from git --------------------------------------------------------


def _git(repo: Path, *args: str) -> str:
    return subprocess.run(["git", *args], cwd=repo, check=True, capture_output=True,
                          text=True).stdout.strip()


def case_git_facts(tmp: Path) -> None:
    repo = tmp / "repo"
    repo.mkdir()
    _git(repo, "init", "-q", "-b", "master")
    _git(repo, "config", "user.email", "t@t")
    _git(repo, "config", "user.name", "t")
    (repo / "a.txt").write_text("a\n")
    _git(repo, "add", ".")
    _git(repo, "commit", "-qm", "base")
    _git(repo, "checkout", "-qb", "feature")
    for name in ("b.txt", "c.txt", "d.txt"):
        (repo / name).write_text("one\ntwo\n")
    _git(repo, "add", ".")
    _git(repo, "commit", "-qm", "Build the thing")
    (repo / "CHANGELOG.md").write_text("v1\n")
    _git(repo, "add", ".")
    _git(repo, "commit", "-qm", "v1.4.0: The thing")
    _git(repo, "checkout", "-q", "master")
    # Master moves on: its own change must not count as the branch's.
    (repo / "e.txt").write_text("1\n2\n3\n4\n5\n")
    _git(repo, "add", ".")
    _git(repo, "commit", "-qm", "unrelated")

    g = recap.git_facts(str(repo), "feature", "master")
    _check("git: whole branch, three dots", g.get("files") == 4 and g.get("added") == 7, g)
    _check("git: version from the release subject", g.get("version") == "v1.4.0", g)
    _check("git: newest commit", g.get("subject") == "v1.4.0: The thing", g)
    newest = _git(repo, "rev-parse", "--short", "feature")
    _check("git: newest hash", g.get("commit") == newest, (g.get("commit"), newest))

    hint = _git(repo, "rev-parse", "master")
    g = recap.git_facts(str(repo), None, None, hint)
    _check("git: no branch uses the confirmed hint", g.get("subject") == "unrelated"
           and "files" not in g, g)
    g = recap.git_facts(str(repo), None, None, "0123456789abcdef")
    _check("git: unknown hint is nothing", g == {}, g)
    g = recap.git_facts(str(repo), None, None, "--all")
    _check("git: a hint that is not a hash is never passed", g == {}, g)
    _check("git: missing repo", recap.git_facts(str(tmp / "nope"), "a", "b") == {})

    # gather_facts reads the release step's own result, not just git.
    store = _store(tmp / "gf")
    build = _inst("t-b", origin=InstanceOrigin.BUILD, repo_path=str(repo), branch="feature",
                  original_branch="master", needs_manual_verification=True,
                  manual_verify_reason="the phone layout", created_at="2026-11-23T10:00:00+00:00",
                  model="opus")
    ver = _inst("t-v", origin=InstanceOrigin.VERIFY, parent_id="t-b", repo_path=str(repo),
                verify_not_done="the export button", created_at="2026-11-23T10:30:00+00:00")
    rel = _inst("t-r", origin=InstanceOrigin.RELEASE, parent_id="t-v", repo_path=str(repo),
                branch="feature", original_branch="master",
                created_at="2026-11-23T11:00:00+00:00")
    for i in (build, ver, rel):
        store.update_instance(i)
    rel.result_file = str(tmp / "rel.md")
    Path(rel.result_file).write_text(
        "```summary\nCOMMIT: abc1234 v1.4.0: The thing\nCHANGELOG:\n- Added the thing\nVERSION: v1.4.0\n```")
    store.update_instance(rel)
    msgs = ["the dashboard is missing the export, can you add it", "sgo"]
    ctx = _ctx(store, _Messenger(owner=msgs))
    f = asyncio.run(recap.gather_facts(ctx, rel))
    _check("facts: lineage manual check", f.manual_checks == ["the phone layout"], f.manual_checks)
    _check("facts: lineage not done", f.not_done == ["the export button"], f.not_done)
    _check("facts: changelog from the release", f.changelog == ["Added the thing"], f.changelog)
    _check("facts: version from git", f.version == "v1.4.0", f.version)
    _check("facts: subject without version", f.subject == "The thing", f.subject)
    _check("facts: asked skips the approval", f.asked.startswith("the dashboard"), f.asked)
    _check("facts: build model", f.model == "opus", f.model)
    _check("facts: started at the build", f.started_at is not None
           and abs(f.started_at - 1795428000.0) < 1, f.started_at)
    txt = recap.facts_text(f)
    _check("facts text: carries the owner's words", "the dashboard is missing" in txt, txt)
    _check("facts text: release", "Release: v1.4.0" in txt, txt)


# --- the recap turn and the image ------------------------------------------


def case_recap_turn(tmp: Path) -> None:
    from bot.engine import step_spawn
    store = _store(tmp / "rt")
    final = _inst("t-r", origin=InstanceOrigin.RELEASE)
    store.update_instance(final)
    seen: dict = {}

    async def fake_spawn(ctx, source_id, cfg, strip_source_buttons=True, source_msg_id=None):  # noqa: ANN001
        seen.update(source=source_id, cfg=cfg, strip=strip_source_buttons)
        inst = _inst("q-recap", origin=InstanceOrigin.RECAP, instance_type=InstanceType.QUERY)
        inst.message_ids = {"discord": ["777"]}
        inst.result_file = str(tmp / "recap.md")
        Path(inst.result_file).write_text(FULL)
        return inst

    orig = step_spawn.spawn_from
    step_spawn.spawn_from = fake_spawn
    try:
        m = _Messenger()
        rec = asyncio.run(recap.run_recap_turn(_ctx(store, m), final, recap.Facts(repo="bot")))
        cfg = seen.get("cfg")
        _check("turn: parsed", rec is not None and rec.headline.startswith("Login"), rec)
        _check("turn: RECAP origin", cfg.origin == InstanceOrigin.RECAP, cfg.origin)
        _check("turn: read-only", cfg.mode == "explore" and cfg.permission_mode == "explore", cfg)
        _check("turn: resumes, posts nothing", cfg.resume_session and cfg.silent, cfg)
        _check("turn: leaves the source card", seen.get("strip") is False)
        _check("turn: facts in the prompt", config.RECAP_SLOT not in cfg.prompt
               and "Repo: bot" in cfg.prompt)
        _check("turn: status line deleted", m.deleted == ["777"], m.deleted)

        seen.clear()
        rec = asyncio.run(recap.run_recap_turn(_ctx(store, runner=_Runner(draining=True)),
                                               final, recap.Facts()))
        _check("turn: skipped in a drain", rec is None and not seen, seen)
        rec = asyncio.run(recap.run_recap_turn(_ctx(store), _inst(session_id=None), recap.Facts()))
        _check("turn: no session, no turn", rec is None and not seen)

        # Each refusal spawn_from would explain in the thread is skipped
        # quietly instead: the card goes out on the bot's facts alone.
        m = _Messenger()
        rec = asyncio.run(recap.run_recap_turn(
            _ctx(store, m, runner=_Runner(active="t-other")), final, recap.Facts()))
        _check("turn: skipped while another run holds the thread",
               rec is None and not seen and not m.sent, (seen, m.sent))
        from bot.engine import cmd_state
        orig_budget = cmd_state.check_budget
        cmd_state.check_budget = lambda _ctx: False
        try:
            m = _Messenger()
            rec = asyncio.run(recap.run_recap_turn(_ctx(store, m), final, recap.Facts()))
            _check("turn: skipped over budget, nothing said", rec is None and not seen
                   and not m.sent, (seen, m.sent))
        finally:
            cmd_state.check_budget = orig_budget
        rec = asyncio.run(recap.run_recap_turn(
            _ctx(store), _inst("t-gone", repo_path=str(tmp / "no-such-repo")), recap.Facts()))
        _check("turn: skipped when the repo is gone", rec is None and not seen, seen)
    finally:
        step_spawn.spawn_from = orig

    async def boom(*_a, **_kw):
        raise RuntimeError("spawn failed")
    step_spawn.spawn_from = boom
    try:
        d = asyncio.run(recap.prepare(_ctx(store, _Messenger()), final))
        _check("prepare: never raises", d.recap is None and d.facts.repo == "bot", d)
    finally:
        step_spawn.spawn_from = orig

    orig_turn = recap.run_recap_turn

    async def turn_boom(*_a, **_kw):
        raise RuntimeError("the turn itself raised")
    recap.run_recap_turn = turn_boom
    try:
        d = asyncio.run(recap.prepare(_ctx(store, _Messenger()), final))
        _check("prepare: survives the turn raising", d.recap is None and d.facts.repo == "bot", d)
    finally:
        recap.run_recap_turn = orig_turn

    # Pinned by source: the floor and the origin sets.
    _check("origin: caller-read", InstanceOrigin.RECAP in lifecycle._CALLER_READS_ORIGINS)
    _check("origin: no directives", InstanceOrigin.RECAP in lifecycle._NO_DIRECTIVE_ORIGINS)
    _check("origin: keeps the offer", InstanceOrigin.RECAP in lifecycle._KEEPS_CHOICE_OFFER_ORIGINS)
    _check("origin: not a turn", InstanceOrigin.RECAP in waiting._NOT_A_TURN)


def case_image(tmp: Path) -> None:
    from bot.claude import sandbox
    repo = tmp / "imgrepo"
    repo.mkdir()
    (repo / "shot.png").write_bytes(b"\x89PNG fake")
    outside = tmp / "elsewhere"
    outside.mkdir()
    (outside / "x.png").write_bytes(b"\x89PNG fake")
    final = _inst("t-img", repo_path=str(repo))
    store = _store(tmp / "img")

    kept = recap.keep_image(store, final, "shot.png")
    _check("image: kept outside the worktree", kept is not None
           and Path(kept).parent == config.DATA_DIR / recap.IMAGE_DIR_NAME
           and Path(kept).read_bytes() == b"\x89PNG fake", kept)
    _check("image: outside the repo refused", recap.keep_image(store, final, str(outside / "x.png")) is None)
    _check("image: not an image refused", recap.keep_image(store, final, str(ROOT / "README.md")) is None)

    # Kept pictures do not pile up: a week-old one goes on the next keep.
    pdir = tmp / "prune"
    pdir.mkdir()
    old, fresh = pdir / "t-old.png", pdir / "t-new.png"
    old.write_bytes(b"x")
    fresh.write_bytes(b"x")
    import os
    week = time.time() - recap.IMAGE_KEEP_S - 60
    os.utime(old, (week, week))
    gone = recap.prune_images(pdir)
    _check("image: old picture pruned", gone == 1 and not old.exists() and fresh.exists(),
           (gone, old.exists(), fresh.exists()))
    _check("image: prune of a missing dir is quiet", recap.prune_images(tmp / "nope") == 0)
    _check("image: none", recap.keep_image(store, final, None) is None)

    orig = sandbox.instance_confined
    sandbox.instance_confined = lambda *_a, **_kw: True
    try:
        data_png = config.DATA_DIR / "inside.png"
        data_png.write_bytes(b"\x89PNG fake")
        _check("image: a confined session cannot reach the data dir",
               recap.keep_image(store, final, str(data_png)) is None)
    finally:
        sandbox.instance_confined = orig
    _check("image: an unconfined one can", recap.keep_image(store, final, str(config.DATA_DIR / "inside.png"))
           is not None)


# --- the final check's picture ---------------------------------------------


class _Turn:
    """Stands in for the recap turn: what it was told, the picture it names."""

    def __init__(self, image: str | None = None, fails: bool = False) -> None:
        self.image, self.fails, self.told = image, fails, ""

    async def __call__(self, _ctx, _final, facts):  # noqa: ANN001
        self.told = recap.facts_text(facts)
        if self.fails:
            raise RuntimeError("the turn itself raised")
        return recap.Recap(headline="Done", asked="x", now=["y"], image=self.image)


class _Lines(logging.Handler):
    def __init__(self) -> None:
        super().__init__(logging.INFO)
        self.lines: list[str] = []

    def emit(self, record: logging.LogRecord) -> None:
        self.lines.append(record.getMessage())


def _prepare(store, final, turn, checks) -> tuple[recap.Draft, str]:  # noqa: ANN001
    """``recap.prepare`` with a stubbed turn: the draft, and what the log says
    about its picture (every such line, so a second one shows)."""
    seen, orig, level = _Lines(), recap.run_recap_turn, recap.log.level
    recap.run_recap_turn = turn
    recap.log.addHandler(seen)
    recap.log.setLevel(logging.INFO)
    # The owner's own thread. One with a guest in it, which is the default here,
    # may use no other folder anyway, and that would hide the check's own rule.
    ctx = replace(_ctx(store), thread_has_guest=False)
    try:
        draft = asyncio.run(recap.prepare(ctx, final, chain_instances=checks))
    finally:
        recap.run_recap_turn = orig
        recap.log.removeHandler(seen)
        recap.log.setLevel(level)
    head = f"End card: picture for {final.id}: "
    return draft, " / ".join(x[len(head):] for x in seen.lines if x.startswith(head))


def _bytes(path: str | None) -> bytes | None:
    return Path(path).read_bytes() if path else None


def case_check_picture(tmp: Path) -> None:
    home = tmp / "cp"
    repo, tree = home / "repo", home / "tree"
    repo.mkdir(parents=True)
    _git(repo, "init", "-q", "-b", "master")
    _git(repo, "config", "user.email", "t@t")
    _git(repo, "config", "user.name", "t")
    (repo / "a.txt").write_text("a\n")
    _git(repo, "add", ".")
    _git(repo, "commit", "-qm", "base")
    _git(repo, "worktree", "add", "-q", "-b", "feature", str(tree))

    told = re.search(r"`(mkdir -p \.shots [^`]*)`", config.VERIFY_PROMPT)
    _check("shots: the check is told how to make its folder", told is not None)
    shell = shutil.which("bash") or shutil.which("sh")

    def make_shots(where: Path) -> Path:
        """The folder, made by the very command the final check is given."""
        where.mkdir(exist_ok=True)
        made = where / ".shots"
        if told and shell:
            subprocess.run([shell, "-c", told.group(1)], cwd=where, check=True)
        else:  # no shell on this machine
            made.mkdir()
            (made / ".gitignore").write_text("*\n")
        return made

    shots, below = make_shots(tree), make_shots(tree / "app")
    new_png, old_png, work_png = b"\x89PNG new", b"\x89PNG old", b"\x89PNG from the work"
    (below / "result.png").write_bytes(b"\x89PNG from below")
    (shots / "result.png").write_bytes(new_png)
    (shots / "old.png").write_bytes(old_png)
    (shots / "work.png").write_bytes(work_png)
    _check("shots: git sees none of it", _git(tree, "status", "--porcelain") == "",
           _git(tree, "status", "--porcelain"))

    here = dict(repo_path=str(repo), worktree_path=str(tree), branch="feature",
                original_branch="master")

    def ran(iid: str, at: str, **kw) -> Instance:  # noqa: ANN003
        return _inst(iid, **{**here, "origin": InstanceOrigin.VERIFY,
                             "created_at": f"2026-12-28T{at}:00+00:00", **kw})

    store = _store(home / "s")
    final = _inst("t-r", origin=InstanceOrigin.RELEASE,
                  created_at="2026-12-28T12:00:00+00:00", **here)
    old = ran("t-v1", "10:00", verify_picture=".shots/old.png", verify_look_at="The old line")
    new = ran("t-v2", "11:00", verify_picture=".shots/result.png", verify_look_at="The new button")

    # The newest check, by its start: they come in oldest first here.
    turn = _Turn(image=".shots/work.png")
    draft, said = _prepare(store, final, turn, [old, new])
    _check("check picture: the newest check's", _bytes(draft.image_path) == new_png, draft.image_path)
    _check("check picture: with its line", draft.look_at == "The new button", draft.look_at)
    _check("check picture: the recap turn is told", "chosen already: write IMAGE: none" in turn.told,
           turn.told)
    _check("check picture: the log says so, once", said == "final check t-v2", said)
    kept = draft.image_path

    # Made while working in a subfolder: found by the full path it is asked for.
    d, said = _prepare(store, final, _Turn(), [old, ran(
        "t-sub", "11:00", verify_picture=str(below / "result.png"))])
    _check("check picture: from a subfolder, by its full path",
           _bytes(d.image_path) == b"\x89PNG from below", said)

    # It decides without one too: an older picture never stands in for it.
    for iid, kw, why in (
        ("t-v3", {"verify_no_picture": "only the log changed"}, "made none: only the log changed"),
        # Skipped, failed, run again by a retry, or it left the line out.
        ("t-v4", {}, "left none and no reason"),
    ):
        turn = _Turn()
        d, said = _prepare(store, final, turn, [new, ran(iid, "11:30", **kw)])
        _check(f"check picture: the newest {why.split(':')[0]}, no older one",
               d.image_path is None and d.look_at is None, d.image_path)
        _check(f"check picture: {iid} in the log", said == f"none (final check {iid} {why})", said)
        _check(f"check picture: {iid}, the turn may name one", "IMAGE" not in turn.told, turn.told)
        d, said = _prepare(store, final, _Turn(image=".shots/work.png"), [new, ran(iid, "11:30", **kw)])
        _check(f"check picture: {iid}, the work's own instead",
               _bytes(d.image_path) == work_png and d.look_at is None, d.image_path)
        _check(f"check picture: {iid}, the work in the log",
               said == f"the work (final check {iid} {why})", said)
        card = recap.build_card(d, recap.EndState(kind="merged"))
        _check(f"check picture: {iid}, a picture means no word on a missing one",
               _field(card, "Notes") is None and _field(card, recap.LOOK_AT_FIELD) is None,
               card.spec.fields)

    # Another branch's check shows other work. So does one whose branch a merge
    # cleared, also for a run that has no branch itself.
    other = ran("t-v5", "11:50", branch="other", verify_picture=".shots/old.png")
    merged = ran("t-v6", "11:55", branch=None, verify_picture=".shots/old.png")
    d, said = _prepare(store, final, _Turn(), [other, merged])
    _check("check picture: another branch's is not this card's", d.image_path is None, d.image_path)
    _check("check picture: nothing on this branch", said == "none (no final check on this branch)", said)
    d, said = _prepare(store, final, _Turn(), [new, other, merged])
    _check("check picture: this branch's, older than those", _bytes(d.image_path) == new_png, said)
    d, _ = _prepare(store, _inst("q-1", repo_path=str(repo)), _Turn(), [merged])
    _check("check picture: no branch matches none", d.image_path is None, d.image_path)

    # A file the check may not use: the recap's picture, then none.
    (repo / ".shots").mkdir()
    foreign = repo / ".shots" / "foreign.png"
    foreign.write_bytes(b"\x89PNG of another session")
    with (shots / "big.png").open("wb") as fh:
        fh.truncate(images.MAX_IMAGE_BYTES + 1)
    bad = {
        "missing": ".shots/gone.png",
        "too big": ".shots/big.png",
        "no picture": "a.txt",
        "only in the main folder": ".shots/foreign.png",
        "in the main folder by its full path": str(foreign),
    }
    try:
        (shots / "link.png").symlink_to(foreign)
        bad["a link to another folder"] = ".shots/link.png"
    except OSError:  # Windows without the right to make one
        pass
    for why, raw in bad.items():
        broken = ran("t-bad", "11:00", verify_picture=raw, verify_look_at="Not this one")
        turn = _Turn(image=".shots/work.png")
        d, said = _prepare(store, final, turn, [old, broken])
        _check(f"unusable, {why}: the work's instead",
               _bytes(d.image_path) == work_png and d.look_at is None, d.image_path)
        _check(f"unusable, {why}: the turn may name one", "IMAGE" not in turn.told, turn.told)
        _check(f"unusable, {why}: in the log",
               said == "the work (the one final check t-bad named cannot be used)", said)
        d, said = _prepare(store, final, _Turn(), [old, broken])
        _check(f"unusable, {why}: then none", d.image_path is None and d.look_at is None, d.image_path)
    # Without a worktree its folder is the main one, which every session shares.
    d, _ = _prepare(store, final, _Turn(), [ran(
        "t-main", "11:00", worktree_path=None, verify_picture=".shots/foreign.png")])
    _check("unusable: a check without a folder of its own", d.image_path is None, d.image_path)

    # The recap failing in any way costs the words, never the picture.
    async def no_turn(*_a, **_kw):  # noqa: ANN002, ANN003
        return None
    for what, stub in (("raises", _Turn(fails=True)), ("does not run", no_turn)):
        d, said = _prepare(store, final, stub, [new])
        _check(f"check picture: kept when the recap turn {what}", d.recap is None
               and _bytes(d.image_path) == new_png and d.look_at == "The new button", (d, said))

    # On the card: right above the picture, and nothing to do about it.
    m = _Messenger()
    asyncio.run(recap.post(_ctx(store, m, cid="chan-look"), draft, recap.EndState(kind="merged"),
                           close=True))
    spec = m.cards[0][0]
    _check("look at: the last field, with the picture", spec.fields[-1] == ("Look at", "The new button")
           and spec.image_path == kept, (spec.fields, spec.image_path))
    _check("look at: not an open item", spec.color == "green" and "open" not in spec.description
           and store.get_recap("chan-look")["open_items"] == [], spec)
    _check("look at: the thread still closes", m.closed == [("chan-look", True)], m.closed)
    bare = recap.build_card(replace(draft, image_path=None), recap.EndState(kind="merged"))
    _check("look at: never without a picture", _field(bare, "Look at") is None, bare.spec.fields)
    # As text there is no picture, so nothing to look at in it.
    m = _Messenger(cards=False)
    asyncio.run(recap.post(_ctx(store, m, cid="chan-text"), draft, recap.EndState(kind="merged"),
                           close=False))
    _check("look at: not in a card sent as text", "The new button" not in m.sent[0][0]
           and "Look at" not in m.sent[0][0] and "**You asked**" in m.sent[0][0], m.sent)

    # Nothing to see: said once in the notes, and that is information too.
    why = ran("t-v7", "11:30", verify_no_picture="only the log changed")
    d, _ = _prepare(store, final, _Turn(), [why])
    m = _Messenger()
    asyncio.run(recap.post(_ctx(store, m, cid="chan-none"), d, recap.EndState(kind="merged"),
                           close=True))
    spec = m.cards[0][0]
    _check("no picture: in the notes", dict(spec.fields).get("Notes")
           == "• No picture: only the log changed", spec.fields)
    _check("no picture: not an open item", spec.color == "green" and "open" not in spec.description
           and m.closed == [("chan-none", True)], (spec, m.closed))

    # Both lines are a session's own words.
    token = "ghp_" + "A1b2C3d4E5f6G7h8I9j0K1l2M3n4O5p6Q7r8"
    d, _ = _prepare(store, final, _Turn(), [ran(
        "t-v8", "11:30", verify_picture=".shots/result.png", verify_look_at="w " * 100 + token)])
    look = _field(recap.build_card(d, recap.EndState()), "Look at")
    _check("look at: a secret is redacted before the clip", look and "ghp_" not in look, look)
    d, said = _prepare(store, final, _Turn(), [ran(
        "t-v9", "11:30", verify_no_picture="w " * 100 + token)])
    note = _field(recap.build_card(d, recap.EndState()), "Notes")
    _check("no picture: a secret is redacted before the clip",
           note and "ghp_" not in note and "ghp_" not in said, (note, said))

    # What the merge does next: the folder goes, without force, the copy stays.
    _git(repo, "worktree", "remove", str(tree))
    _check("check picture: the copy outlives the worktree", not tree.exists()
           and _bytes(kept) == new_png, kept)


def case_discord_card(tmp: Path) -> None:
    """The real Discord messenger. A picture it cannot show costs the picture
    and the line about it, and nothing else on the card."""
    import discord

    from bot.discord import adapter
    home = tmp / "dc"
    home.mkdir()
    shot, big = home / "shot.PNG", home / "big.png"
    shot.write_bytes(b"\x89PNG fake")
    with big.open("wb") as fh:
        fh.truncate(adapter._CARD_IMAGE_MAX_BYTES + 1)

    class _Channel:
        def __init__(self, refusals: int) -> None:
            self.refusals, self.got = refusals, []

        async def send(self, *, embed, view, content, silent, file=None):  # noqa: ANN001
            self.got.append({
                "title": embed.title, "text": embed.description, "footer": embed.footer.text,
                "fields": [(f.name, f.value) for f in embed.fields], "shows": embed.image.url,
                "file": file and file.filename,
                "buttons": [b.custom_id for b in view.children] if view else [],
                "content": content, "silent": silent,
            })
            if file:
                file.close()
            if len(self.got) <= self.refusals:
                raise discord.HTTPException(SimpleNamespace(status=400, reason="Bad Request"), "no")
            return SimpleNamespace(id=900 + len(self.got))

    def send(picture: Path | None, refusals: int = 0, owner: str | None = None) -> tuple[str, list[dict]]:
        """The id that came back ("raised" when none did), and every message sent."""
        channel = _Channel(refusals)
        draft = replace(_draft(rec=recap.Recap(headline="Done", asked="x", now=["y"])),
                        image_path=picture and str(picture), look_at="The new button")
        card = recap.build_card(draft, recap.EndState(kind="merged"), now=1_000_000.0)
        messenger = adapter.DiscordMessenger(SimpleNamespace(get_channel=lambda _cid: channel))
        try:
            mid = asyncio.run(messenger.send_card(
                "1", card.spec, buttons=[[ButtonSpec("Close", "recap_close:t-1")]],
                silent=True, mention_user_id=owner))
        except discord.HTTPException:
            mid = "raised"
        return mid, channel.got

    mid, got = send(shot)
    _check("discord: sent once, with the picture", mid == "901" and len(got) == 1, (mid, got))
    full = got[0]
    _check("discord: the picture inside the card", full["file"] == "recap.png"
           and full["shows"] == "attachment://recap.png", full)
    _check("discord: its line right above it", full["fields"][-1] == ("Look at", "The new button"), full)
    bare = {**full, "fields": full["fields"][:-1], "shows": None, "file": None}
    _check("discord: the rest is a whole card", len(bare["fields"]) == 2 and bare["silent"] is True
           and bare["buttons"] == ["recap_close:t-1"], bare)

    ping = {"content": "<@7>", "silent": False}
    for what, came, want in (
        ("a picture it refuses, sent again without both", send(shot, refusals=1), ("902", [full, bare])),
        ("the ping stays on it", send(shot, refusals=1, owner="7"),
         ("902", [{**full, **ping}, {**bare, **ping}])),
        ("a picture that is gone, sent once without both", send(home / "gone.png"), ("901", [bare])),
        ("a picture that is too big, sent once without both", send(big), ("901", [bare])),
        ("no picture, no line about one", send(None), ("901", [bare])),
        # The card itself refused is the caller's to handle: it has the text form.
        ("a refused card raises", send(None, refusals=9), ("raised", [bare])),
        ("also once its picture is off", send(shot, refusals=9), ("raised", [full, bare])),
    ):
        _check(f"discord: {what}", came == want, came)


# --- posting, the gate, the record -----------------------------------------


def case_post_and_gate(tmp: Path) -> None:
    store = _store(tmp / "pg")
    final = _inst("t-1")
    store.update_instance(final)

    # Nothing open: posted, recorded, closed quietly.
    m = _Messenger()
    ctx = _ctx(store, m)
    clean = recap.Recap(headline="Done", asked="x", now=["y"])
    mid = asyncio.run(recap.post(ctx, _draft(final=final, rec=clean),
                                 recap.EndState(kind="merged"), close=True))
    _check("post: card sent", len(m.cards) == 1 and mid is not None, m.cards)
    _check("post: quiet when clean", m.cards[0][2] == {"silent": True, "mention": None}, m.cards[0][2])
    _check("post: closed", m.closed == [("chan-1", True)], m.closed)
    rec = store.get_recap("chan-1")
    _check("post: recorded", rec and rec["msg_id"] == mid and rec["open_items"] == [], rec)
    _check("post: card id not on the instance", mid not in (final.message_ids or {}).get("discord", []))

    # Loud (Autopilot) pings even when clean.
    m = _Messenger()
    asyncio.run(recap.post(_ctx(store, m), _draft(final=final, rec=clean),
                           recap.EndState(kind="merged"), close=True, loud=True))
    _check("post: loud pings", m.cards[0][2]["mention"] == "owner-1", m.cards[0][2])

    # Open items: pings, offer recorded with messages, never closes.
    m = _Messenger()
    ctx = _ctx(store, m)
    rec_full = recap.parse_recap(FULL)
    mid = asyncio.run(recap.post(ctx, _draft(final=final, rec=rec_full),
                                 recap.EndState(kind="merged"), close=True))
    _check("open: pings", m.cards[0][2]["mention"] == "owner-1", m.cards[0][2])
    _check("open: not closed", m.closed == [], m.closed)
    offer = store.get_choice_offer("chan-1")
    _check("open: offer on the card", offer and offer["msg_id"] == mid
           and offer["instance_id"] == "t-1", offer)
    _check("open: tap sends the full item",
           choices.tap_text(offer, 0, "Add the expiry test").startswith(recap.PICK_UP_PREFIX + "Add the expiry test.")
           and "Write a test that expires" in choices.tap_text(offer, 0, "Add the expiry test"),
           offer.get("messages"))
    allmsg = choices.tap_text(offer, 2, recap.DO_ALL_LABEL)
    _check("open: Do all is one numbered list", allmsg.startswith(recap.DO_ALL_PREFIX)
           and "1. Add the expiry test" in allmsg and "2. Clean old sessions" in allmsg, allmsg)

    # Every bot close goes through the gate.
    closed = asyncio.run(recap.close_thread(store, m, "chan-1", skip_mention=True))
    _check("gate: refuses while open", closed is False and m.closed == [], m.closed)
    # The Close button is the override.
    asyncio.run(recap.on_close_tap(ctx, "t-1", mid))
    rec = store.get_recap("chan-1")
    _check("close tap: record kept, emptied", rec and rec["msg_id"] == mid
           and rec["open_items"] == [] and rec["held"] is False, rec)
    _check("close tap: still known as the card", recap.card_record(store, "chan-1", mid) is not None)
    _check("close tap: offer closed", store.get_choice_offer("chan-1") is None)
    _check("close tap: only the Close row off the card", (mid, "recap_close:") in m.stripped
           and not any(pfx in ("merge:", "missed:") for _mid, pfx in m.stripped), m.stripped)
    _check("close tap: closed", m.closed == [("chan-1", True)], m.closed)
    closed = asyncio.run(recap.close_thread(store, _Messenger(), "chan-1"))
    _check("gate: closes once nothing is open", closed is True)

    # Decided never holds the thread open: posted quietly, recorded with
    # nothing open, closed, and the gate lets a later close through.
    m = _Messenger()
    decided = recap.Recap(headline="Done", asked="x", now=["y"],
                          decided=["Left the cache alone. Rejected: clearing it, it would slow every start."])
    asyncio.run(recap.post(_ctx(store, m, cid="chan-d"), _draft(final=final, rec=decided),
                           recap.EndState(kind="merged"), close=True))
    drec = store.get_recap("chan-d")
    _check("decided post: nothing open in the record", drec and drec["open_items"] == [], drec)
    _check("decided post: quiet", m.cards and m.cards[0][2] == {"silent": True, "mention": None},
           m.cards[0][2] if m.cards else None)
    _check("decided post: closed", m.closed == [("chan-d", True)], m.closed)
    _check("decided post: no open items for the gate", recap.open_items_for(store, "chan-d") == [])
    _check("decided post: gate closes", asyncio.run(recap.close_thread(store, _Messenger(), "chan-d")) is True)
    items = [i for i in waiting.collect(store, waiting.ThreadIndex(), now=time.time())
             if i.kind == "open_items" and i.thread_id == "chan-d"]
    _check("decided post: not in Needs you", items == [], items)

    # No send_card: the text fallback still posts.
    m = _Messenger(cards=False)
    asyncio.run(recap.post(_ctx(store, m, cid="chan-2"), _draft(final=final, rec=clean),
                           recap.EndState(kind="local"), close=False))
    _check("fallback post: as text", m.sent and m.sent[0][0].startswith("**Done**"), m.sent)

    # The embed refused: the same card goes out as text, buttons and all.
    class _Refusing(_Messenger):
        def __init__(self, result_ok: bool = True, text_ok: bool = True) -> None:
            super().__init__()
            self.result_ok, self.text_ok = result_ok, text_ok

        async def send_card(self, *_a, **_kw):
            raise RuntimeError("embed refused")

        async def send_result(self, *a, **kw):
            if not self.result_ok:
                raise RuntimeError("refused")
            return await super().send_result(*a, **kw)

        async def send_text(self, *a, **kw):
            if not self.text_ok:
                raise RuntimeError("refused")
            return await super().send_text(*a, **kw)

    m = _Refusing()
    mid2 = asyncio.run(recap.post(_ctx(store, m, cid="chan-2b"), _draft(final=final, rec=clean),
                                  recap.EndState(kind="local"), close=True))
    _check("refused embed: posted as text with its buttons", mid2 and len(m.sent) == 1
           and m.sent[0][1] and _ids(m.sent[0][1])[-1] == ["missed:t-1"], m.sent)
    _check("refused embed: recorded and closed", store.get_recap("chan-2b")["msg_id"] == mid2
           and m.closed == [("chan-2b", True)], (store.get_recap("chan-2b"), m.closed))

    # Nothing could be posted: no record, and the thread stays as it is.
    m = _Refusing(result_ok=False, text_ok=False)
    mid2 = asyncio.run(recap.post(_ctx(store, m, cid="chan-2c"), _draft(final=final, rec=clean),
                                  recap.EndState(kind="local"), close=True))
    _check("nothing posted: no record, not closed", mid2 is None
           and store.get_recap("chan-2c") is None and m.closed == [],
           (mid2, store.get_recap("chan-2c"), m.closed))

    # The Next offer failing to record does not lose the card.
    orig_offer = choices.open_offer

    def offer_boom(*_a, **_kw):
        raise RuntimeError("offer store broke")
    choices.open_offer = offer_boom
    try:
        m = _Messenger()
        mid2 = asyncio.run(recap.post(_ctx(store, m, cid="chan-2d"), _draft(final=final, rec=rec_full),
                                      recap.EndState(kind="merged"), close=True))
        _check("offer failure: card posted and recorded", mid2 and len(m.cards) == 1
               and store.get_recap("chan-2d")["open_items"], store.get_recap("chan-2d"))
        _check("offer failure: still never closes with open items", m.closed == [], m.closed)
    finally:
        choices.open_offer = orig_offer

    # Held: never closes even with close=True, and a branch tap resolves it.
    held_inst = _inst("t-3", branch="claude-bot/t-3")
    store.update_instance(held_inst)
    m = _Messenger()
    ctx = _ctx(store, m, cid="chan-3")
    mid = asyncio.run(recap.post(ctx, _draft(final=held_inst, rec=clean),
                                 recap.EndState(kind="held", branch_instance_id="t-3"), close=False))
    _check("held: pings", m.cards[0][2]["mention"] == "owner-1")
    _check("held: card found by id", recap.card_record(store, "chan-3", mid) is not None
           and recap.card_record(store, "chan-3", "other") is None)
    new_id = asyncio.run(recap.move_branch_action_off_card(ctx, mid, "Merging..."))
    _check("held: progress off the card", new_id and new_id != mid
           and (mid, "merge:") in m.stripped, (new_id, m.stripped))
    # The gate reads the branch from its instance, so a merge that left the
    # branch in place (a failure) resolves nothing.
    asyncio.run(recap.branch_resolved(ctx))
    _check("held: branch still there, still open", m.closed == [], m.closed)
    held_inst.branch = None            # the merge cleared it
    store.update_instance(held_inst)
    asyncio.run(recap.branch_resolved(ctx))
    _check("held: resolved closes", m.closed == [("chan-3", True)], m.closed)

    # A held branch keeps the thread open while the branch exists, whoever
    # releases it: the gate reads the branch instance, not the record alone.
    branch_inst = _inst("t-7", branch="claude-bot/t-7")
    store.update_instance(branch_inst)
    m = _Messenger()
    ctx = _ctx(store, m, cid="chan-4")
    mid4 = asyncio.run(recap.post(ctx, _draft(final=branch_inst, rec=clean),
                                  recap.EndState(kind="held", branch_instance_id="t-7"),
                                  close=True))
    _check("held gate: post with close=True stays open", m.closed == [], m.closed)
    _check("held gate: record names the branch",
           store.get_recap("chan-4")["branch_instance_id"] == "t-7", store.get_recap("chan-4"))
    closed = asyncio.run(recap.close_thread(store, m, "chan-4", skip_mention=True))
    _check("held gate: refuses while the branch exists", closed is False and m.closed == [],
           m.closed)
    # A newer card in the same thread replaces the record but carries the
    # waiting branch forward, so it cannot close the thread past it.
    m2 = _Messenger()
    m2._next = 700
    mid4b = asyncio.run(recap.post(_ctx(store, m2, cid="chan-4"), _draft(final=final, rec=clean),
                                   recap.EndState(kind="merged"), close=True))
    rec4 = store.get_recap("chan-4")
    _check("held carry: a newer card keeps the branch's hold", m2.closed == []
           and rec4["held"] is True and rec4["branch_instance_id"] == "t-7"
           and rec4["instance_id"] == "t-1", (m2.closed, rec4))
    carry_card, carry_rows, _ = m2.cards[0]
    notes = dict(carry_card.fields).get("Notes", "")
    _check("held carry: the newer card says so and can be closed",
           recap.CARRIED_HOLD_NOTE in notes and carry_card.color == "gold"
           and [f"{recap.CLOSE_ACTION}:t-1"] in _ids(carry_rows)
           and not any(i.startswith("merge:") for r in _ids(carry_rows) for i in r),
           (notes, _ids(carry_rows)))
    _check("held carry: the older card is still a card",
           recap.card_record(store, "chan-4", mid4) is not None
           and recap.card_record(store, "chan-4", mid4b) is not None
           and rec4["cards"] == [mid4], rec4.get("cards"))
    _check("held carry: the older card's Close comes off",
           (mid4, f"{recap.CLOSE_ACTION}:") in m2.stripped, m2.stripped)
    branch_inst.branch = None          # a typed /merge or fleet ship
    store.update_instance(branch_inst)
    closed = asyncio.run(recap.close_thread(store, m, "chan-4", skip_mention=True))
    _check("held gate: closes once the branch is gone", closed is True
           and m.closed == [("chan-4", True)], m.closed)
    store.put_recap("chan-5", {"msg_id": "5", "posted_at": time.time(), "open_items": [],
                               "held": True, "instance_id": "gone", "branch_instance_id": "gone"})
    closed = asyncio.run(recap.close_thread(store, _Messenger(), "chan-5"))
    _check("held gate: a pruned instance holds nothing", closed is True)

    # A merge that went wrong never pings from the card, open items or not:
    # the banner or warning beside it pings.
    for kind in ("merge_failed", "merge_stopped"):
        m = _Messenger()
        asyncio.run(recap.post(_ctx(store, m, cid="chan-6"), _draft(final=final, rec=rec_full),
                               recap.EndState(kind=kind), close=False, loud=True))
        _check(f"{kind}: card silent", m.cards[0][2] == {"silent": True, "mention": None},
               m.cards[0][2])
        _check(f"{kind}: not closed", m.closed == [], m.closed)

    # The record survives a reload, and month-old ones are pruned.
    store.put_recap("old", {"posted_at": time.time() - 40 * 86400, "open_items": ["x"]})
    store.put_recap("chan-9", {"posted_at": time.time(), "open_items": ["a"], "msg_id": "9"})
    store.save()
    again = _store(tmp / "pg")
    _check("record: survives a reload", again.get_recap("chan-9") == store.get_recap("chan-9"),
           again.get_recap("chan-9"))
    store.put_recap("chan-10", {"posted_at": time.time(), "open_items": []})
    _check("record: month-old pruned", store.get_recap("old") is None)


def case_needs_you(tmp: Path) -> None:
    store = _store(tmp / "ny")
    now = time.time()
    store.put_recap("th-1", {"posted_at": now - 60, "open_items": ["Log in on a phone", "b"],
                             "repo": "bot", "headline": "Login fixed"})
    store.put_recap("th-2", {"posted_at": now - 60, "open_items": [], "repo": "bot"})
    store.put_recap("th-3", {"posted_at": now - 8 * 86400, "open_items": ["x"], "repo": "bot"})
    store.put_recap("th-4", {"posted_at": now - 600, "open_items": ["y"], "repo": "bot"})
    idx = waiting.ThreadIndex()
    idx.threads["th-4"] = waiting.ThreadRef("th-4", "bot", None, "t", None, None, now - 10)
    items = [i for i in waiting.collect(store, idx, now=now) if i.kind == "open_items"]
    keys = {i.thread_id for i in items}
    _check("needs you: listed", keys == {"th-1"}, keys)
    if items:
        _check("needs you: detail", items[0].detail == "Log in on a phone (+1 more)", items[0].detail)
        _check("needs you: title", items[0].title == "Login fixed", items[0].title)
    _check("needs you: kind exists", any(k.name == "open_items" for k in waiting.KINDS))


# --- the wiring ------------------------------------------------------------


def case_wiring() -> None:
    # The prompt asks for DECIDED between NOW and FOR_YOU, and its cap was
    # raised for it (the TL;DR keeps its own 900).
    p = config.RECAP_PROMPT
    _check("prompt: DECIDED between NOW and FOR_YOU",
           0 < p.find("NOW:") < p.find("DECIDED:") < p.find("FOR_YOU:"))
    _check("prompt: DECIDED is never how the code is built", "Never how the code is built" in p)
    _check("prompt: cap is 1300", "under 1300 characters" in p and "under 900 characters" not in p)
    _check("prompt: TL;DR cap untouched", "Under 900 characters" in config.TLDR_PROMPT)
    # The final check makes the picture while the app still runs, the recap
    # turn never does.
    v = config.VERIFY_PROMPT
    _check("check prompt: the picture before the cleanup",
           0 < v.find("## Step 5") < v.find("## Show it") < v.find("## Step 6: Cleanup"))
    _check("check prompt: it stays there for the bot to copy",
           v.find("## Show it") < v.find("Leave it there") < v.find("## Step 6: Cleanup"))
    _check("check prompt: the real size limit, for a picture and a GIF alike",
           f"result.png (or .gif), under {images.MAX_IMAGE_BYTES // 1_000_000} MB" in v)
    _check("check prompt: the full path, a check may work in a subfolder",
           "PICTURE: <full path, or" in v)
    _check("check prompt: named in the report, before SUMMARY",
           0 < v.rfind("RESULT: pass | fail") < v.rfind("PICTURE:") < v.rfind("LOOK_AT:")
           < v.rfind("SUMMARY:"))
    _check("check prompt: no picture fails nothing", "never a reason for fail or manual" in v)
    _check("check prompt: the bot shows it", "Do not post it with the image directive" in v)
    _check("prompt: the recap turn makes none", "Never make one now" in p)

    done = _inst(origin=InstanceOrigin.DONE)
    rel = _inst(origin=InstanceOrigin.RELEASE)
    com = _inst(origin=InstanceOrigin.COMMIT)
    asking = _inst(origin=InstanceOrigin.DONE, needs_input=True)
    failed = _inst(origin=InstanceOrigin.DONE, status=InstanceStatus.FAILED)
    # Outside a caller that posts the card (a /retry, a cooldown retry), the
    # run keeps its own result and buttons.
    _check("suppress: not without a card coming", not lifecycle._end_card_follows(done)
           and not lifecycle._end_card_follows(rel) and not recap.card_will_follow())
    with recap.card_follows():
        _check("suppress: Done", lifecycle._end_card_follows(done))
        _check("suppress: chain release", lifecycle._end_card_follows(rel))
        _check("suppress: not a commit", not lifecycle._end_card_follows(com))
        _check("suppress: not a question", not lifecycle._end_card_follows(asking))
        _check("suppress: not a failure", not lifecycle._end_card_follows(failed))
    _check("suppress: the context resets", not recap.card_will_follow())
    tok = recap.begin_card_follows()
    try:
        _check("suppress: token form", recap.card_will_follow())
    finally:
        recap.end_card_follows(tok)
    _check("suppress: token resets", not recap.card_will_follow())

    async def in_task() -> bool:
        return recap.card_will_follow()

    async def outer() -> tuple[bool, bool]:
        with recap.card_follows():
            inside = await in_task()
            # A task created inside copies the context: a spawn_from run
            # awaited directly sees it, which is the point.
            copied = await asyncio.create_task(in_task())
        return inside, copied
    _check("suppress: an awaited run sees it", asyncio.run(outer()) == (True, True))

    # The approval words never stand in for what was asked.
    for t in ("go", "sgo", "ship it", "yes go ahead", "Ok, do it!", "lgtm, merge",
              "build and verify"):
        _check(f"approval: {t!r}", recap._approval_only(t))
    for t in ("fix login bug", "go fix the login", "yes but rename the file first",
              "ship the export button"):
        _check(f"not approval: {t!r}", not recap._approval_only(t))
    s = "```summary\nCOMMIT: abc1234567 msg\nCHANGELOG:\n- x\nVERSION: v2.0.0\n```"
    _check("status: version", lifecycle.finalize_status(s) == "done: v2.0.0")
    _check("status: commit", lifecycle.finalize_status(s.replace("v2.0.0", "none"))
           == "done: committed abc1234")
    _check("status: nothing", lifecycle.finalize_status("no block") is None)

    # Every bot-initiated close goes through the gate.
    offenders = []
    for path in (ROOT / "bot").rglob("*.py"):
        if path.name == "recap.py" or "telegram" in path.parts:
            continue
        for n, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
            if re.search(r"\.close_conversation\(", line) and "def close_conversation" not in line:
                offenders.append(f"{path.relative_to(ROOT)}:{n}")
    _check("gate: no direct close outside recap", not offenders, offenders)

    from bot.engine import callbacks, chain_runner, steps
    cr = inspect.getsource(chain_runner._run_autopilot_chain)
    _check("chain: old notes gone", "Couldn't be verified automatically" not in cr
           and "Chain complete on branch" not in cr
           and "not everything asked for was delivered" not in cr)
    _check("chain: card prepared before the merge",
           cr.index("recap.prepare(") < cr.index("_finalize_merge("))
    _check("chain: merge reports, does not close", "skip_close=True" in cr and "report=merge_report" in cr)
    od = inspect.getsource(steps.on_done)
    _check("done: card prepared before the merge", od.index("recap.prepare(") < od.index("_finalize_merge("))
    _check("done: no close on a question", "if result.needs_input:" in od)
    _check("done: a stopped merge gets its card", 'kind="merge_stopped"' in od)
    _check("chain: a stopped merge gets its card",
           cr.index('kind="merge_stopped"') < cr.index('"merge_stopped",'))
    cb = inspect.getsource(callbacks.handle_callback)
    _check("callbacks: Close wired", "recap.CLOSE_ACTION" in cb)
    _check("send_result: marks a card left out",
           "inst.card_left_out = True" in inspect.getsource(lifecycle.send_result))


def case_branch_finish(tmp: Path) -> None:
    """A merge resolved from a card never puts buttons on a status line."""
    from bot.engine import branch_actions
    store = _store(tmp / "bf")
    for left_out in (True, False):
        inst = _inst("t-bf", origin=InstanceOrigin.RELEASE, branch=None,
                     card_left_out=left_out,
                     message_ids={"discord": ["status-1"]})
        store.update_instance(inst)
        m = _Messenger()
        asyncio.run(branch_actions._finish_branch_action(
            _ctx(store, m, cid="chan-bf"), inst, "Merged", "prog-1",
            keep_open=True, on_card=True))
        touched = [e[0] for e in m.edited]
        if left_out:
            _check("branch finish: left-out card, status line untouched",
                   touched == ["prog-1"] and m.edited[0][2] is None, m.edited)
        else:
            _check("branch finish: a posted result card loses its branch buttons",
                   touched == ["prog-1", "status-1"], m.edited)


def main() -> int:
    with tempfile.TemporaryDirectory() as d:
        tmp = Path(d)
        orig = config.DATA_DIR
        config.DATA_DIR = tmp / "data"
        config.DATA_DIR.mkdir()
        try:
            case_parse()
            case_cards()
            case_limits()
            case_git_facts(tmp)
            case_recap_turn(tmp)
            case_image(tmp)
            case_check_picture(tmp)
            case_discord_card(tmp)
            case_post_and_gate(tmp)
            case_needs_you(tmp)
            case_wiring()
            case_branch_finish(tmp)
        finally:
            config.DATA_DIR = orig
    print(f"{PASSES} passed, {len(FAILS)} failed")
    return 1 if FAILS else 0


if __name__ == "__main__":
    raise SystemExit(main())
