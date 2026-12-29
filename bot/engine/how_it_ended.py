"""How the work of a spawned child ended, for the one message its parent gets.

The last run of a child that built something is a step like "commit", and its
answer says little about the whole. So this reads what the thread left behind: its
runs, its end card, an open merge, and git. Nothing is written down for it, so
there is no second record that could say something else. The runs it names are kept
from the clean-up by ``StateStore._needed_by_open_work``.
See ``docs/design/spawn-wave-join.md``.
"""

from __future__ import annotations

import asyncio
import logging
import re
import subprocess
from pathlib import Path
from typing import NamedTuple

from bot import config
from bot.claude.types import Instance, InstanceOrigin, InstanceStatus
from bot.engine import recap
from bot.engine.waiting import GitReader
from bot.procutil import run_capture
from bot.store.state import WorkRuns
from bot.textutil import parse_iso_utc

log = logging.getLogger(__name__)

# The steps of a build. A thread whose last run is one of these has an end card that
# is newer, or it stopped there.
_STEPS = frozenset({
    InstanceOrigin.REVIEW_PLAN, InstanceOrigin.APPLY_REVISIONS,
    InstanceOrigin.PLAN_CHECK_APPLY, InstanceOrigin.BUILD, InstanceOrigin.REVIEW_CODE,
    InstanceOrigin.SENSOR_FIX, InstanceOrigin.VERIFY, InstanceOrigin.COMMIT,
    InstanceOrigin.DONE, InstanceOrigin.VERIFY_RELEASE, InstanceOrigin.RELEASE,
})
# Those whose own answer adds nothing once they went well.
_CLOSING = frozenset({
    InstanceOrigin.COMMIT, InstanceOrigin.DONE, InstanceOrigin.VERIFY_RELEASE,
    InstanceOrigin.RELEASE,
})
# No cache: a branch that got its commits a moment ago must not read as empty.
_GIT = GitReader(ttl=0)


class Ending(NamedTuple):
    """What a parent is told of one child, next to its state."""
    how: str = ""      # "merged into master as 1a2b3c4d"
    card: str = ""     # the words of its end card, the headline on the first line
    files: tuple[tuple[str, str], ...] = ()    # what each report is, and its path


async def of_thread(
    store, thread_id: str, session_id: str | None, *, ended: bool,
) -> Ending:
    """Read it for one thread. How it ended is left out while it is still at work."""
    runs = store.work_runs(thread_id, session_id)
    if runs.newest is None:
        return Ending()
    files = _files(runs)
    if not ended:
        return Ending(files=files)
    record = _end_card(store, thread_id, runs)
    how = ["" if record else _stopped_at(runs.newest), await _branch(store, runs)]
    return Ending("; ".join(h for h in how if h), _card_words(record, runs.card), files)


def report_path(run: Instance | None) -> str | None:
    """Absolute path to a run's full report, if it is still there."""
    if run is None or not run.result_file:
        return None
    try:
        path = Path(run.result_file)
        return str(path) if path.exists() else None
    except OSError:
        return None


def _files(runs: WorkRuns) -> tuple[tuple[str, str], ...]:
    last = runs.newest
    if runs.build is None:
        named = [("Full report", last), ("First answer", runs.first)]
    else:
        named = [("Build", runs.build), ("Final check", runs.check),
                 ("First answer", runs.first)]
        if last.origin not in _CLOSING or last.status != InstanceStatus.COMPLETED:
            named.append(("Last run", last))
    # The first name a run gets here is the one it keeps.
    names: dict[str, tuple[str, Instance]] = {}
    for what, run in named:
        if run is not None:
            names.setdefault(run.id, (what, run))
    ordered = sorted(names.values(), key=lambda named_run: named_run[1].created_at or "")
    return tuple((what, path) for what, run in ordered if (path := report_path(run)))


def _end_card(store, thread_id: str, runs: WorkRuns) -> dict | None:
    """The thread's end card, unless a step ran after it."""
    record = store.get_recap(thread_id)
    if not record:
        return None
    step = next((run for run in reversed(runs.turns) if run.origin in _STEPS), None)
    began = parse_iso_utc(step.created_at) if step else None
    if began is not None and (record.get("posted_at") or 0) < began.timestamp():
        return None
    return record


def _card_words(record: dict | None, written_by: Instance | None) -> str:
    if record is None:
        return ""
    lines = [record.get("headline") or ""]
    if written_by is not None and written_by.parent_id == record.get("instance_id"):
        words = recap.parse_recap(written_by.read_result_text())
        if words is not None:
            lines += words.now
            if words.decided:
                lines.append("Decided: " + "; ".join(words.decided))
    if record.get("open_items"):
        lines.append("Still open, for the owner: " + "; ".join(record["open_items"]))
    return "\n".join(line for line in lines if line)


def _stopped_at(last: Instance) -> str:
    done = last.status == InstanceStatus.COMPLETED
    # After a closing step that went well, what became of the branch says it all.
    if last.origin not in _STEPS or (done and last.origin in _CLOSING):
        return ""
    step = last.origin.value.removesuffix("_apply").replace("_", " ")
    return f"stopped {'after' if done else 'at'} {step}"


async def _branch(store, runs: WorkRuns) -> str:
    """What became of its branch, or "" when it never had one."""
    told: list[str] = []
    not_gone: set[str] = set()
    # A merge and a discard by the bot take the name off every run that had it. A name
    # that is left can still be out of date: a session can merge or delete by hand.
    for name, run in reversed({run.branch: run for run in runs.turns if run.branch}.items()):
        there = await asyncio.to_thread(_GIT.branch_exists, run.repo_path, name)
        if there is False:
            continue
        not_gone.add(name)
        told.append(await _open_branch(store, run) if there
                    else f"git could not say what became of its branch {name}")
    built = runs.build or next((run for run in runs.turns if run.original_branch), None)
    if built is not None and built.original_branch and built.branch not in not_gone:
        ids = {run.id for run in runs.turns}
        told.insert(0, await asyncio.to_thread(_gone_branch, built, ids))
    return "; ".join(told)


async def _open_branch(store, run: Instance) -> str:
    """What a branch that git still has is waiting for."""
    name, target = run.branch, run.original_branch or "HEAD"
    # By its name: a failed merge that was put right by hand stays on record.
    if any(failed.get("branch") == name for failed in store.list_pending_merges().values()):
        return f"its merge into {target} failed and waits for the owner"
    if await asyncio.to_thread(_GIT.ahead, run.repo_path, target, name) == 0:
        return f"its branch {name} has nothing that {target} does not have"
    if store.get_scheduled_merge_by_session(run.session_id):
        return f"its branch {name} is merged soon, unless the owner holds it"
    return f"its branch {name} waits for the owner's Merge or Discard"


def _gone_branch(built: Instance, run_ids: set[str]) -> str:
    """What became of the branch of a build that git does not have any more."""
    target = built.original_branch
    merge = _merge_of(built.repo_path, target, run_ids, since=parse_iso_utc(built.created_at))
    if merge is None:
        return f"git could not say whether its branch was merged into {target}"
    if merge:
        return f"merged into {target} as {merge}"
    if built.branch:    # not taken away by the bot: nothing says that it was a discard
        return f"its branch {built.branch} is gone and {target} has no merge commit of it"
    return f"discarded: its branch is gone and {target} has no merge of it"


def _merge_of(repo: str, target: str, run_ids: set[str], *, since) -> str | None:
    """The commit that merged the branch of one of these runs since then.

    "" when there is none, None when git could not say. A branch is called after the
    run that began it, and the bot adds the run it merged on, so either one will do.
    A session that merges by hand writes its own words after the name, or none.
    ``since`` keeps out the merge of an earlier build of the same thread.
    """
    prefix = f"{config.BRANCH_PREFIX}/"
    try:
        found = run_capture(
            ["git", "log", "--first-parent", "--merges", "-n", "500", "-F",
             f"--grep=Merge {prefix}", f"--grep=Merge branch '{prefix}",
             "--format=%h %ct %s", f"refs/heads/{target}", "--"],
            cwd=repo, timeout=10)
    except (OSError, subprocess.SubprocessError) as exc:
        log.warning("Could not look for a merge in %s: %s", repo, exc)
        return None
    if found.returncode != 0:
        return None
    subject = re.compile(
        rf"(?P<sha>\w+) (?P<at>\d+) Merge (?:branch ')?{re.escape(prefix)}(?P<branch>[^\s:']+)"
        r"(?: \(\[(?P<by>[^\]:]+))?")
    for line in found.stdout.splitlines():
        merge = subject.match(line)
        if (merge and {merge["branch"], merge["by"]} & run_ids
                and (since is None or int(merge["at"]) >= int(since.timestamp()))):
            return merge["sha"]
    return ""
