#!/usr/bin/env python3
"""Build the web app in app/ and put the result live in one step.

Usage::

    python scripts/app_build.py                       # this checkout -> data/app
    python scripts/app_build.py --out some/folder     # somewhere else
    python scripts/app_build.py --app-dir other/app
    python scripts/app_build.py --from-head           # what is committed, not what lies here

The result is a folder of static files that any web server can serve, on any
path: ``<out>/current/``. That is a symlink to ``<out>/builds/<id>/``, and it
only moves when everything passed, so a failing build leaves the running app
alone. The newest three builds stay, for going back by hand.

``--from-head`` is what the bot itself runs. It writes down which version of
``app/`` the build came from, in ``builds/<id>.json`` next to the build, so the bot
can tell when there is a newer one. That file is not served.

It installs from the lock file into a scratch copy and never touches
``app/node_modules``. No package gets to run an install script, and npm sees a
short list of environment variables, because the environment of a session can
hold stored keys.

Harness: ``python scripts/test_app_build.py``.
"""

from __future__ import annotations

import _bootstrap  # noqa: F401  -- relaunches under .venv if deps are missing

import argparse
import contextlib
import json
import os
import re
import secrets
import shutil
import signal
import subprocess
import sys
import tarfile
import tempfile
import time
from collections.abc import Iterator
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent

KEEP_BUILDS = 3
TAIL_LINES = 40
BUILD_ID_RE = re.compile(r"\d{8}-\d{6}-[0-9a-f]{6}")
SCRATCH_PREFIX = ".scratch-"
# A scratch folder this old was left by a run that was killed.
STALE_SCRATCH_S = 24 * 3600

# Everything npm, node and the tools need, on Linux and on Windows. Compared in
# upper case, the way Windows does.
ENV_ALLOWED = {
    "PATH", "HOME", "LANG", "LC_ALL", "TMPDIR", "TEMP", "TMP",
    "XDG_CACHE_HOME", "NPM_CONFIG_CACHE",
    "SYSTEMROOT", "SYSTEMDRIVE", "COMSPEC", "PATHEXT", "WINDIR",
    "USERPROFILE", "APPDATA", "LOCALAPPDATA",
}

# (what it does, npm arguments, seconds)
STEPS = [
    ("install packages", ["ci", "--ignore-scripts", "--no-audit", "--no-fund"], 600),
    ("type check", ["run", "typecheck"], 300),
    ("build", ["run", "build"], 300),
]


class BuildError(Exception):
    """Something the person who runs this has to know. The old build stays."""


def in_worktree() -> bool:
    return (ROOT / ".git").is_file()


def default_out() -> Path:
    """``DATA_DIR/app``, and never the live data folder from a build worktree."""
    sys.path.insert(0, str(ROOT))
    from bot.config import DATA_DIR

    # A relative DATA_DIR counts from the checkout, where the bot starts.
    out = (ROOT / DATA_DIR / "app").resolve()
    if in_worktree() and not out.is_relative_to(ROOT):
        raise BuildError(
            f"this is a worktree and DATA_DIR points outside it ({out}). Name a folder with --out."
        )
    return out


def npm_env() -> dict[str, str]:
    return {k: v for k, v in os.environ.items() if k.upper() in ENV_ALLOWED}


def stop_tree(proc: subprocess.Popen) -> None:
    """End npm and what it started: the tools are its grandchildren."""
    if os.name == "nt":
        subprocess.run(["taskkill", "/PID", str(proc.pid), "/T", "/F"], capture_output=True)
    else:
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
    proc.wait()


def run_step(name: str, tool: str, args: list[str], cwd: Path, timeout: int,
             env: dict[str, str] | None = None) -> str:
    """Run one tool to its end and give what it said. ``env`` comes on top of
    the short list; also used by ``shell_build.py``."""
    print(f"{name} ...", flush=True)
    start = time.monotonic()
    # A file and not a pipe: a grandchild that lives on would keep a pipe open.
    with tempfile.TemporaryFile() as log:
        proc = subprocess.Popen(
            [tool, *args], cwd=cwd, env=npm_env() | (env or {}), stdin=subprocess.DEVNULL,
            stdout=log, stderr=subprocess.STDOUT, start_new_session=os.name != "nt",
        )
        try:
            code = proc.wait(timeout=timeout)
            problem = f"exit code {code}" if code else ""
        except subprocess.TimeoutExpired:
            problem = f"no result after {timeout} s"
        finally:
            if proc.poll() is None:
                stop_tree(proc)
        log.seek(0)
        output = log.read().decode("utf-8", errors="replace")
    if problem:
        tail = "\n".join(output.rstrip().splitlines()[-TAIL_LINES:])
        raise BuildError(f"{name} failed: {problem}\n{tail}")
    print(f"{name} done in {time.monotonic() - start:.0f}s", flush=True)
    return output


def check_current(current: Path) -> None:
    if current.exists() and not current.is_symlink():
        raise BuildError(
            f"{current} is a real file or folder, not the link this script makes. "
            "Nothing was changed. Move it away and run this again."
        )


def switch(current: Path, build_id: str) -> None:
    """Point ``current`` at a build. There is no moment without one."""
    check_current(current)
    fresh = current.with_name(f".current-{build_id}")
    try:
        # Relative, so the whole folder can move.
        fresh.symlink_to(Path("builds") / build_id, target_is_directory=True)
        os.replace(fresh, current)
    except OSError as exc:
        fresh.unlink(missing_ok=True)
        raise BuildError(
            f"could not switch {current} to the new build: {exc}. "
            "It needs symlinks; on Windows that takes Developer Mode or an administrator."
        ) from exc


@contextlib.contextmanager
def scratch_in(out: Path) -> Iterator[Path]:
    """A folder to build in, on the same disk as where the result goes."""
    out.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix=SCRATCH_PREFIX, dir=out, ignore_cleanup_errors=True) as folder:
        yield Path(folder)


def committed_app(root: Path, into: Path) -> tuple[Path, str]:
    """The committed ``app/`` of a checkout, unpacked, and its tree hash."""
    def git(*args: str) -> bytes:
        done = subprocess.run(["git", "-C", str(root), *args], capture_output=True, timeout=60)
        if done.returncode:
            raise BuildError(f"git {args[0]} failed: {done.stderr.decode(errors='replace').strip()}")
        return done.stdout

    # One commit for both, also when somebody commits in between.
    commit = git("rev-parse", "--verify", "HEAD").decode().strip()
    tree = git("rev-parse", "--verify", f"{commit}:app").decode().strip()
    packed = into / "app.tar"
    git("archive", "--format=tar", f"--output={packed}", commit, "app")
    with tarfile.open(packed) as tar:
        tar.extractall(into / "committed", filter="data")
    return into / "committed" / "app", tree


def prune(out: Path, keep: int) -> None:
    """Old builds and leftover scratch folders, only what this script named."""
    live = (out / "current").resolve()
    builds = sorted(
        (p for p in (out / "builds").iterdir()
         if BUILD_ID_RE.fullmatch(p.name) and p.is_dir() and not p.is_symlink()),
        reverse=True,
    )
    for old in builds[keep:]:
        if old.resolve() != live:
            shutil.rmtree(old, ignore_errors=True)
    for note in (out / "builds").glob("*.json"):
        if BUILD_ID_RE.fullmatch(note.stem) and not note.with_suffix("").is_dir():
            note.unlink(missing_ok=True)
    for left in out.glob(f"{SCRATCH_PREFIX}*"):
        if time.time() - left.stat().st_mtime > STALE_SCRATCH_S:
            shutil.rmtree(left, ignore_errors=True)


def go_live(made: Path, out: Path, *, keep: int = KEEP_BUILDS, note: dict | None = None) -> Path:
    """Give a finished folder its place in ``builds/`` and point ``current`` at
    it, or leave everything as it was. Also used by ``shell_build.py``."""
    build_id = f"{time.strftime('%Y%m%d-%H%M%S')}-{secrets.token_hex(3)}"
    target = out / "builds" / build_id
    about = target.with_name(f"{build_id}.json")
    target.parent.mkdir(exist_ok=True)
    os.replace(made, target)
    try:
        if note:
            about.write_text(json.dumps(note) + "\n", encoding="utf-8")
        switch(out / "current", build_id)
    except (BuildError, OSError):
        shutil.rmtree(target, ignore_errors=True)
        about.unlink(missing_ok=True)
        raise
    # The new build is live by now, so trouble in here is not a failed build.
    try:
        prune(out, keep)
    except OSError as exc:
        print(f"Old builds could not be cleaned up: {exc}", file=sys.stderr)
    return target


def build(app_dir: Path, out: Path, tree: str | None = None) -> Path:
    if not (app_dir / "package-lock.json").is_file():
        raise BuildError(f"{app_dir} has no package-lock.json, so it is not the app")
    if out.is_relative_to(app_dir):
        raise BuildError(f"--out must not be inside the app itself ({out})")
    npm = shutil.which("npm")
    if npm is None:
        raise BuildError("npm is not on the PATH. Install Node.js first.")
    check_current(out / "current")
    with scratch_in(out) as scratch:
        work = scratch / "app"
        shutil.copytree(app_dir, work, symlinks=True, ignore=shutil.ignore_patterns("node_modules", "dist"))
        for name, args, timeout in STEPS:
            run_step(name, npm, args, work, timeout)
        if not (work / "dist" / "index.html").is_file():
            raise BuildError("the build passed but made no dist/index.html")
        return go_live(work / "dist", out, note={"tree": tree} if tree else None)


def main() -> int:
    ap = argparse.ArgumentParser(description=(__doc__ or "").split("\n", 1)[0])
    where = ap.add_mutually_exclusive_group()
    where.add_argument("--app-dir", type=Path, default=ROOT / "app", help="the app's source (default: app/)")
    where.add_argument("--from-head", action="store_true", help="build the committed app/ of this checkout")
    ap.add_argument("--out", type=Path, help="where builds go (default: app/ in the data folder)")
    args = ap.parse_args()
    # So a plain kill cleans up too.
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(143))
    try:
        out = args.out.resolve() if args.out else default_out()
        if args.from_head:
            with tempfile.TemporaryDirectory(prefix="app-build-") as folder:
                app_dir, tree = committed_app(ROOT, Path(folder))
                target = build(app_dir, out, tree)
        else:
            target = build(args.app_dir.resolve(), out)
    except (BuildError, OSError) as exc:
        print(f"\nBuild failed, the current one is untouched.\n{exc}", file=sys.stderr)
        return 1
    print(f"\nbuild {target.name}\n{out / 'current'}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
