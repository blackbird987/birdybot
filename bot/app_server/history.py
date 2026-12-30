"""The runs in history.jsonl, kept in memory and read again only where it grew.

The file is append-only, except when a branch is merged: then the whole file is
written again under the same name. So the new tail alone is read while the file
is the same one, and everything is read again when it is not. "The same one" is
its inode, plus the bytes right before the place reading stopped: an inode
number can be given out again.

One worker at a time calls this. Nothing here goes out as it is: the text in an
entry is raw, and ``model`` redacts what it shows.
"""

from __future__ import annotations

import json
import os
from dataclasses import dataclass, field
from pathlib import Path

from bot.claude.types import InstanceOrigin
from bot.engine.waiting import _NOT_A_TURN, _epoch

_MARK_BYTES = 256
_RECENT = 16
_SKIPPED = frozenset(o.value if isinstance(o, InstanceOrigin) else str(o) for o in _NOT_A_TURN)


@dataclass(frozen=True, slots=True)
class PastRun:
    """The newest turn on record in one thread."""
    instance_id: str
    status: str        # completed or failed: a killed run is never written
    finished_at: float
    summary: str       # raw


@dataclass
class History:
    newest: dict[str, PastRun] = field(default_factory=dict)      # thread -> its last turn
    # The end of the last run of any kind: a summary of the thread counts too.
    last_at: dict[str, float] = field(default_factory=dict)
    thread_of: dict[str, str] = field(default_factory=dict)       # instance -> thread
    # (repo, branch) -> thread, for branches that are not merged or thrown away.
    branches: dict[tuple[str, str], str] = field(default_factory=dict)
    # The last few of each thread, and whether each was a turn. A check that found
    # nothing new takes its earlier tries back, which are in the file by then.
    _recent: dict[str, list[tuple[PastRun, bool]]] = field(default_factory=dict)

    def add(self, entry: dict) -> None:
        thread, instance = str(entry.get("thread_id") or ""), str(entry.get("id") or "")
        if not thread:
            return
        if instance:
            self.thread_of[instance] = thread
        if entry.get("branch") and entry.get("repo"):
            self.branches[str(entry["repo"]), str(entry["branch"])] = thread
        at = _epoch(entry.get("finished")) or _epoch(entry.get("started"))
        if at is None:
            return
        if entry.get("nothing_new"):
            self._take_back(thread, entry.get("runs"))
            return
        run = PastRun(instance, str(entry.get("status") or ""), at, str(entry.get("summary") or ""))
        recent = self._recent.setdefault(thread, [])
        recent.append((run, entry.get("origin") not in _SKIPPED))
        del recent[:-_RECENT]
        self._count(thread, *recent[-1])

    def _count(self, thread: str, run: PastRun, is_turn: bool) -> None:
        self.last_at[thread] = max(run.finished_at, self.last_at.get(thread, 0.0))
        known = self.newest.get(thread)
        if is_turn and (known is None or known.finished_at <= run.finished_at):
            self.newest[thread] = run

    def _take_back(self, thread: str, runs: object) -> None:
        recent = self._recent.get(thread, [])
        left = [r for r in recent if r[0].instance_id not in (runs if isinstance(runs, list) else ())]
        if len(left) == len(recent):
            return
        self._recent[thread] = left
        self.last_at.pop(thread, None)
        self.newest.pop(thread, None)
        for run, is_turn in left:
            self._count(thread, run, is_turn)


class HistoryReader:
    def __init__(self, path: Path) -> None:
        self._path = path
        self._data = History()
        self._inode: int | None = None
        self._offset = 0
        self._mark = b""       # the bytes right before the offset
        self.full_reads = 0    # for the harness

    def read(self) -> History:
        """What the file says now. The same object every time it only grew.

        Raises ``OSError`` when the file is there and cannot be read.
        """
        try:
            file = open(self._path, "rb")
        except FileNotFoundError:
            self._forget()
            return self._data
        with file:
            stat = os.fstat(file.fileno())
            if not self._is_same(file, stat):
                self._forget()
                self._inode = stat.st_ino
                self.full_reads += 1
            file.seek(self._offset)
            new = file.read()
        # A line that is still being written is for the next time.
        end = new.rfind(b"\n") + 1
        if end:
            self._offset += end
            self._mark = (self._mark + new[:end])[-_MARK_BYTES:]
            for line in new[:end].splitlines():
                self._add(line)
        return self._data

    def _is_same(self, file, stat: os.stat_result) -> bool:  # noqa: ANN001
        if self._inode != stat.st_ino or stat.st_size < self._offset:
            return False
        file.seek(self._offset - len(self._mark))
        return file.read(len(self._mark)) == self._mark

    def _forget(self) -> None:
        self._data, self._inode, self._offset, self._mark = History(), None, 0, b""

    def _add(self, line: bytes) -> None:
        try:
            entry = json.loads(line)
        except ValueError:
            return
        if isinstance(entry, dict):
            self._data.add(entry)
