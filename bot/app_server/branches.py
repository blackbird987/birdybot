"""Git reads for the app: the waiting list's, plus the branches of a project."""

from __future__ import annotations

import re

from bot import config
from bot.engine import waiting

MERGES_SHOWN = 50
# "Merge claude-bot/t-1 ([t-2])" or "([t-2:name])", as git_merge.py writes it.
# A merge the other way round, into a branch, starts with something else.
_MERGE = re.compile(
    rf"Merge (?P<branch>{re.escape(config.BRANCH_PREFIX)}/\S+) \(\[(?P<by>[^\]:]+)(?::[^\]]*)?\]\)")


class Git(waiting.GitReader):
    """Shares the cache of the dashboard's reader, and can be stopped.

    A list that is being made when the bot shuts down asks git one question
    after the other. After ``stop`` every question is "cannot say".
    """

    def __init__(self) -> None:
        super().__init__()
        self._stopped = False

    def stop(self) -> None:
        self._stopped = True

    def _rc(self, repo_path: str, *args: str) -> tuple[int, str] | None:
        return None if self._stopped else waiting._GIT._rc(repo_path, *args)

    def _lines(self, repo_path: str, *args: str) -> list[list[str]]:
        got = self._rc(repo_path, *args)
        if got is None or got[0] != 0:
            return []
        return [line.split("\t", 1) for line in got[1].splitlines() if "\t" in line]

    def heads(self, repo_path: str) -> dict[str, float]:
        """The bot's own branches that exist, and the time of their last commit."""
        return {name: float(at) for at, name in self._lines(
            repo_path, "for-each-ref", "--format=%(committerdate:unix)%09%(refname:short)",
            f"refs/heads/{config.BRANCH_PREFIX}/")}

    def merges(self, repo_path: str) -> list[tuple[str, str, float]]:
        """``(branch, id of the run that merged it, when)``, newest first."""
        found = []
        for at, subject in self._lines(
            repo_path, "log", f"-n{MERGES_SHOWN}", "--merges", "--format=%ct%x09%s",
            f"--grep=^Merge {config.BRANCH_PREFIX}/", "HEAD",
        ):
            match = _MERGE.fullmatch(subject.strip())
            if match:
                found.append((match["branch"], match["by"], float(at)))
        return found
