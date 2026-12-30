"""What a session is told about master: `_build_master_context_block`.

It is there so that a session which slept or was compacted does not build again what
has landed since. The chain tests leave it out (scripts/_cut_off_world.py), because
it starts git several times for every run, so what it says is checked here.

    python scripts/test_master_news.py
"""

from __future__ import annotations

import _bootstrap  # noqa: F401  -- relaunches under .venv if deps are missing

import subprocess
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from bot.claude.runner import ClaudeRunner  # noqa: E402
from bot.claude.types import Instance, InstanceStatus, InstanceType  # noqa: E402

BRANCH = "claude-bot/t-1"
_failures: list[str] = []


def check(label: str, cond: bool, detail: object = "") -> None:
    print(f"  {'ok:  ' if cond else 'FAIL:'} {label}" + (f"\n{detail}" if not cond else ""))
    if not cond:
        _failures.append(label)


def session(repo: Path | str, **more) -> Instance:
    return Instance(
        id="t-1", name=None, instance_type=InstanceType.TASK, prompt="x", repo_name="r",
        repo_path=str(repo), status=InstanceStatus.RUNNING, original_branch="master", **more,
    )


news = ClaudeRunner._build_master_context_block

with tempfile.TemporaryDirectory(prefix="master-news-") as tmp:
    repo = Path(tmp) / "proj"
    repo.mkdir()

    def git(*args: str) -> str:
        return subprocess.run(["git", *args], cwd=repo, check=True, capture_output=True, text=True).stdout.strip()

    def commit(name: str, message: str) -> None:
        (repo / name).write_text(message)
        git("add", "-A")
        git("commit", "-q", "-m", message)

    check("nothing about a folder that is gone", news(session(Path(tmp) / "gone")) == "")
    git("init", "-q", "-b", "master")
    git("config", "user.email", "test@example.com")
    git("config", "user.name", "Test")
    check("nor about a repo without a commit", news(session(repo)) == "")

    commit("a", "First")
    one, start = session(repo), git("rev-parse", "HEAD")
    said = news(one)
    check("the last commits, and nothing new yet",
          "Last 10 commits on `master`" in said and "First" in said and "No new commits on `master`" in said, said)
    check("where master stood is kept", one.master_baseline_head == start, one.master_baseline_head)

    commit("b", "Landed later")
    since = news(one).partition("Commits merged onto `master` since")[2]
    check("what landed since is named, what was there is not",
          "Landed later" in since and "First" not in since, since)
    check("and still counted from the start", one.master_baseline_head == start)

    git("branch", BRANCH)
    built = session(repo, branch=BRANCH)
    check("a fresh branch is no reason to warn", "WARNING" not in news(built))
    git("checkout", "-q", BRANCH)
    commit("c", "Built")
    said = news(built)
    check("a branch with work shows its files", f"`{BRANCH}` vs `master`:" in said and "1 file changed" in said, said)
    git("reset", "-q", "--hard", "master")
    git("commit", "-q", "--allow-empty", "-m", "Shipped another way")
    check("one that differs in nothing may have landed already", "WARNING" in news(built))

print(f"\n{len(_failures)} FAILED: {_failures}" if _failures else "\nAll passed")
sys.exit(1 if _failures else 0)
