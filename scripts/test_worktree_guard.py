"""Tests for the worktree guard hook (bot/claude/hooks/worktree_guard.py).

Runs the hook as a real subprocess, the way Claude Code does: exit 0 lets a
command through, exit 2 refuses it. Reading the main repo with ``git -C`` is
allowed, anything that could change it is not.

Run: python scripts/test_worktree_guard.py
"""

from __future__ import annotations

import _bootstrap  # noqa: F401  -- relaunches under .venv if deps are missing

import json
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

HOOK = Path(__file__).resolve().parent.parent / "bot" / "claude" / "hooks" / "worktree_guard.py"
REPO = "/srv/proj"
WT = "/srv/proj/.worktrees/t-1"

ALLOWED = [
    f"git -C {REPO} log --oneline -5",
    f'git -C "{REPO}" show HEAD:README.md',
    f"git -C {REPO} status --short",
    f"git -C {REPO} diff HEAD~1 -- a.py | head -20",
    f"git -C {REPO} rev-parse HEAD 2>/dev/null",
    f"git -C {REPO} rev-parse HEAD 2>&1",
    f"git -C {REPO} rev-list --count HEAD",
    f"git -C {REPO} merge-base HEAD master",
    f"git -C {REPO} ls-files; git -C {REPO} ls-tree HEAD",
    f"git -C {REPO} cat-file -p HEAD",
    f"git -C {REPO} describe --tags",
    f"git -C {REPO} blame a.py",
    f"git -C {REPO} grep -n 'a; b && c' -- '*.py'",
    f"git -C {REPO} for-each-ref --format='%(refname)' refs/heads",
    f"git -C {REPO} branch",
    f"git -C {REPO} branch --list 'claude-bot/*'",
    f"git -C {REPO} branch --show-current",
    f"git -C {REPO} branch --contains abc123",
    f"git -C {REPO} branch -v",
    f"git -C {REPO} worktree list --porcelain",
    f"git -C {REPO} --no-pager log -1",
    f'echo "$(git -C {REPO} log -1 --format="%h")"',
    f"base=$(git -C {REPO} rev-parse HEAD) && git diff $base",
    f"git -C {REPO} log \\\n  --oneline -3",
    f"git -C {REPO} log -3 > /tmp/log.txt",
    f"git -C {REPO}/sub log -1",
    # Not against the main repo at all.
    f"git -C {WT} commit -m x",
    "git -C /srv/other push",
    "git commit -m x",
]

REFUSED = [
    f"git -C {REPO} commit -m x",
    f"git -C {REPO} checkout master",
    f"git -C {REPO} reset --hard",
    f"git -C {REPO} stash",
    f"git -C {REPO} fetch",
    f"git -C {REPO} config user.name x",
    f"git -C {REPO} reflog expire --all",
    f"git -C {REPO}",
    f"git -C {REPO} $CMD",
    # A read chained with a write, both ways round and nested.
    f"git -C {REPO} log -1 && git -C {REPO} commit -m x",
    f"git -C {REPO} commit -m x; git -C {REPO} log -1",
    f"git -C {REPO} log $(git -C {REPO} stash)",
    f"git -C {REPO} status\ngit -C {REPO} clean -fd",
    # Options before the subcommand, and the ones that write or run something.
    f"git -C {REPO} -c alias.log='!rm x' log",
    f"git -C {REPO} -C ../proj log",
    f"git -C {REPO} diff --output={REPO}/a.patch",
    f"git -C {REPO} log -p --output a.patch",
    f"git -C {REPO} log -p --outp=a.patch",
    f"git -C {REPO} grep -Ovim foo",
    f"git -C {REPO} grep -nOvim foo",
    f"git -C {REPO} grep --open-files-in-pager=vim foo",
    f"git -C {REPO} show HEAD:a.py > {REPO}/a.py",
    f'git -C {REPO} show HEAD:a.py >>"{REPO}/a.py"',
    # branch and worktree read only in these forms.
    f"git -C {REPO} branch new",
    f"git -C {REPO} branch -v new",
    f"git -C {REPO} branch -D old",
    f"git -C {REPO} branch --list -D old",
    f"git -C {REPO} branch -m old new",
    f"git -C {REPO} worktree add ../x",
    f"git -C {REPO} worktree remove x",
    f"git -C {REPO} worktree prune",
    f"git -C {REPO} worktree",
    # Inside a string it cannot be read, so it stays refused.
    f'bash -c "git -C {REPO} log -1"',
    # The other rules are as they were.
    f"git --git-dir={REPO}/.git log",
    f"git --work-tree={REPO} status",
    f"rm -rf {REPO}",
    f"git -C {REPO} log -1; rm -r {REPO}/bot",
    f"git worktree remove {WT}",
]


def run(command: str) -> tuple[int, str]:
    proc = subprocess.run(
        [sys.executable, str(HOOK), WT, REPO],
        input=json.dumps({"tool_name": "Bash", "tool_input": {"command": command}}),
        capture_output=True, text=True, timeout=30,
    )
    return proc.returncode, proc.stderr


def main() -> int:
    failed = 0
    with ThreadPoolExecutor(4) as pool:
        results = list(pool.map(run, ALLOWED + REFUSED))
    for i, command in enumerate(ALLOWED + REFUSED):
        want = 0 if i < len(ALLOWED) else 2
        code, err = results[i]
        ok = code == want and bool(err) == (want == 2)
        failed += not ok
        print(f"  {'ok' if ok else 'FAIL'}: {'allows' if want == 0 else 'refuses'} {command!r}"
              + ("" if ok else f" (exit {code}: {err[:200]})"))
    code, err = run(REFUSED[0])
    if "Reading it with `git -C` is fine" not in err:
        failed += 1
        print("  FAIL: the refusal says what is allowed")
    print(f"\n{'FAILED ' + str(failed) if failed else 'All passed'}")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
