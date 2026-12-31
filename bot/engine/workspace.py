"""The folders the owner can make a project of from the own app.

One function makes the list, and it is made again at the tap: the app sends back the
id of a folder it was shown and never a path. That id holds what the folder is on the
disk, so one that was swapped for another or for a link in between is not found.

One level below the folders the projects are in (``WORKSPACE_ROOTS``, or the parents of
the registered projects). Never a link, a hidden folder, or the bot's own data.
"""

from __future__ import annotations

import asyncio
import hashlib
import logging
import os
import stat
import threading
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import TypeVar

from bot import config

log = logging.getLogger(__name__)

T = TypeVar("T")

LOOK_SECS = 5.0
_AT_ONCE = 3


class TooSlow(Exception):
    """A disk that does not answer."""


@dataclass(frozen=True)
class Root:
    id: str
    name: str
    path: Path


@dataclass(frozen=True)
class Folder:
    id: str
    name: str
    path: Path
    root: Root
    project: str | None      # the one it is already
    changed: float


@dataclass(frozen=True)
class Workspace:
    roots: tuple[Root, ...] = ()
    folders: tuple[Folder, ...] = ()      # newest first


def roots_of(repos: dict[str, str]) -> list[str]:
    """Get workspace roots from config or infer from registered repos."""
    configured = getattr(config, "WORKSPACE_ROOTS", "")
    if configured:
        return [r.strip() for r in configured.split(",") if r.strip()]
    return sorted({str(Path(p).parent) for p in repos.values()})


async def look(repos: dict[str, str]) -> Workspace:
    """What can be picked now. Raises ``TooSlow``."""
    named = bool(getattr(config, "WORKSPACE_ROOTS", ""))
    return await _aside(lambda: _look(repos, roots_of(repos), named))


# --- off the loop ---

_under_way = 0


async def _aside(work: Callable[[], T]) -> T:
    """In a thread of its own that nothing waits for: a disk that hangs must hold up
    neither the bot's other work nor its stop."""
    global _under_way
    if _under_way >= _AT_ONCE:
        raise TooSlow
    loop = asyncio.get_running_loop()
    answer: asyncio.Future = loop.create_future()

    def settle(result: T | None, problem: BaseException | None) -> None:
        global _under_way
        _under_way -= 1
        if answer.done():
            return
        if problem is not None:
            answer.set_exception(problem)
        else:
            answer.set_result(result)

    def run() -> None:
        result, problem = None, None
        try:
            result = work()
        except BaseException as exc:  # it is the caller's
            problem = exc
        try:
            loop.call_soon_threadsafe(settle, result, problem)
        except RuntimeError:     # the loop is gone, and so is whoever asked
            pass

    _under_way += 1
    threading.Thread(target=run, name="workspace", daemon=True).start()
    try:
        return await asyncio.wait_for(answer, LOOK_SECS)
    except TimeoutError:
        log.warning("Looking for project folders took more than %.0f seconds", LOOK_SECS)
        raise TooSlow from None


# --- in that thread ---

def _look(repos: dict[str, str], wanted: list[str], named: bool) -> Workspace:
    data = Path(os.path.realpath(config.DATA_DIR))
    projects = {os.path.realpath(path): name for name, path in repos.items()}
    paths = [Path(p) for p in dict.fromkeys(os.path.realpath(root) for root in wanted)]
    paths = [p for p in paths if p.is_dir() and _fits(p, data, named)]
    ends = [p.name for p in paths]
    roots = tuple(Root(_id(str(p)), p.name if ends.count(p.name) == 1 else str(p), p) for p in paths)
    folders = [f for root in roots for f in _in(root, projects, data)]
    folders.sort(key=lambda f: (-f.changed, f.name.lower()))
    return Workspace(roots, tuple(folders))


def _fits(root: Path, data: Path, named: bool) -> bool:
    if root.is_relative_to(data) or ".worktrees" in root.parts:
        return False
    if named:
        return True
    # Nobody chose these: they are where the projects happen to be. So not the whole
    # home folder because one project is in it, and nothing hidden.
    home = Path(os.path.realpath(Path.home()))
    return not home.is_relative_to(root) and not any(part.startswith(".") for part in root.parts)


def _in(root: Root, projects: dict[str, str], data: Path) -> list[Folder]:
    found = []
    try:
        names = os.listdir(root.path)
    except OSError:
        return []
    for name in names:
        path = root.path / name
        if name.startswith(".") or path.is_relative_to(data):
            continue
        try:
            about = os.lstat(path)
        except OSError:
            continue
        if not stat.S_ISDIR(about.st_mode):      # a link is none, wherever it leads
            continue
        found.append(Folder(_id(str(root.path), name, about.st_dev, about.st_ino), name, path, root,
                            projects.get(str(path)), max(about.st_mtime, _touched(path / ".git"))))
    return found


def _touched(path: Path) -> float:
    try:
        return os.lstat(path).st_mtime
    except OSError:
        return 0.0


def _id(*parts: object) -> str:
    # surrogateescape: a folder's name can be bytes that are no text.
    return hashlib.sha256("\0".join(map(str, parts)).encode("utf-8", "surrogateescape")).hexdigest()[:20]
