"""Writing a file so a reader never sees half of it, and reading repo config.

Stdlib only and free of any bot import, like ``textutil`` and ``procutil``,
so every layer can use it without closing a cycle.

The temp file is created with ``mkstemp`` in the destination's own directory:
same directory because ``os.replace`` is only atomic within one filesystem,
and a unique name because a fixed ``<name>.tmp`` lets two concurrent writers
truncate each other's temp file before either renames it. A temp file is never
left behind on failure, which matters most for files written into a user's
repo, where a stray ``.tmp`` is not gitignored and shows up in ``git status``.

The bytes are forced to the disk before the rename and the folder after it
(``fsync_file``, ``fsync_dir``). Without the first, a power cut can leave the new
name on an empty file; without the second, the old file. What that costs is in
``docs/design/state-saves.md``.

``state.json`` keeps its own writer (backup rotation) and the session index
keeps its own (it verifies the temp file before swapping it in); both need a
step between write and rename that this helper does not offer. The first uses
the two fsync helpers from here.
"""

from __future__ import annotations

import json
import logging
import os
import shutil
import stat
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from typing import IO, Any, BinaryIO

log = logging.getLogger(__name__)

_ENV_EXAMPLE_SUFFIXES = (".example", ".sample", ".template")


def fsync_file(f: IO) -> None:
    """Force what was written to this open file onto the disk. Raises ``OSError``."""
    f.flush()
    os.fsync(f.fileno())


def fsync_dir(path: Path | str) -> None:
    """Force the names in this folder onto the disk, so a rename in it survives a power cut.

    Best effort: Windows cannot open a folder, and some filesystems refuse this.
    """
    try:
        fd = os.open(path, os.O_RDONLY)
    except OSError:
        return
    try:
        os.fsync(fd)
    except OSError:
        pass
    finally:
        os.close(fd)


def atomic_write_text(path: Path | str, text: str, *, encoding: str = "utf-8") -> None:
    """Replace ``path`` with ``text`` in one rename. Creates parent dirs.

    On the disk when this returns, so not something to call often on the event
    loop: a busy disk can take a few hundred milliseconds. Raises ``OSError`` on
    failure, with the temp file already removed.
    """
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=str(path.parent), prefix=path.name + ".", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding=encoding) as f:
            f.write(text)
            fsync_file(f)
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise
    fsync_dir(path.parent)


def atomic_write_json(
    path: Path | str,
    data: Any,
    *,
    indent: int | None = 2,
    ensure_ascii: bool = True,
    trailing_newline: bool = False,
) -> None:
    """``atomic_write_text`` of ``json.dumps(data)``.

    Serialises before touching the disk, so a value that will not encode
    raises without creating anything.
    """
    text = json.dumps(data, indent=indent, ensure_ascii=ensure_ascii)
    if trailing_newline:
        text += "\n"
    atomic_write_text(path, text)


def set_aside_corrupt(path: Path | str, *, keep: bool = False) -> Path:
    """Move an unreadable file to ``<name>.corrupt-<time>`` and return where.

    For a file whose content is lost if the next write replaces it. Raises
    ``OSError`` when it cannot be moved, so the caller does not go on to write.
    With ``keep`` the file stays under its own name too. That is a second name for
    the same bytes, so only for a file that is replaced and never written in place.
    """
    path = Path(path)
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
    target = path.with_name(f"{path.name}.corrupt-{stamp}")
    if not keep:
        os.replace(path, target)
        return target
    try:
        os.link(path, target)
    except OSError:  # no hard links here
        shutil.copy2(path, target)
        with target.open("rb+") as f:
            fsync_file(f)
    return target


def is_within(path: str | Path, root: str | Path) -> bool:
    """Is ``path`` at or under ``root``, once both are resolved?"""
    path, root = os.path.realpath(path), os.path.realpath(root)
    return path == root or path.startswith(root.rstrip(os.sep) + os.sep)


def is_env_file(name: str) -> bool:
    """Does this file name hold a repo's secrets? ``.env`` and ``.env.*``, not the examples."""
    return name == ".env" or (name.startswith(".env.") and not name.endswith(_ENV_EXAMPLE_SUFFIXES))


def open_contained(path: str | Path, root: str | Path) -> BinaryIO | None:
    """``path`` open for reading, if it is a plain file under ``root``, or None.

    Checked on the descriptor that was opened, because a path check alone loses a
    race to a job still running in the session that owns these files. Non-blocking,
    so a FIFO is refused rather than hanging the reader. An env file counts as not
    there, so a contained `CLAUDE.md -> .env` cannot put one in a prompt or a post.
    """
    flags = os.O_RDONLY | getattr(os, "O_NONBLOCK", 0) | getattr(os, "O_CLOEXEC", 0) | getattr(os, "O_BINARY", 0)
    try:
        fh = os.fdopen(os.open(path, flags), "rb")
    except OSError:
        return None
    try:
        link = f"/proc/self/fd/{fh.fileno()}"
        real = os.readlink(link) if os.path.exists(link) else os.path.realpath(path)
        if (
            stat.S_ISREG(os.fstat(fh.fileno()).st_mode)
            and is_within(real, root)
            and not is_env_file(os.path.basename(real))
        ):
            return fh
    except OSError:
        pass
    fh.close()
    return None


def read_contained_text(
    root: str | Path, rel: str, *, max_bytes: int | None = None,
) -> str | None:
    """Text of a regular file under ``root``, or None.

    None for a missing file, anything ``open_contained`` refuses, or a read that
    fails. These files are repo content: a session can plant
    `.claude/test.json -> ~/.ssh/id_rsa`.
    """
    fh = open_contained(os.path.join(root, rel), root)
    if fh is None:
        return None
    try:
        with fh:
            data = fh.read(max_bytes) if max_bytes else fh.read()
    except OSError:
        return None
    return data.decode("utf-8", errors="replace")


def read_repo_config(repo_path: str | Path | None, name: str) -> dict | None:
    """The JSON object in ``<repo>/.claude/<name>``, or None.

    None covers every reason there is nothing to use: no repo, no file, a file
    that does not parse, or one whose top level is not an object. Callers
    apply their own defaults to None, so a hand-edited typo in a repo's
    ``test.json`` costs that repo its settings, never a crashed step.
    ``repo.json`` does not use this: its writer must tell "absent" from
    "unparseable", because it refuses to overwrite the latter.
    """
    if not repo_path:
        return None
    text = read_contained_text(repo_path, os.path.join(".claude", name))
    if text is None:
        return None
    try:
        raw = json.loads(text)
    except ValueError:
        log.debug("Malformed .claude/%s at %s", name, repo_path, exc_info=True)
        return None
    return raw if isinstance(raw, dict) else None
