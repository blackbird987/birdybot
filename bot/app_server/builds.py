"""Keeps the served app as new as the bot that serves it.

A build remembers which version of ``app/`` it was made from, in a small file
next to it. When that is not the committed ``app/`` of this checkout, a new one
is made in the background by ``scripts/app_build.py``: one at a time, at the
lowest priority, and in a cgroup of its own where that works. A build that fails
changes nothing: the old one stays, and ``/app devices`` says so.
"""

from __future__ import annotations

import asyncio
import json
import logging
import shutil
import sys
from pathlib import Path

from bot import config
from bot.claude import cgroups
from bot.procutil import NOWND, run_capture

log = logging.getLogger(__name__)

ROOT = config.CHECKOUT_ROOT
GIT_SECS = 10.0
BUILD_SECS = 20 * 60.0
STOP_SECS = 2.0


class Builds:
    def __init__(self, app_dir: Path, root: Path = ROOT) -> None:
        self._dir = app_dir.resolve()
        self._root = root
        self._task: asyncio.Task | None = None
        self._proc: asyncio.subprocess.Process | None = None
        self._lock = asyncio.Lock()
        self.failed = False      # the last try, since the bot started

    # --- What is there. Disk and git: these two run in a worker ---

    def exists(self) -> bool:
        return (self._dir / "current" / "index.html").is_file()

    def is_current(self) -> bool:
        """False too when nobody wrote down what the build was made from."""
        try:
            build = (self._dir / "current").resolve()
            made_from = json.loads(build.with_name(f"{build.name}.json").read_text(encoding="utf-8"))["tree"]
        except (OSError, ValueError, KeyError, TypeError):
            made_from = None
        wanted = self._committed()
        # Not a checkout, or git does not answer: there is nothing to compare
        # with and nothing to build from.
        return wanted is None or made_from == wanted

    def _committed(self) -> str | None:
        try:
            done = run_capture(["git", "-C", str(self._root), "rev-parse", "--verify", "HEAD:app"], timeout=GIT_SECS)
        except Exception:
            return None
        return (done.stdout or "").strip() or None if done.returncode == 0 else None

    # --- Making a new one ---

    @property
    def running(self) -> bool:
        return self._task is not None and not self._task.done()

    async def refresh(self) -> None:
        """Start a build when this one is not of the committed app. Returns at once
        after that."""
        async with self._lock:
            if not self.running and not await asyncio.to_thread(self.is_current):
                self._task = asyncio.create_task(self._build())

    async def _build(self) -> None:
        log.info("App: building the committed version")
        try:
            code = await self._run()
        except Exception as exc:
            log.warning("App: the build could not run (%s)", type(exc).__name__)
            code = None
        self.failed = code != 0
        if code == 0:
            log.info("App: the new build is live")
        elif code is not None:
            log.warning("App: the build failed (exit %s). See: python scripts/app_build.py --from-head", code)

    async def _run(self) -> int | None:
        command = [sys.executable, str(self._root / "scripts" / "app_build.py"),
                   "--from-head", "--out", str(self._dir)]
        if nice := shutil.which("nice"):
            command = [nice, "-n", "19", *command]
        unit = cgroups.new_scope_unit("app-build")
        self._proc = await asyncio.create_subprocess_exec(
            *cgroups.wrap_command(command, "app-build", unit), cwd=self._root,
            stdin=asyncio.subprocess.DEVNULL, stdout=asyncio.subprocess.DEVNULL,
            stderr=asyncio.subprocess.DEVNULL, **NOWND)
        try:
            return await asyncio.wait_for(self._proc.wait(), BUILD_SECS)
        finally:
            await self._end()

    async def _end(self) -> None:
        """The script cleans up after itself on a plain stop."""
        proc = self._proc
        if proc is None or proc.returncode is not None:
            return
        try:
            proc.terminate()
            await asyncio.wait_for(proc.wait(), STOP_SECS)
        except ProcessLookupError:
            pass
        except TimeoutError:
            proc.kill()

    async def stop(self) -> None:
        if self.running:
            self._task.cancel()
            await asyncio.wait({self._task}, timeout=STOP_SECS + 1)
