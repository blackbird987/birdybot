"""Git reads the chain needs: which instance owns a branch, what a build changed, the Unreleased block."""

from __future__ import annotations

import asyncio
import logging
import re
import subprocess
from collections.abc import Callable, Collection, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal

from bot.procutil import run_capture
from bot.claude.gitpaths import git_dir_stat, ref_sha
from bot.claude.runner.git_release import _RELEASE_COMMIT_RE
from bot.claude.types import (
    Instance, InstanceOrigin,
    InstanceStatus,
)
from bot.engine import fresh_start
from bot.engine.waiting import _NOT_A_TURN
from bot.textutil import parse_iso_utc

log = logging.getLogger(__name__)


async def _git_head(path: str | None) -> str | None:
    """Return the current git HEAD SHA at *path*, or None if unavailable."""
    if not path or not Path(path).is_dir():
        return None
    return await asyncio.to_thread(ref_sha, path)


def _is_worktree_live(repo_path: str, worktree_path: str) -> bool:
    """Cheap validation that a worktree is registered with git, not just
    a leftover directory.

    git worktree creates ``<repo>/.git/worktrees/<basename>/`` metadata when
    a worktree is registered, and removes that dir when the worktree is
    unregistered (``git worktree remove``).  Checking both the worktree dir
    and that metadata catches the case where the dir survived but git no
    longer recognises it (manual rm, branch force-deleted, ``worktree
    remove`` followed by mkdir, etc.) — preventing the chain-detector from
    handing a dead worktree path to a fresh build spawn.

    Pure stat — no subprocess.
    """
    if not repo_path or not worktree_path:
        return False
    try:
        if not Path(worktree_path).is_dir():
            return False
        basename = Path(worktree_path).name
        gd = git_dir_stat(repo_path)
        if gd is None:
            return False
        return (Path(gd) / "worktrees" / basename).is_dir()
    except OSError:
        return False


def _find_session_branch_instance(
    store, session_id: str | None,
    *, predicate=None, instances=None,
) -> Instance | None:
    """Most recent instance in a session with a live branch + worktree.

    Filters newest-first to instances sharing ``session_id`` whose
    ``branch``/``original_branch``/``worktree_path`` are all set and whose
    worktree is still registered with git (`_is_worktree_live`).  An
    optional predicate narrows further (e.g. require completion, exclude
    running instances).  Shared between the merge-resume path and the
    chain-detector so they can't drift out of sync. ``instances`` is a
    newest-first snapshot to search instead of the store's list.
    """
    if not session_id:
        return None
    pool = store.list_instances(all_=True) if instances is None else instances
    now = fresh_start.current(store)
    for inst in pool:  # newest-first
        if now(inst.session_id) != now(session_id):
            continue
        if not (inst.branch and inst.original_branch and inst.worktree_path):
            continue
        if not _is_worktree_live(inst.repo_path, inst.worktree_path):
            continue
        if predicate is not None and not predicate(inst):
            continue
        return inst
    return None


def ship_candidates(
    store, threads, *, is_active, ahead, instances=None, chained=None,
) -> list[tuple[str, str, Instance, str]]:
    """Threads whose session has built work that is not merged yet.

    ``threads`` is ``(thread_id, session_id, topic)`` triples. A thread
    qualifies when its session has a completed instance with a live branch and
    worktree (``_find_session_branch_instance``) AND that branch has commits
    ahead of its base (``ahead(repo_path, base, branch)``): a branch level with
    its base is unfinished or no-op work. Skipped: sessions with a run in
    flight (``is_active``) and sessions with persisted chain state, since a
    paused chain owns its thread (it merges on resume). One target per branch.

    Synchronous and runs git: call it off the event loop. Shared by fleet
    ship, the "Needs you" list and the own app (``branch_offer``), so "ready to
    merge" means one thing. With ``instances`` and ``chained`` (the sessions
    that have chain state) given, ``store`` is not touched.
    Returns ``(thread_id, session_id, instance, topic)``. That instance says a
    branch is ready, not which one to merge: that is ``acting_instance``.
    """
    if chained is None:
        chained = set((store.get_all_autopilot_chains() or {}).keys())
    pool = list(store.list_instances(all_=True)) if instances is None else instances
    now = fresh_start.current(store)
    by_session: dict[str, list[Instance]] = {}
    for inst in pool:  # keeps newest-first within each session
        if inst.session_id:
            by_session.setdefault(now(inst.session_id), []).append(inst)
    out: list[tuple[str, str, Instance, str]] = []
    seen_branches: set[str] = set()
    for tid, sid, topic in threads:
        if not sid or sid in chained or is_active(sid):
            continue
        inst = _find_session_branch_instance(
            store, sid, instances=by_session.get(sid, ()),
            predicate=lambda i: i.status == InstanceStatus.COMPLETED,
        )
        if inst is None or not inst.branch or inst.branch in seen_branches:
            continue
        if ahead(inst.repo_path, inst.original_branch, inst.branch) <= 0:
            continue
        seen_branches.add(inst.branch)
        out.append((tid, sid, inst, topic))
    return out


@dataclass(frozen=True, slots=True)
class BranchOffer:
    """A branch that can be merged or discarded, and the instance to do it on."""
    inst: Any
    busy: bool    # a merge or discard of this branch is going on


def _is_on(inst: Any, repo: str | None, branch: str) -> bool:
    return inst.branch == branch and (inst.repo_name or None) == (repo or None)


def is_branch_worked_on(
    instances: Sequence[Any], running: Collection[str], repo: str | None, branch: str,
) -> bool:
    """Whether a run that is going on may change this branch.

    Asked by branch and not by session: the merge resolver edits the build's
    worktree from a session of its own. Helpers copy the branch and never
    write to it, so they do not count.
    """
    return any(i.id in running and _is_on(i, repo, branch) and i.origin not in _NOT_A_TURN
               for i in instances)


def acting_instance(
    instances: Sequence[Any], *, session_id: str | None, repo: str | None, branch: str,
    pending: Collection[str], card_instance: str | None,
) -> Any | None:
    """The instance a merge or discard of this branch has to name.

    Not simply the newest one with the branch: the turn that writes the end
    card copies it, finishes after the build and owns nothing. The card, a
    pending merge and the resolver all go by the build's id, so acting on
    another one would lose the outcome and its retry buttons. In this order,
    and only while that instance still has exactly this branch:

    1. the one with a pending merge (``pending``, ids),
    2. the one the thread's end card names (``recap.card_instance_id``),
    3. the newest completed turn of the session that is not a helper.

    ``instances`` is newest first. Pure: the loop asks it of the store's
    instances, the app's server of its own copies.
    """
    on_it = [i for i in instances if _is_on(i, repo, branch)]
    return (
        next((i for i in on_it if i.id in pending), None)
        or next((i for i in on_it if i.id == card_instance), None)
        or next((i for i in on_it if i.session_id == session_id
                 and i.status == InstanceStatus.COMPLETED and i.origin not in _NOT_A_TURN), None)
    )


def branch_offer(
    session_id: str | None, *, instances: Sequence[Any], chained: Collection[str],
    running: Collection[str], pending: Collection[str], card_instance: str | None,
    in_flight: Collection[tuple[str, str]], ahead: Callable[[str, str, str], int],
) -> BranchOffer | None:
    """The branch the thread of this session can merge or discard right now.

    One rule for the own app, asked twice: by its server to show the buttons
    and by its inbox when one is tapped. ``running`` holds the ids the runner
    tracks and ``in_flight`` is ``branch_actions.branches_in_flight()``.
    """
    # A chain is held as ``chain:<the run it began with>``, also between steps.
    running = {id_.removeprefix("chain:") for id_ in running}
    active = {i.session_id for i in instances if i.id in running}
    found = ship_candidates(
        None, [("", session_id, "")], is_active=active.__contains__, ahead=ahead,
        instances=instances, chained=chained,
    )
    if not found:
        return None
    ready = found[0][2]
    if is_branch_worked_on(instances, running, ready.repo_name, ready.branch):
        return None
    inst = acting_instance(
        instances, session_id=session_id, repo=ready.repo_name, branch=ready.branch,
        pending=pending, card_instance=card_instance,
    )
    if inst is None:
        return None
    return BranchOffer(inst, (ready.repo_name or "", ready.branch) in in_flight)


def unmerged_branch(session_id: str | None, instances: Sequence[Any], ahead: Callable[..., int | None]) -> Any | None:
    """The run that holds work of this session that is not merged, whether or not it
    may be merged now: a paused chain or a run at work owns its branch, and what it
    built is still not in. Raises when git cannot say it. Runs git, like the two above."""
    def known(*where: str) -> int:
        count = ahead(*where)
        if count is None:
            raise OSError("git did not say what is on the branch")
        return count

    found = ship_candidates(None, [("", session_id, "")], is_active=lambda _sid: False, ahead=known,
                            instances=instances, chained=())
    return found[0][2] if found else None


def _find_mergeable_instance(store, session_id: str | None) -> Instance | None:
    """Find a completed done instance with a branch, for merge-step resume."""
    return (
        _find_session_branch_instance(
            store, session_id,
            predicate=lambda i: (
                i.origin == InstanceOrigin.DONE
                and i.status == InstanceStatus.COMPLETED
            ),
        )
        or _find_session_branch_instance(store, session_id)
    )


def _find_half_merged_instance(store, session_id: str | None) -> Instance | None:
    """The session's newest run that still names a branch, worktree or not.

    For a merge step that a restart cut off: the merge deletes the worktree
    before the state is saved, so ``_find_mergeable_instance``, which wants a
    live one, finds nothing exactly when the merge has landed. The merge itself
    tells a landed branch from a lost one (``MergeMixin._landed_merge``).
    """
    if not session_id:
        return None
    now = fresh_start.current(store)
    return next((i for i in store.list_instances(all_=True)
                 if now(i.session_id) == now(session_id) and i.branch and i.original_branch
                 and i.repo_path), None)


def _find_recoverable_session_predecessor(
    store, session_id: str | None, repo_path: str | None,
) -> Instance | None:
    """Most recent session-mate instance whose branch+worktree dir survive
    but whose git worktree metadata is gone — a candidate for inline
    re-register before a Build click decides to fresh-master.

    Mirrors ``_find_session_branch_instance`` but inverts the live-worktree
    filter: we want the case where ``_is_worktree_live`` returns False
    specifically because of missing ``.git/worktrees/<name>/`` metadata,
    not because the worktree dir itself is gone (that's truly orphaned).
    Skip instances already flagged ``manual_recovery_needed`` — they were
    parked on a previous pass and the user hasn't intervened yet.
    """
    if not session_id or not repo_path:
        return None
    now = fresh_start.current(store)
    for inst in store.list_instances(all_=True):  # newest-first
        if now(inst.session_id) != now(session_id):
            continue
        if inst.repo_path != repo_path:
            continue
        if inst.manual_recovery_needed:
            continue
        if not (inst.branch and inst.original_branch and inst.worktree_path):
            continue
        if _is_worktree_live(inst.repo_path, inst.worktree_path):
            continue
        # Working dir present but git metadata missing → recoverable
        wt_dir = Path(inst.worktree_path)
        if not wt_dir.is_dir():
            continue
        _gd = git_dir_stat(inst.repo_path)
        meta_dir = (
            Path(_gd) / "worktrees" / wt_dir.name if _gd
            else Path(inst.repo_path) / ".git" / "worktrees" / wt_dir.name
        )
        if meta_dir.is_dir():
            continue
        return inst
    return None


def _find_prior_build_for_chain(
    store, session_id: str | None, repo_path: str | None,
    runner=None,
) -> Instance | None:
    """Most recent COMPLETED build in this session+repo to chain a new
    build on top of.

    Returns None if there is no prior unmerged work, or if the only
    candidate is still running (status != COMPLETED, or the runner still
    has it as an active subprocess).  Callers fall back to a fresh
    branch-from-master spawn in that case.

    The status + active-subprocess gate is critical: ``inst.branch`` is
    set the moment a build instance is created, before its subprocess
    starts.  Without this filter, two rapid Build clicks would both
    chain the second click onto the still-running first build and
    write the same worktree directory simultaneously.
    """
    if not repo_path:
        return None
    active_ids = (
        set(runner.active_ids) if runner is not None else set()
    )

    def is_chainable(inst: Instance) -> bool:
        if inst.repo_path != repo_path:
            return False
        if inst.status != InstanceStatus.COMPLETED:
            return False
        if inst.id in active_ids:
            return False
        return True

    return _find_session_branch_instance(
        store, session_id, predicate=is_chainable,
    )


def _find_cut_off_build(
    store, session_id: str | None, repo_path: str | None, runner=None,
    *, run_id: str | None = None,
) -> tuple[Instance | None, bool]:
    """The build of this session that was cut off, and if it can go on.

    ``(run, True)``: its branch and worktree are still there, to go on in.
    ``(run, False)``: it had a worktree, and that is gone. ``(None, False)``: there
    is none, or it never got as far as a worktree, so nothing was left behind.

    Only the newest build of the session counts: an older one that was cut off
    has been followed up since. *run_id* names the run a resumed chain is about,
    whose session can have changed while it ran. That one counts whatever ended
    it: a usage limit leaves no mark of a restart, and without this the step
    would start a second branch. A build that is still running does not count
    (two builds never write one worktree at the same time).
    """
    named = store.get_instance(run_id) if run_id else None
    run = named
    if run is None or run.origin != InstanceOrigin.BUILD or run.repo_path != repo_path:
        named, run = None, _newest_build(store, session_id, repo_path)
    if run is None or not run.worktree_path:
        return None, False
    stopped_by_limit = run is named and not run.cut_off
    if not stopped_by_limit and run.cut_off not in ("waiting", "stopped"):
        return None, False
    if runner is not None and run.id in set(runner.active_ids):
        return None, False
    live = _find_session_branch_instance(store, run.session_id, instances=[run])
    return run, live is not None


def _newest_build(store, session_id: str | None, repo_path: str | None) -> Instance | None:
    if not session_id or not repo_path:
        return None
    now = fresh_start.current(store)
    return next((
        i for i in store.list_instances(all_=True)  # newest first
        if now(i.session_id) == now(session_id) and i.repo_path == repo_path
        and i.origin == InstanceOrigin.BUILD
    ), None)


async def _branch_point(inst: Instance) -> str | None:
    """Where this build's branch left the main branch. None when git can't say.

    What a build that goes on is measured from, so commits made before the cut
    count and a build that did nothing at all is still caught.
    """
    if not (inst.worktree_path and inst.original_branch):
        return None
    try:
        return await asyncio.to_thread(
            _git_line, inst.worktree_path, "merge-base", "HEAD", inst.original_branch)
    except (OSError, subprocess.SubprocessError, ValueError):
        log.warning("Could not read where %s left %s", inst.branch, inst.original_branch,
                    exc_info=True)
        return None


@dataclass(frozen=True)
class CutOffRelease:
    """What git says about a release step that a restart cut off.

    ``tagged``    the release commit and its tag are both there: it is done.
    ``untagged``  a release commit without its tag.
    ``dirty``     no release commit, and files that were changed but not committed.
    ``clean``     nothing happened yet: the step can run again.
    ``unknown``   git could not answer.
    """
    state: Literal["tagged", "untagged", "dirty", "clean", "unknown"]
    version: str = ""
    commit: str = ""


# A release step makes one or a few commits. More than this since it began is
# not a release step.
_CUT_OFF_LOG_DEPTH = 50


def _git_line(path: str, *args: str) -> str:
    """One answer from git. Raises when git does not give it."""
    r = run_capture(["git", *args], cwd=path, timeout=20, encoding="utf-8", errors="replace")
    if r.returncode != 0:
        raise ValueError(f"git {args[0]} failed: {(r.stderr or '').strip()[:200]}")
    return (r.stdout or "").strip()


def read_cut_off_release(inst: Instance) -> CutOffRelease:
    """Did the cut-off release step *inst* get to its commit, and is it tagged?

    Read in the branch's own worktree, or in the repo for a ``/release`` on the
    main branch. Commits that are on the main branch already are not this step's.
    Blocking: call it in a thread.
    """
    path = inst.worktree_path if inst.branch else inst.repo_path
    began = parse_iso_utc(inst.created_at)
    if not path or began is None or not Path(path).is_dir():
        return CutOffRelease("unknown")
    others = [f"^{inst.original_branch}"] if inst.branch and inst.original_branch else []
    try:
        listed = _git_line(
            path, "log", "--first-parent", f"-n{_CUT_OFF_LOG_DEPTH}",
            "--format=%H%x00%ct%x00%s", "HEAD", *others, "--")
        for line in listed.splitlines():
            commit, when, subject = line.split("\x00", 2)
            match = _RELEASE_COMMIT_RE.match(subject)
            # Git keeps whole seconds.
            if not match or int(when) < int(began.timestamp()):
                continue
            version = match.group(1)
            tagged = _git_line(path, "for-each-ref", "--format=%(objectname) %(*objectname)",
                               f"refs/tags/{version}")
            return CutOffRelease("tagged" if commit in tagged.split() else "untagged",
                                 version, commit)
        dirty = bool(_git_line(path, "status", "--porcelain"))
    except (OSError, subprocess.SubprocessError, ValueError):
        log.warning("Could not read what the cut-off release %s left behind", inst.id,
                    exc_info=True)
        return CutOffRelease("unknown")
    return CutOffRelease("dirty" if dirty else "clean")


_DIFF_PAYLOAD_CAP = 20 * 1024  # 20KB before truncation

# Anchored regex: ## [Unreleased] header, capture until next ## header or EOF.
_UNRELEASED_RE = re.compile(
    r'^##\s*\[Unreleased\]\s*$\n(.*?)(?=^##\s|\Z)',
    re.DOTALL | re.MULTILINE,
)


# Sync twin of _git_head; a module attribute so the chain harness can patch it.
_git_head_sha = ref_sha


def _git_log_messages(repo_path: str, entry_sha: str) -> str:
    """Concatenated commit messages from entry_sha..HEAD (newest first)."""
    try:
        r = run_capture(["git", "log", f"{entry_sha}..HEAD", "--format=%B%x00"],
            cwd=repo_path, timeout=10, encoding='utf-8', errors='replace',
        )
        if r.returncode != 0:
            return ""
        # Split on NUL, strip empties
        parts = [p.strip() for p in (r.stdout or "").split("\x00") if p.strip()]
        return "\n\n---\n\n".join(parts)
    except Exception:
        log.warning("git log failed in %s", repo_path, exc_info=True)
        return ""


def _git_diff_stat(repo_path: str, entry_sha: str) -> str:
    try:
        r = run_capture(["git", "diff", "--stat", f"{entry_sha}..HEAD"],
            cwd=repo_path, timeout=10, encoding='utf-8', errors='replace',
        )
        return (r.stdout or "") if r.returncode == 0 else ""
    except Exception:
        return ""


def _git_diff_payload(repo_path: str, entry_sha: str) -> tuple[str, bool, list[str]]:
    """Return (diff_text, truncated, file_list).

    Truncation is at _DIFF_PAYLOAD_CAP bytes; file_list is the full
    `git diff --name-only` so a downstream pass can re-fetch any file
    that fell outside the window.
    """
    try:
        r = run_capture(["git", "diff", f"{entry_sha}..HEAD"],
            cwd=repo_path, timeout=15, encoding='utf-8', errors='replace',
        )
        diff = (r.stdout or "") if r.returncode == 0 else ""
    except Exception:
        diff = ""

    truncated = False
    if len(diff) > _DIFF_PAYLOAD_CAP:
        diff = diff[:_DIFF_PAYLOAD_CAP] + "\n[TRUNCATED]"
        truncated = True

    files: list[str] = []
    try:
        rf = run_capture(["git", "diff", "--name-only", f"{entry_sha}..HEAD"],
            cwd=repo_path, timeout=10, encoding='utf-8', errors='replace',
        )
        if rf.returncode == 0:
            files = [ln.strip() for ln in (rf.stdout or "").splitlines() if ln.strip()]
    except Exception:
        pass

    return diff, truncated, files


def _read_unreleased_block(repo_path: str) -> str | None:
    """Return the raw text of the ## [Unreleased] block, or None if missing/malformed."""
    cl = Path(repo_path) / "CHANGELOG.md"
    if not cl.exists():
        return None
    try:
        text = cl.read_text(encoding="utf-8")
    except Exception:
        return None
    # Normalize \r\n / \r so the multiline regex anchors work consistently
    # regardless of how the file was committed.
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    m = _UNRELEASED_RE.search(text)
    if not m:
        return None
    body = m.group(1).strip()
    if not body:
        return None
    return body


def _resolve_chain_repo_path(*candidates: Instance | None) -> str | None:
    """Pick the right cwd for git operations during a chain step.

    Walks candidates in order and prefers each one's worktree (where the
    chain is committing) over its bare repo path. Returns the first
    existing directory.
    """
    for cand in candidates:
        if not cand:
            continue
        if cand.worktree_path and Path(cand.worktree_path).is_dir():
            return cand.worktree_path
        if cand.repo_path and Path(cand.repo_path).is_dir():
            return cand.repo_path
    return None
