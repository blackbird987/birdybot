#!/usr/bin/env python3
"""Harness for the bookkeeping every merge path shares.

/merge, the Merge button, both resolver exits and the chain's
``_finalize_merge`` all merge through ``steps.merge_and_record``, and every
unattended merge that fails records through ``steps.record_merge_failure``.
Five hand-kept copies had drifted, so this pins what the one copy must do:

- a landed merge clears the branch from sibling instances by the name it had
  *before* the merge (two resolver copies read it afterwards, got None, and
  cleared nothing), and drops the pending merge
- a merge onto a tree missing a release, or left broken, skips deploy
  bookkeeping on every path, not only the chain's
- a failed merge refreshes the pending merge's failure kind and leaves it open
- the Merge button holds a post-Done thread open on a tree that must not ship
- the outcome is never lost: without a message to put it on it is posted, and
  so it is when Discord refuses the edit, with the ways to retry it carries
- a failed unattended merge is recorded even when its banner cannot be posted
- every resolver exit and manual path goes through the shared helper
- ``_finalize_merge`` reports a merge onto a tree that must not ship as
  STOPPED, not MERGED: the chain used to log "complete" for one (E17)

Run: python scripts/test_merge_paths.py
Exit 0 = all pass.
"""
from __future__ import annotations

import _bootstrap  # noqa: F401  -- relaunches under .venv if deps are missing

import asyncio
import inspect
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from bot.claude.runner import ClaudeRunner  # noqa: E402
from bot.claude.types import (  # noqa: E402
    RELEASE_ORPHANED_MARKER, REPO_UNUSABLE_MARKER, Instance, InstanceOrigin,
    InstanceStatus, InstanceType,
)
from bot.engine import branch_actions, deploy, resolver, steps  # noqa: E402
from bot.platform.formatting import merge_failed_button_specs  # noqa: E402
from bot.store import history as history_mod  # noqa: E402
from bot.store.chains import ChainsMixin  # noqa: E402

FAILS: list[str] = []


def check(label: str, ok: bool, detail: str = "") -> None:
    print(f"{'PASS' if ok else 'FAIL'}  {label}" + (f"  ({detail})" if detail and not ok else ""))
    if not ok:
        FAILS.append(label)


def make_inst(iid: str, branch: str | None = "claude-bot/t-1") -> Instance:
    return Instance(
        id=iid, name=None, instance_type=InstanceType.TASK, prompt="",
        repo_name="r", repo_path="/nonexistent/r", status=InstanceStatus.COMPLETED,
        mode="build", branch=branch, original_branch="master",
        worktree_path="/nonexistent/wt" if branch else None, origin=InstanceOrigin.DONE,
    )


class Store:
    def __init__(self, *insts: Instance):
        self.insts = list(insts)
        self.pending: dict[str, dict] = {}

    def list_instances(self, all_=False):
        return list(self.insts)

    def update_instance(self, inst, **_):
        pass

    def clear_pending_merge(self, iid):
        self.pending.pop(iid, None)

    def set_pending_merge_failure_kind(self, iid, kind, message=None):
        if iid in self.pending:
            self.pending[iid]["failure_kind"] = kind or ""
            if message is not None:
                self.pending[iid]["message"] = message

    def set_pending_merge(self, iid, **kw):
        self.pending[iid] = kw


class Messenger:
    def __init__(self, fail_send: bool = False):
        self.sent: list[dict] = []
        self.edits: list[str] = []
        self.closed = 0
        self.fail_send = fail_send
        self.edit_answer: bool | None = None  # what the platform says of an edit

    def escape(self, text):
        return text

    async def send_text(self, channel_id, text, buttons=None, **kw):
        if self.fail_send:
            raise RuntimeError("gateway down")
        self.sent.append({"channel": channel_id, "text": text, "buttons": buttons, **kw})
        return "m1"

    async def edit_text(self, channel_id, msg_id, text, buttons=None, **kw):
        self.edits.append(text)
        return self.edit_answer

    async def close_conversation(self, channel_id, **kw):
        self.closed += 1


class Runner:
    def __init__(self, msg: str, kind: str | None = None):
        self.msg = msg
        self._last_merge_failure_kind = {}
        self._last_merge_failure_note = {}
        self.kind = kind

    async def merge_branch(self, inst):
        if self.msg.startswith("Merge failed"):
            if self.kind:
                self._last_merge_failure_kind[inst.id] = self.kind
            return self.msg
        inst.branch = None  # what the real merge does to the instance
        inst.worktree_path = None
        return self.msg


def make_ctx(runner, store, messenger=None):
    tagged: list[bool] = []

    async def on_merged():
        tagged.append(True)

    ctx = SimpleNamespace(
        runner=runner, store=store, messenger=messenger or Messenger(),
        channel_id="c1", on_merged=on_merged,
    )
    return ctx, tagged


def run(coro):
    return asyncio.run(coro)


def patched(fn):
    """Run fn with deploy bookkeeping and history writes stubbed out."""
    deploys: list[str] = []
    cleared: list[str] = []

    async def fake_deploy(messenger, store, inst):
        deploys.append(inst.id)

    saved = (deploy.apply_post_merge_deploy, history_mod.clear_branch,
             history_mod.get_branch_for_instance)
    deploy.apply_post_merge_deploy = fake_deploy
    history_mod.clear_branch = cleared.append
    history_mod.get_branch_for_instance = lambda iid: None
    try:
        fn(deploys, cleared)
    finally:
        (deploy.apply_post_merge_deploy, history_mod.clear_branch,
         history_mod.get_branch_for_instance) = saved


def test_landed_merge_clears_siblings() -> None:
    def body(deploys, cleared):
        inst, sibling = make_inst("t-1"), make_inst("t-0")
        store = Store(inst, sibling)
        store.pending["t-1"] = {"failure_kind": "conflict"}
        ctx, _ = make_ctx(Runner("Merged into master."), store)
        msg = run(steps.merge_and_record(ctx, inst))
        check("a landed merge returns the runner's message", msg == "Merged into master.", msg)
        check("the sibling sharing the branch is cleared by its pre-merge name",
              sibling.branch is None and sibling.worktree_path is None, str(sibling.branch))
        check("history is cleared for that branch", cleared == ["claude-bot/t-1"], str(cleared))
        check("the pending merge is dropped", "t-1" not in store.pending)
        check("deploy bookkeeping runs for a tree that may ship", deploys == ["t-1"], str(deploys))
    patched(body)


def test_blocked_tree_skips_deploy() -> None:
    for marker, label in ((RELEASE_ORPHANED_MARKER, "missing a release"),
                          (REPO_UNUSABLE_MARKER, "left broken")):
        def body(deploys, cleared, marker=marker, label=label):
            inst, sibling = make_inst("t-1"), make_inst("t-0")
            ctx, _ = make_ctx(Runner(f"Merged into master.\n{marker}: x"), Store(inst, sibling))
            msg = run(steps.merge_and_record(ctx, inst))
            check(f"a tree {label} is reported as blocking ship", steps.merge_blocks_ship(msg))
            check(f"a tree {label} gets no deploy bookkeeping", deploys == [], str(deploys))
            check(f"a tree {label} still clears the landed branch", sibling.branch is None)
        patched(body)


def test_failure_refreshes_kind() -> None:
    def body(deploys, cleared):
        inst, sibling = make_inst("t-1"), make_inst("t-0")
        store = Store(inst, sibling)
        store.pending["t-1"] = {"failure_kind": "conflict"}
        ctx, tagged = make_ctx(Runner("Merge failed: diverged", kind="diverged"), store)
        text, msg = run(steps.merge_from_user(ctx, inst))
        check("a failed merge keeps the pending merge", "t-1" in store.pending)
        check("and refreshes its failure kind", store.pending["t-1"]["failure_kind"] == "diverged",
              str(store.pending))
        check("the card carries the banner for this attempt's kind",
              text.startswith("Merge failed: diverged\n\n") and len(text) > len(msg), text)
        check("nothing is cleared, tagged or deployed",
              sibling.branch and not tagged and not deploys and not cleared)
    patched(body)


def test_button_holds_thread_on_blocked_tree() -> None:
    def body(deploys, cleared):
        for marker, expect_closed in (("", 1), (RELEASE_ORPHANED_MARKER, 0)):
            inst = make_inst("t-1")
            messenger = Messenger()
            ctx, tagged = make_ctx(Runner(f"Merged into master.\n{marker}"), Store(inst), messenger)
            saved = branch_actions._strip_post_merge_buttons

            async def no_strip(*a, **kw):
                pass

            branch_actions._strip_post_merge_buttons = no_strip
            try:
                text, msg = run(steps.merge_from_user(ctx, inst))
                run(branch_actions._finish_branch_action(
                    ctx, inst, text, None, keep_open=steps.merge_blocks_ship(msg)))
            finally:
                branch_actions._strip_post_merge_buttons = saved
            what = "a release-missing tree" if marker else "a clean tree"
            check(f"Merge on {what}: thread closed {expect_closed} time(s)",
                  messenger.closed == expect_closed, str(messenger.closed))
            check(f"Merge on {what}: merged tag applied", tagged == [True])
    patched(body)


def test_outcome_is_never_lost() -> None:
    def body(deploys, cleared):
        for source, answer, posted, what in (
            (None, None, 1, "no message to put it on"), ("m0", False, 1, "that message is gone"),
            ("m0", True, 0, "that message is there"), ("m0", None, 0, "a platform that does not say"),
        ):
            inst, messenger = make_inst("t-1"), Messenger()
            messenger.edit_answer = answer
            ctx, _ = make_ctx(Runner("Merge failed: diverged"), Store(inst), messenger)
            text, _ = run(steps.merge_from_user(ctx, inst))
            retry = merge_failed_button_specs(inst.id)
            run(branch_actions._finish_branch_action(ctx, inst, text, source, kept_buttons=retry))
            check(f"Failed merge, {what}: posted {posted} time(s)", len(messenger.sent) == posted, str(messenger.sent))
            check(f"Failed merge, {what}: edited {int(source is not None)} time(s)", len(messenger.edits) == int(source is not None))
            if posted:
                check(f"Failed merge, {what}: with the ways to retry",
                      messenger.sent[0]["buttons"] == retry and "Merge failed: diverged" in messenger.sent[0]["text"])

            inst, messenger = make_inst("t-1", None), Messenger()
            messenger.edit_answer = answer
            ctx, _ = make_ctx(Runner(""), Store(inst), messenger)
            run(branch_actions._finish_resolved_branch(ctx, inst, "Already merged", source))
            check(f"Already merged, {what}: posted {posted} time(s)",
                  [m["text"] for m in messenger.sent] == ["Already merged"] * posted, str(messenger.sent))
    patched(body)


def test_unattended_failure_recorded_when_post_fails() -> None:
    inst = make_inst("t-1")
    store = Store(inst)
    ctx, _ = make_ctx(Runner("Merge failed: x", kind="conflict"), store, Messenger(fail_send=True))
    ctx.runner._last_merge_failure_kind["t-1"] = "conflict"
    run(steps.record_merge_failure(ctx, inst, session_id="s1", channel_id="thread-9"))
    meta = store.pending.get("t-1") or {}
    check("a failed unattended merge is recorded even if the post fails",
          meta.get("channel_id") == "thread-9" and meta.get("session_id") == "s1"
          and meta.get("failure_kind") == "conflict" and meta.get("repo_name") == "r", str(meta))

    messenger = Messenger()
    ctx, _ = make_ctx(ctx.runner, Store(inst), messenger)
    run(steps.record_merge_failure(ctx, inst, session_id="s1", lead="Lead.\n\n", silent=False))
    post = messenger.sent[0] if messenger.sent else {}
    check("the banner posts to the ctx channel with the lead, buttons and ping",
          post.get("channel") == "c1" and post.get("text", "").startswith("Lead.\n\n")
          and post.get("buttons") and post.get("silent") is False, str(post))


def test_finalize_reports_stopped_on_blocked_tree() -> None:
    """E17: both ship-blocking paths are STOPPED, never MERGED or FAILED.

    MERGED is what made the chain log "complete" for a chain that halted
    before deploy and close. FAILED would be as wrong the other way: the
    branch landed, so the conflict banner and its Resolve / Retry buttons
    would offer to redo a merge that already happened.
    """
    def body(deploys, cleared):
        cases = (
            ("", steps.MergeOutcome.MERGED, 1, "a clean tree"),
            (f"\n{RELEASE_ORPHANED_MARKER}: x", steps.MergeOutcome.STOPPED, 0,
             "a tree missing a release"),
            (f"\n{REPO_UNUSABLE_MARKER}: x", steps.MergeOutcome.STOPPED, 0,
             "a broken tree"),
        )
        for suffix, want, want_closed, what in cases:
            deploys.clear()
            inst = make_inst("t-1")
            store = Store(inst)
            store.pending["t-1"] = {"failure_kind": "conflict"}
            messenger = Messenger()
            ctx, tagged = make_ctx(Runner(f"Merged into master.{suffix}"), store, messenger)
            got = run(steps._finalize_merge(ctx, inst, close_silent=True))
            check(f"finalize on {what} returns {want.name}", got is want, str(got))
            check(f"finalize on {what}: thread closed {want_closed} time(s)",
                  messenger.closed == want_closed, str(messenger.closed))
            check(f"finalize on {what}: deploy bookkeeping only when merged",
                  deploys == (["t-1"] if want is steps.MergeOutcome.MERGED else []),
                  str(deploys))
            check(f"finalize on {what}: the landed branch drops its pending merge",
                  "t-1" not in store.pending, str(store.pending))
            check(f"finalize on {what}: merged tag applied", tagged == [True])
            if want is steps.MergeOutcome.STOPPED:
                check(f"finalize on {what}: the warning pings (not silent)",
                      any(m["text"].startswith("\u26d4") and not m.get("silent")
                          for m in messenger.sent), str(messenger.sent))
                # The chain pings about the stop itself, so it asks for the
                # warning quietly: one event, one notification.
                messenger = Messenger()
                inst = make_inst("t-1")
                ctx, _ = make_ctx(Runner(f"Merged into master.{suffix}"), Store(inst), messenger)
                quiet = run(steps._finalize_merge(ctx, inst, stop_silent=True))
                check(f"finalize on {what} with stop_silent: still STOPPED", quiet is want)
                check(f"finalize on {what} with stop_silent: the warning posts silently",
                      any(m["text"].startswith("\u26d4") and m.get("silent") is True
                          for m in messenger.sent), str(messenger.sent))

        inst = make_inst("t-1")
        ctx, tagged = make_ctx(Runner("Merge failed: conflict"), Store(inst))
        got = run(steps._finalize_merge(ctx, inst))
        check("finalize on a failed merge returns FAILED",
              got is steps.MergeOutcome.FAILED, str(got))
        check("a failed merge is not tagged merged", tagged == [])
        check("a branchless target is FAILED, not a crash",
              run(steps._finalize_merge(ctx, make_inst("t-2", branch=None)))
              is steps.MergeOutcome.FAILED)
    patched(body)

    # The stop has to come before the deploy and the close, in that function's
    # own text, or a later edit can reorder it while the behaviour checks above
    # still pass on the fakes.
    src = inspect.getsource(steps._finalize_merge)
    # Every bot close goes through the end card's gate (recap.close_thread).
    close = src.find("await recap.close_thread(")
    for name in ("merge_msg_repo_unusable", "merge_msg_release_orphaned"):
        at = src.find(name)
        check(f"{name} is checked before the thread is closed",
              at != -1 and close != -1 and at < close)
    check("STOPPED is returned on both blocking paths",
          src.count("return MergeOutcome.STOPPED") == 2)


FOLDER = "~/.local/share/claude-bot/moved-aside/r/2026-12-23_101112-t-1"


def test_stray_file_note() -> None:
    """The unattended paths log the runner's message, so the note is all the user sees."""
    names = ", ".join(f"some_long_folder/some_long_name_{i}.md" for i in range(5))
    note = f"5 untracked files could not be put back, the copy is in {FOLDER}: {names}"
    for kind in ("stray_files", "generic_failure"):
        inst = make_inst("t-1")
        store, messenger = Store(inst), Messenger()
        messenger.escape = lambda text: text.replace("_", "\\_")
        ctx, _ = make_ctx(Runner("Merge failed: x"), store, messenger)
        ctx.runner._last_merge_failure_kind["t-1"] = kind
        ctx.runner._last_merge_failure_note["t-1"] = note
        run(steps.record_merge_failure(ctx, inst, session_id="s1", lead="Lead.\n\n"))
        banner = steps.merge_failed_banner(kind)
        check(f"{kind}: the post is lead, escaped note, banner",
              messenger.sent[0]["text"] == f"Lead.\n\n{messenger.escape(note)}\n\n{banner}",
              messenger.sent[0]["text"])
        stored = store.pending["t-1"]
        check(f"{kind}: the stored message is the plain note, then the banner",
              stored["message"] == f"{note}\n\n{banner}", stored["message"])
        prefix = resolver._merge_context_prefix(stored)
        check(f"{kind}: the folder survives the clip in the session's prefix",
              FOLDER in prefix and "\u2026" in prefix, prefix)

    inst = make_inst("t-1")
    store, messenger = Store(inst), Messenger()
    ctx, _ = make_ctx(Runner("Merge failed: x"), store, messenger)
    run(steps.record_merge_failure(ctx, inst, session_id="s1", lead="Lead.\n\n"))
    banner = steps.merge_failed_banner(None)
    check("without a note the post and the stored message are only the banner",
          messenger.sent[0]["text"] == f"Lead.\n\n{banner}"
          and store.pending["t-1"]["message"] == banner)


def test_retry_replaces_old_note() -> None:
    def body(deploys, cleared):
        inst = make_inst("t-1")
        store = Store(inst)
        store.pending["t-1"] = {"failure_kind": "stray_files", "message": "old.md is in the way"}
        ctx, _ = make_ctx(Runner("Merge failed: other", kind="generic_failure"), store)
        text, _msg = run(steps.merge_from_user(ctx, inst))
        check("a failed retry replaces the stored note",
              store.pending["t-1"]["message"] == steps.merge_failed_banner("generic_failure"),
              str(store.pending))
        ctx.runner._last_merge_failure_note["t-1"] = "new.md is in the way"
        text, _msg = run(steps.merge_from_user(ctx, inst))
        check("a retry with its own note stores that one",
              store.pending["t-1"]["message"].startswith("new.md is in the way\n\n"))
        check("the card does not add the note to a message that has it",
              "new.md" not in text, text)
    patched(body)

    # The real store, since the double above only copies its shape.
    real = ChainsMixin()
    real._pending_merges = {}
    real.save = lambda: None
    real.set_pending_merge_failure_kind("t-1", "x", message="m")
    check("the store opens no entry on a retry", real._pending_merges == {})
    real._pending_merges["t-1"] = {"failure_kind": "a", "message": "old"}
    real.set_pending_merge_failure_kind("t-1", "b")
    check("the store keeps the message when none is given",
          real._pending_merges["t-1"] == {"failure_kind": "b", "message": "old"})
    real.set_pending_merge_failure_kind("t-1", "b", message="new")
    check("the store refreshes the message with the kind",
          real._pending_merges["t-1"]["message"] == "new")


def test_sandbox_refusal_drops_old_note() -> None:
    runner = ClaudeRunner()
    inst = make_inst("t-1")
    runner._last_merge_failure_note["t-1"] = "old.md is in the way"
    with mock.patch.object(runner, "_sandbox_merge_block", lambda _i: "Merge failed: sandboxed"):
        msg = run(runner.merge_branch(inst))
    check("a sandbox refusal shows no note from an earlier attempt",
          msg == "Merge failed: sandboxed" and "t-1" not in runner._last_merge_failure_note)


def test_every_path_uses_the_helper() -> None:
    src = inspect.getsource(resolver._on_resolve_merge)
    check("both resolver exits merge through merge_from_user",
          src.count("merge_from_user(") == 2 and "merge_branch(" not in src)
    check("/merge merges through merge_from_user",
          "merge_from_user(" in inspect.getsource(branch_actions.on_merge))
    for mod in ("bot.engine.chain_runner", "bot.discord.fleet", "bot.autonomy"):
        text = Path(sys.modules["bot.engine.steps"].__file__).parents[2].joinpath(
            *mod.split(".")).with_suffix(".py").read_text(encoding="utf-8")
        check(f"{mod} records merge failures through the shared helper",
              "record_merge_failure(" in text and "set_pending_merge(" not in text)


def main() -> int:
    test_landed_merge_clears_siblings()
    test_blocked_tree_skips_deploy()
    test_failure_refreshes_kind()
    test_button_holds_thread_on_blocked_tree()
    test_outcome_is_never_lost()
    test_unattended_failure_recorded_when_post_fails()
    test_finalize_reports_stopped_on_blocked_tree()
    test_stray_file_note()
    test_retry_replaces_old_note()
    test_sandbox_refusal_drops_old_note()
    test_every_path_uses_the_helper()
    print()
    print(f"{len(FAILS)} failure(s)" if FAILS else "All checks passed")
    return 1 if FAILS else 0


if __name__ == "__main__":
    sys.exit(main())
