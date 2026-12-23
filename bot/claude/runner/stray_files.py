"""Untracked files in the main repo that a merge would overwrite.

Git refuses such a merge, even when the file is identical to the one the
branch brings. ``StrayFiles`` moves the files it names to a folder outside the
repo so the merge can run once more, puts them back when it still fails, and
never deletes or overwrites a copy that differs. Rules, and the git behaviour
they rest on: docs/design/merge-stray-files.md.
"""

from __future__ import annotations

import filecmp
import logging
import os
import re
import shutil
import stat
from datetime import datetime
from pathlib import Path

from bot import config
from bot.claude.gitpaths import git_toplevel
from bot.procutil import run_capture
from bot.textutil import shown_value

log = logging.getLogger(__name__)

# Git's own wording, which is why the merge runs with LC_ALL=C.
_FILES_HEADER = "The following untracked working tree files would be overwritten by merge:"
_DIRS_HEADER = "Updating the following directories would lose untracked files in them:"

_NAMES_SHOWN = 5
_NAME_CHARS = 60


def clean(text: str) -> str:
    """Text without the surrogates an undecodable file name leaves behind."""
    return text.encode("utf-8", "replace").decode("utf-8")


def _names_under(detail: str, header: str) -> list[str]:
    """The names git lists under ``header``: raw, one per ``\\n\\t`` line."""
    start = detail.find(header)
    if start < 0:
        return []
    block = detail[start + len(header):]
    please, aborting = block.find("\nPlease "), block.find("\nAborting")
    if please >= 0:
        block = block[:please]
    elif aborting >= 0:
        # A list without advice under it ends on a blank line: always for
        # folders, and for files with advice.commitBeforeMerge off.
        block = block[:aborting].removesuffix("\n")
    return list(dict.fromkeys(block.split("\n\t")[1:]))


def is_refusal(detail: str) -> bool:
    """True when git refused a merge because of untracked files."""
    return _FILES_HEADER in detail or _DIRS_HEADER in detail


def _short(path: str | Path) -> str:
    """A folder for display, with the home directory as ``~``."""
    text, home = str(path), str(Path.home())
    if text == home or text.startswith(home + os.sep):
        text = "~" + text[len(home):]
    return shown_value(clean(text), 200)


def _listed(names: list[str]) -> str:
    """Up to five names, safe inside one line of chat, plus how many are left out."""
    shown = []
    for name in names[:_NAMES_SHOWN]:
        printable = "".join(c if c.isprintable() else " " for c in clean(name))
        shown.append(shown_value(printable, _NAME_CHARS))
    if len(names) > _NAMES_SHOWN:
        shown.append(f"and {len(names) - _NAMES_SHOWN} more")
    return ", ".join(shown)


def _count(names: list[str]) -> str:
    return f"{len(names)} untracked file{'' if len(names) == 1 else 's'}"


def _under_symlink(top: str, name: str) -> bool:
    """True when a parent folder of ``name`` is a symlink, so it leads elsewhere."""
    parts = name.split("/")[:-1]
    return any(os.path.islink(os.path.join(top, *parts[:i + 1])) for i in range(len(parts)))


def _same(a: str, b: str) -> bool:
    """Same file type and content. Anything that cannot be compared is not the same."""
    try:
        sa, sb = os.lstat(a), os.lstat(b)
        if stat.S_IFMT(sa.st_mode) != stat.S_IFMT(sb.st_mode):
            return False
        if stat.S_ISLNK(sa.st_mode):
            return os.readlink(a) == os.readlink(b)
        if not stat.S_ISREG(sa.st_mode):
            return False
        if bool(sa.st_mode & stat.S_IXUSR) != bool(sb.st_mode & stat.S_IXUSR):
            return False
        return filecmp.cmp(a, b, shallow=False)
    except OSError:
        return False


def _move(src: str, dst: str) -> None:
    """Move to a free path. When it fails, ``src`` is whole and ``dst`` is gone.

    Across filesystems a move is a copy and then a delete, and a copy that dies
    halfway leaves a cut-off ``dst`` that would pass for the file.
    """
    try:
        shutil.move(src, dst)
    except Exception:
        if os.path.lexists(src) and os.path.lexists(dst):
            os.unlink(dst)
        raise


class StrayFiles:
    """What one merge attempt did with the untracked files in its way."""

    def __init__(self, repo: str, repo_name: str, instance_id: str):
        self._repo = repo
        self._repo_name = repo_name
        self._id = instance_id
        self._top = ""
        self._folder: Path | None = None
        self._aside: list[str] = []      # moved, not settled yet
        self._returned: list[str] = []   # put back
        self._left: list[str] = []       # could not be put back
        self._kept: list[str] = []       # merged, and the copy differs
        self._dropped: list[str] = []    # merged, and the copy was identical
        self._blocking: list[str] = []   # named by the refusal the merge ended on

    # --- Moving ---

    def move_aside(self, detail: str) -> bool:
        """Move the files git named out of the repo. False means nothing is moved."""
        names = _names_under(detail, _FILES_HEADER)
        if not names:
            return False
        try:
            self._top = git_toplevel(self._repo) or ""
            problem = self._problem_with(names) or self._make_folder()
        except Exception:
            log.exception("Could not prepare to move untracked files out of %s", self._repo)
            return False
        if problem:
            log.warning("Not moving untracked files out of %s: %s", self._repo, clean(problem))
            return False
        for name in names:
            src, dst = self._paths(name)
            log.info("Moving untracked file %s to %s for the merge of %s",
                     clean(src), clean(dst), self._id)
            self._aside.append(name)  # first, so a move that dies halfway is undone too
            try:
                os.makedirs(os.path.dirname(dst), exist_ok=True)
                _move(src, dst)
            except Exception:
                log.exception("Could not move %s aside, putting everything back", clean(src))
                self.put_back()
                return False
        return True

    def _problem_with(self, names: list[str]) -> str:
        """Why these names must not be touched, or an empty string."""
        if not self._top:
            return "the repo's top folder could not be read"
        listed = run_capture(["git", "ls-files", "-z"], cwd=self._top,
                             encoding="utf-8", errors="surrogateescape")
        if listed.returncode != 0:
            return "git could not list the tracked files"
        tracked = set((listed.stdout or "").split("\0"))
        for name in names:
            path = os.path.join(self._top, name)
            if os.path.isabs(name) or any(p in ("", ".", "..") for p in name.split("/")):
                return f"{name!r} is not a plain path inside the repo"
            if _under_symlink(self._top, name):
                return f"{name!r} is under a symlinked folder"
            if not os.path.lexists(path):
                return f"{name!r} does not exist"
            if name in tracked:
                return f"{name!r} is tracked"
            if os.path.isdir(path) and not os.path.islink(path):
                return f"{name!r} is a folder"
        return ""

    def _make_folder(self) -> str:
        """Create this merge's own folder; returns why it could not, or an empty string."""
        repo = re.sub(r"[^\w.-]", "_", self._repo_name or "").lstrip(".") or "repo"
        base = Path(config.MERGE_ASIDE_DIR) / repo
        if Path(os.path.realpath(base)).is_relative_to(os.path.realpath(self._top)):
            return f"{base} is inside the repo itself"
        base.mkdir(parents=True, exist_ok=True)
        stem = f"{datetime.now():%Y-%m-%d_%H%M%S}-{self._id}"
        for n in range(1, 100):
            folder = base / (stem if n == 1 else f"{stem}-{n}")
            try:
                folder.mkdir(mode=0o700)
            except FileExistsError:
                continue
            self._folder = folder
            return ""
        return f"no free folder name under {base}"

    def _paths(self, name: str) -> tuple[str, str]:
        return os.path.join(self._top, name), os.path.join(str(self._folder), name)

    # --- Settling ---

    def put_back(self) -> None:
        """Undo the move after a merge that did not land. Safe to call twice.

        Call it after ``git merge --abort``. A path that is taken by now is
        left alone, and the copy stays where it is.
        """
        while self._aside:
            name = self._aside.pop(0)
            src, dst = self._paths(name)
            try:
                if not os.path.lexists(dst):
                    self._returned.append(name)  # it never left
                    continue
                if os.path.lexists(src):
                    if _same(src, dst):
                        os.unlink(dst)
                        self._returned.append(name)
                    else:
                        log.warning("%s is taken, its copy stays at %s", clean(src), clean(dst))
                        self._left.append(name)
                    continue
                if _under_symlink(self._top, name):
                    raise OSError("a parent folder is a symlink now")
                os.makedirs(os.path.dirname(src), exist_ok=True)
                _move(dst, src)
                self._returned.append(name)
                log.info("Put %s back", clean(src))
            except Exception:
                log.exception("Could not put %s back, its copy is at %s", clean(src), clean(dst))
                self._left.append(name)
        self._drop_empty_folders()

    def settle(self) -> None:
        """After a merge that landed: drop the copies that match what was merged."""
        while self._aside:
            name = self._aside.pop(0)
            src, dst = self._paths(name)
            if _same(src, dst):
                try:
                    os.unlink(dst)
                    self._dropped.append(name)
                    continue
                except OSError:
                    log.warning("Could not remove the identical copy %s", clean(dst), exc_info=True)
            self._kept.append(name)
        self._drop_empty_folders()

    def _drop_empty_folders(self) -> None:
        if self._folder is None:
            return
        for path, _, _ in os.walk(str(self._folder), topdown=False):
            try:
                os.rmdir(path)
            except OSError:
                pass  # still holds a copy
        try:
            os.rmdir(self._folder.parent)
        except OSError:
            pass

    def ended_on(self, detail: str) -> None:
        """Remember what the final refusal named, for the note."""
        self._top = self._top or git_toplevel(self._repo) or self._repo
        self._blocking = _names_under(detail, _FILES_HEADER) + _names_under(detail, _DIRS_HEADER)

    # --- Telling ---

    def note(self) -> str:
        """Plain lines for the user, or an empty string when no file was involved.

        The folder comes before the names: every reader of this text clips it
        from the end (docs/design/merge-stray-files.md).
        """
        lines = []
        if self._kept:
            lines.append(f"ℹ️ Moved {_count(self._kept)} out of the way to "
                         f"{_short(self._folder)}: {_listed(self._kept)}")
        if self._dropped:
            lines.append(f"ℹ️ {_count(self._dropped)} already matched the branch, "
                         f"no copy kept: {_listed(self._dropped)}")
        if self._left:
            lines.append(f"{_count(self._left)} could not be put back, the copy is in "
                         f"{_short(self._folder)}: {_listed(self._left)}")
        if self._blocking:
            line = f"Untracked files in {_short(self._top)} block this merge: {_listed(self._blocking)}"
            if not self._left:
                line += ". Nothing was overwritten, every file is where it was."
            lines.append(line)
        elif self._returned:
            lines.append(f"{_count(self._returned)} moved aside for this merge, now back in "
                         f"{_short(self._top)}: {_listed(self._returned)}")
        return "\n".join(lines)
