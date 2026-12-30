"""Regression test for the promise-without-a-directive nudge.

Background: a turn's process EXITS when the turn ends. A turn that tells the
user "I'll report back when the tests finish" and arms neither a
``[BOT_CMD: /wake]`` nor a ``[BOT_CMD: /watch]`` leaves the thread with nothing
that can resume it, and the promised message never arrives. Observed
2026-08-31 in a thread whose session had run the test suite, promised results,
and left zero watches and zero pending wakes behind — it simply died.

``lifecycle.check_wake_request`` now catches that case and re-invokes the
session once with ``_PROMISE_NUDGE_PROMPT`` so the SESSION arms a real
directive. This test locks the two halves that matter:

* the detector (``lifecycle.promises_continuation``) fires on a real promise
  and not on prose that merely quotes or discusses one, and
* the nudge is a NUDGE, never a wake: it re-invokes, it respects the shared
  nudge cap, it stands down whenever the thread already has something to
  resume it (an armed watch, a pending wake), and it never fires from a
  build/worktree session.

The history this must not undo: an earlier ``WAKE_PROMISE_RE`` *scheduled* a
3-minute wake off this same prose and fired phantom re-checks on text that
only discussed a build. That is why every assertion below is about who gets
re-invoked, and none is about a poll being scheduled off prose.

Calls the real production ``check_wake_request`` with lightweight stubs so the
test can't drift from what the engine actually does.

Run: python scripts/test_wake_promise_nudge.py
Exit 0 = all pass, exit 1 = failures.
"""

from __future__ import annotations

import _bootstrap  # noqa: F401  -- relaunches under .venv if deps are missing

import asyncio
import os
import sys

_HERE = os.path.dirname(os.path.abspath(__file__))
_ROOT = os.path.dirname(_HERE)
sys.path.insert(0, _ROOT)

from bot import config
from bot.engine.lifecycle import (
    _PROMISE_NUDGE_PROMPT,
    check_wake_request,
    claims_self_wake,
    promises_continuation,
)

_failures: list[str] = []
_checks = 0


def _check(label: str, cond: bool) -> None:
    global _checks
    _checks += 1
    if cond:
        print(f"  ok:   {label}")
    else:
        _failures.append(label)
        print(f"  FAIL: {label}")


def _detect(text: str, expected: bool) -> None:
    got = promises_continuation(text)
    _check(f"want={expected!s:5} :: {text[:64]!r}", got == expected)


# ---- Stubs ---------------------------------------------------------------
class _Msgr:
    def __init__(self) -> None:
        self.sent: list[str] = []

    async def send_text(self, cid, text, silent=False) -> None:
        self.sent.append(text)


class _Store:
    """Enough StateStore to answer everything check_wake_request asks."""

    def __init__(self, watch=None, pending_wake=None) -> None:
        self.wakes: list[str] = []
        self.watches: list[object] = []
        self._watch = watch
        self._pending = pending_wake
        self.cancelled = 0
        self.updated: list[object] = []

    def add_wake(self, prompt, channel_id, next_run_at, repo_name, repo_path, **_said) -> None:
        self.wakes.append(prompt)

    def watch_for_channel(self, channel_id):
        return self._watch

    def pending_wake_for_channel(self, channel_id):
        return self._pending

    def list_watches(self):
        return list(self.watches)

    def add_watch(self, watch):
        self.watches.append(watch)
        return watch

    def cancel_wakes(self, channel_id) -> int:
        self.cancelled += 1
        return 0

    def update_watch(self, watch) -> None:
        self.updated.append(watch)

    def update_schedule(self, sched) -> None:
        self.updated.append(sched)


class _Ctx:
    def __init__(self, source="user_message", nudge=0, store=None) -> None:
        self.channel_id = "c1"
        self.source = source
        self.messenger = _Msgr()
        self.store = store or _Store()
        self._nudge = nudge
        self._wake = 0

    def bump_nudge_count(self) -> int:
        self._nudge += 1
        return self._nudge

    def reset_nudge_count(self) -> None:
        self._nudge = 0

    def bump_wake_count(self) -> int:
        self._wake += 1
        return self._wake

    def reset_wake_count(self) -> None:
        self._wake = 0


class _Inst:
    def __init__(self, branch=None, warn=False) -> None:
        self.id = "q-1"
        self.branch = branch
        self.warning_pinned = warn
        self.repo_name = "bot"
        self.repo_path = "/x"
        self.nothing_new = False


def _run(text, *, source="user_message", branch=None, warn=False, nudge=0,
         watch=None, pending_wake=None, image_failures=None):
    ctx = _Ctx(source, nudge=nudge, store=_Store(watch=watch, pending_wake=pending_wake))
    asyncio.run(check_wake_request(ctx, _Inst(branch, warn), final_text=text,
                                   image_failures=image_failures))
    return ctx


_PROMISE = "Tests are running. I'll report back when the tests finish."


# ---- A duration that could not be read is said, once --------------------
print("An unreadable wait is named in the one confirmation message")
for _args, _arms, _parts in (
    ("delay=2h3x", "wakes", ('"2h3x"', "the default", "I'll check back in ~3 min")),
    ("delay=2 hours", "wakes", ('"2 hours"', "the default")),
):
    c = _run(f"[BOT_CMD: /wake {_args}]\n~~~wake\ngo\n~~~")
    _check(f"/wake {_args}: armed", len(getattr(c.store, _arms)) == 1)
    _check(f"/wake {_args}: exactly one message", len(c.messenger.sent) == 1)
    _check(f"/wake {_args}: names the value and the default",
           all(p in c.messenger.sent[0] for p in _parts))
for _args, _shown in (("delay=2h30m", "2.5 h"), ("delay=2h 30m", "2.5 h"), ("reason=x", "3 min")):
    c = _run(f"[BOT_CMD: /wake {_args}]\n~~~wake\ngo\n~~~")
    _check(f"/wake {_args}: one plain confirmation",
           len(c.messenger.sent) == 1 and _shown in c.messenger.sent[0]
           and "couldn't read" not in c.messenger.sent[0])
c = _run("[BOT_CMD: /watch pid=1 timeout=3days]\n~~~watch\ngo\n~~~")
_check("/watch timeout=3days: armed, one message naming the value and what is used",
       len(c.store.watches) == 1 and len(c.messenger.sent) == 1
       and '"3days"' in c.messenger.sent[0] and "6.0 h" in c.messenger.sent[0])
c = _run("[BOT_CMD: /watch pid=1 timeout=2h30m]\n~~~watch\ngo\n~~~")
_check("/watch timeout=2h30m: no notice",
       len(c.messenger.sent) == 1 and "couldn't read" not in c.messenger.sent[0])


# ---- Detection: real promises ------------------------------------------
print("A promise to continue after this turn must be detected")
_detect("I'll report back when the tests finish", True)
_detect("I'm monitoring the build and will update you", True)
_detect("Once CI completes I'll pull the numbers", True)
_detect("polling the job in the background", True)
_detect("I'm polling in the background", True)
_detect("I'll keep an eye on the deploy", True)
_detect("I'll check back once the backtest lands", True)
_detect("waiting for the suite to finish", True)
_detect("I will let you know when it's done", True)
_detect("I'll keep checking the log", True)

# ---- Detection: camouflage and near-misses -------------------------------
print("Prose that only quotes or discusses a promise must NOT be detected")
_detect("Never say ```\nI'll report back when the tests finish\n```", False)
_detect("The banned phrase is `I'll report back when it's done`.", False)
_detect('The guidance bans "I\'ll report back when the tests finish".', False)
_detect("Reply or tap a button when you want me to continue.", False)
_detect("I checked the deploy and it was clean.", False)
_detect("The tests finished and all 42 passed.", False)
_detect("I'll wait for your reply before touching it.", False)
_detect("Watch out for the None case in that branch.", False)
# The claim path's own trigger phrase is not a promise — a different check
# owns it, and both firing would double-report the same turn.
_detect("Self-wake queued (~4 min).", False)
# Real false positives found in 520 archived result files, all fixed by
# requiring "in the background" rather than a bare job noun.
_detect("Unarmed polling rules are clamped so they always run a check.", False)
_detect("However healthy the watching looks, a rule that has not run trips.", False)
_detect("Answer it by watching the original run, not by guessing.", False)
# Third-person prose about THIS bot's own machinery. The repo writes these
# sentences constantly (CLAUDE.md, review reports, design notes) and none of
# them is a promise — the participle has no first-person subject and does not
# start a clause. Firing here is the exact failure that got the predecessor
# regex deleted, so these are load-bearing negatives.
_detect("The scheduler is polling in the background every 30 seconds.", False)
_detect("A watch keeps running in the background until the pid is gone.", False)
_detect("That job was running in the background when the bot restarted.", False)
_detect("Builds run in the background in their own worktree.", False)
# ...but the same participle WITH a first-person owner is a promise.
_detect("I left the suite running in the background.", True)
_detect("I've got the bench polling in the background.", True)
_detect("Kicked it off. Watching the log in the background.", True)
_detect("I'll ping you once the build lands.", True)
_detect("I'll come back to you with the numbers when the run finishes.", True)
_detect("Come back to me if it breaks.", False)
# A first-person contraction needs its apostrophe. Without that, "id" — a word
# this repo writes constantly — reads as "I'd", and "ill"/"im" as "I'll"/"I'm".
_detect("The wave id keeps running in the background until the last child lands.", False)
_detect("Still ill from that refactor, the id fields run in the background.", False)
# A subjectless wait is a promise; a third-person or instructional one is not.
_detect("Waiting for the suite to finish.", True)
_detect("Kicked off the bench. Waiting for the run to complete.", True)
_detect("I'm waiting for the deploy to land.", True)
_detect("The chain is waiting for the build to finish before merging.", False)
_detect("You will need to wait for the tests to finish first.", False)
_detect("A step that was waiting for the deploy to land is now unblocked.", False)

# ---- The nudge -----------------------------------------------------------
print("Promise with nothing armed -> exactly one nudge, no poll")
c = _run(_PROMISE)
_check("exactly one wake scheduled", len(c.store.wakes) == 1)
_check("it carries the promise-nudge prompt",
       c.store.wakes and c.store.wakes[0] == _PROMISE_NUDGE_PROMPT)
_check("nudge counter bumped (shared cap)", c._nudge == 1)
_check("user told the promise was unbacked",
       any("armed nothing" in s for s in c.messenger.sent))

print("Promise while a watch is already armed -> nothing scheduled")
c = _run(_PROMISE, watch=object())
_check("armed watch stands the nudge down", len(c.store.wakes) == 0)

print("Promise while a wake is already pending -> nothing scheduled")
c = _run(_PROMISE, pending_wake=object())
_check("pending wake stands the nudge down", len(c.store.wakes) == 0)

# ...but the wake that FIRED this turn is not a pending one. The scheduler
# deletes a fired wake only after the resumed turn returns, so the row visible
# here is the one being consumed — counting it would silence the nudge for the
# likeliest case of all: a watch or wake resumes the thread, the job is still
# running, and the turn says "I'll report back" again.
print("Promise on a wake-fired turn -> the firing row does not stand it down")
c = _run(_PROMISE + "\n[TURN_COMPLETE]", source="wake", pending_wake=object())
_check("wake-fired turn still nudged", len(c.store.wakes) == 1)
_check("and it is the promise nudge",
       c.store.wakes and c.store.wakes[0] == _PROMISE_NUDGE_PROMPT)
print("Promise on a cooldown-retry turn -> a pending wake still stands it down")
c = _run(_PROMISE + "\n[TURN_COMPLETE]", source="cooldown", pending_wake=object())
_check("cooldown turn consumes no wake row", len(c.store.wakes) == 0)

print("Promise from a build/worktree session -> nothing scheduled")
c = _run(_PROMISE, branch="claude-bot/t-1")
_check("worktree session excluded", len(c.store.wakes) == 0)

print("Promise from a context-exhausted session -> handoff notice, no nudge")
c = _run(_PROMISE, warn=True)
_check("no re-invoke when out of context", len(c.store.wakes) == 0)
_check("user told to start a fresh thread",
       any("out of context" in s for s in c.messenger.sent))

print("A turn that armed a real watch -> watch armed, no nudge")
_watch_txt = (
    "Kicked off the suite.\n"
    "I'll report back when the tests finish.\n"
    '[BOT_CMD: /watch pid=999999 log="artifacts/run.log" label="suite"]\n'
    "~~~watch\nread the tail of artifacts/run.log and report failures\n~~~"
)
c = _run(_watch_txt)
_check("watch armed", len(c.store.watches) == 1)
_check("no nudge on top of the watch", len(c.store.wakes) == 0)

print("A turn that armed a real wake -> wake armed, no nudge")
_wake_txt = (
    "Deploy is out.\n"
    "I'll report back when the deploy finishes.\n"
    '[BOT_CMD: /wake delay=300 reason="poll deploy"]\n'
    "~~~wake\ncheck the deploy status\n~~~"
)
c = _run(_wake_txt)
_check("exactly one wake, and it is the real one", len(c.store.wakes) == 1)
_check("the real prompt, not the nudge",
       c.store.wakes and "check the deploy status" in c.store.wakes[0])

print("Claim and promise together -> claim notice only, exactly one outcome")
_both = "Self-wake queued (~4 min). I'll report back when the tests finish."
_check("both detectors would fire on this text",
       claims_self_wake(_both) and promises_continuation(_both))
c = _run(_both)
_check("claim wins: nothing scheduled", len(c.store.wakes) == 0)
_check("exactly one message posted", len(c.messenger.sent) == 1)
_check("and it is the claim notice",
       c.messenger.sent and "no valid" in c.messenger.sent[0])

print("Nudge cap -> stop notice instead of another nudge")
c = _run(_PROMISE, nudge=config.MAX_CONSEC_NUDGES)
_check("no further nudge past the cap", len(c.store.wakes) == 0)
_check("stop notice surfaced",
       any("Stopped after" in s for s in c.messenger.sent))

print("A clean turn with neither -> silent, and the nudge counter resets")
c = _run("Fixed the parser and committed. Suite is green.", nudge=3)
_check("nothing scheduled", len(c.store.wakes) == 0)
_check("nothing posted", len(c.messenger.sent) == 0)
_check("nudge counter reset", c._nudge == 0)

print("An unattended dead-end still nudges (unattended path untouched)")
c = _run("Next I'll read the roadmap and re-verify.", source="cooldown")
_check("unattended dead-end still re-invoked", len(c.store.wakes) == 1)

# ---- Images that did not post --------------------------------------------
# 2026-11-18: a turn shared several GIFs, some never posted, and the session
# went on as if they had: the "couldn't share" line reached Discord and never
# the session. The failures now ride on whatever resumes the thread next, or
# re-invoke the session under the same shared nudge cap.
from types import SimpleNamespace  # noqa: E402

from bot.engine.images import ImageFailure  # noqa: E402

_FAILED = [ImageFailure("out/motion.gif", "Discord upload failed (HTTPException)")]
_SHARED = "Here are the clips."

print("Failed images on a clean turn -> the session is re-invoked with the list")
c = _run(_SHARED, image_failures=_FAILED)
_check("exactly one wake scheduled", len(c.store.wakes) == 1)
_check("it names the image and the reason",
       c.store.wakes and "`out/motion.gif`" in c.store.wakes[0]
       and "upload failed" in c.store.wakes[0])
_check("nudge counter bumped (shared cap)", c._nudge == 1)
_check("user told it is being retried",
       any("retry the images" in s for s in c.messenger.sent))

print("No failures -> nothing changes")
c = _run(_SHARED, image_failures=[])
_check("nothing scheduled", len(c.store.wakes) == 0 and not c.messenger.sent)

print("Failed images plus a promise -> one nudge answers both")
c = _run(_SHARED + " " + _PROMISE, image_failures=_FAILED)
_check("one wake", len(c.store.wakes) == 1)
_check("carrying the image list and the promise nudge",
       c.store.wakes and "motion.gif" in c.store.wakes[0]
       and _PROMISE_NUDGE_PROMPT in c.store.wakes[0])

print("Failed images while this turn armed a wake -> the note rides on it")
c = _run(_wake_txt, image_failures=_FAILED)
_check("still exactly one wake", len(c.store.wakes) == 1)
_check("the real prompt, with the image note in front",
       c.store.wakes and "check the deploy status" in c.store.wakes[0]
       and c.store.wakes[0].index("motion.gif") < c.store.wakes[0].index("check the deploy"))

print("Failed images while this turn armed a watch -> the note rides on it")
c = _run(_watch_txt, image_failures=_FAILED)
_check("watch armed, no extra wake",
       len(c.store.watches) == 1 and len(c.store.wakes) == 0)
_check("the watch prompt carries the note",
       c.store.watches and "motion.gif" in c.store.watches[0].prompt
       and "report failures" in c.store.watches[0].prompt)

print("Failed images with a watch armed by an earlier turn -> folded, not superseded")
_old_watch = SimpleNamespace(prompt="read the bench log")
c = _run(_SHARED, image_failures=_FAILED, watch=_old_watch)
_check("no wake added", len(c.store.wakes) == 0)
_check("the earlier watch now carries the note",
       "motion.gif" in _old_watch.prompt and "read the bench log" in _old_watch.prompt
       and c.store.updated == [_old_watch])

print("Failed images with a wake pending from an earlier turn -> folded")
_old_wake = SimpleNamespace(prompt="check CI")
c = _run(_SHARED, image_failures=_FAILED, pending_wake=_old_wake)
_check("no wake added", len(c.store.wakes) == 0)
_check("the pending wake carries the note",
       "motion.gif" in _old_wake.prompt and "check CI" in _old_wake.prompt)

print("Failed images with only a recurring nudge row -> it is left alone")
_recurring = SimpleNamespace(prompt="daily standup", is_recurring=True)
c = _run(_SHARED, image_failures=_FAILED, pending_wake=_recurring)
_check("recurring row untouched", _recurring.prompt == "daily standup")
_check("the session is re-invoked instead",
       len(c.store.wakes) == 1 and "motion.gif" in c.store.wakes[0])

print("Failed images from a build/worktree session -> notice, never a wake")
c = _run(_SHARED, image_failures=_FAILED, branch="claude-bot/t-1")
_check("nothing scheduled", len(c.store.wakes) == 0)
_check("user told to ask for them again",
       any("ask it to share them again" in s for s in c.messenger.sent))

print("Failed images past the nudge cap -> stop notice, no loop")
c = _run(_SHARED, image_failures=_FAILED, nudge=config.MAX_CONSEC_NUDGES)
_check("no further nudge", len(c.store.wakes) == 0)
_check("stop notice surfaced", any("Stopped after" in s for s in c.messenger.sent))

print("Failed images while this turn's watch could not be armed -> still nudged")
_saved_max = config.WATCH_MAX_ACTIVE
config.WATCH_MAX_ACTIVE = 0
try:
    c = _run(_watch_txt, image_failures=_FAILED)
finally:
    config.WATCH_MAX_ACTIVE = _saved_max
_check("no watch armed", len(c.store.watches) == 0)
_check("the session is still re-invoked with the list",
       len(c.store.wakes) == 1 and "motion.gif" in c.store.wakes[0])

print("Failed images with a /wake that has no body (not a wake) -> still nudged")
c = _run('[BOT_CMD: /wake delay=300 reason="x"]', image_failures=_FAILED)
_check("one wake carrying the list",
       len(c.store.wakes) == 1 and "motion.gif" in c.store.wakes[0])

print("Failed images on an unattended dead-end -> one nudge carries both")
c = _run("Next I'll read the roadmap.", source="cooldown", image_failures=_FAILED)
_check("one wake", len(c.store.wakes) == 1)
_check("image note plus the dead-end nudge",
       c.store.wakes and "motion.gif" in c.store.wakes[0]
       and "SYSTEM NUDGE" in c.store.wakes[0])

# ---- The eval flag -------------------------------------------------------
# The runtime recovers from this; eval counts how often it has to, and points
# at the prompt block that was supposed to prevent it.
print("eval flags the same turn and attributes it to WAKE_GUIDANCE")
from bot.engine.eval import _ATTRIBUTION, _check_unarmed_promise  # noqa: E402

_flags = _check_unarmed_promise(_Inst(), _PROMISE)
_check("unarmed promise flagged", len(_flags) == 1)
_check("evidence quotes the promising phrase",
       bool(_flags) and bool(_flags[0].evidence))
_check("evidence comes from the cleaned text, not a fenced quote",
       not _check_unarmed_promise(
           _Inst(), "Never say ```\nI'll report back when the tests finish\n```"))
_check("owner is WAKE_GUIDANCE",
       any(cat == "constraint_violation" and frag in _flags[0].message
           and owner == "WAKE_GUIDANCE"
           for cat, frag, owner in _ATTRIBUTION))
_check("a turn that armed a watch is not flagged",
       _check_unarmed_promise(_Inst(), _watch_txt) == [])
_check("a turn that armed a wake is not flagged",
       _check_unarmed_promise(_Inst(), _wake_txt) == [])
_check("worktree build not flagged (WAKE_GUIDANCE is not injected there)",
       _check_unarmed_promise(_Inst(branch="claude-bot/t-1"), _PROMISE) == [])
_check("a clean turn is not flagged",
       _check_unarmed_promise(_Inst(), "Fixed the parser. Suite is green.") == [])


if _failures:
    print(f"\n{len(_failures)} of {_checks} check(s) FAILED:")
    for f in _failures:
        print(f"  - {f}")
    sys.exit(1)
print(f"\nAll {_checks} checks passed.")
