"""The bot's half of the way back: what it writes down for the launcher.

`scripts/way_back.py` starts the bot under the systemd unit and goes back to the
last good version when a new one does not start. It can only judge what it is told,
so the bot notes here how far a start got, whether a stop was meant, and whether
something outside is to blame. After ten good minutes it keeps a copy of itself.

Without that launcher (`start.sh`, Windows, the unit from before) there is no
record of this process, `active()` is False and nothing here does anything.
docs/design/way-back.md
"""

from __future__ import annotations

import asyncio
import importlib.metadata
import importlib.util
import logging
import os
import shutil
import socket
import tarfile
import tempfile
import threading
import time
from pathlib import Path
from typing import Callable

from bot import config, fsutil

log = logging.getLogger(__name__)

# So long after "Bot ready" a version is good.
GOOD_AFTER_SECS = 600
_POLL_SECS = 5


def _load_launcher():
    """The launcher's own code: one place says what a version and a record are."""
    path = Path(__file__).resolve().parent.parent / "scripts" / "way_back.py"
    spec = importlib.util.spec_from_file_location("way_back_launcher", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


launcher = _load_launcher()

_lock = threading.Lock()
_attempt: dict | None = None        # this process's record; {} when it has none


def folder() -> Path:
    return launcher.folder(config.CHECKOUT_ROOT)


def attempt() -> dict:
    global _attempt
    if _attempt is None:
        found = launcher.read(config.CHECKOUT_ROOT, "attempt")
        mine = (found.get("open") and found.get("pid") == os.getpid()
                and found.get("boot") == launcher.boot_id())
        _attempt = found if mine else {}
    return _attempt


def active() -> bool:
    """Whether the launcher started this process."""
    return bool(attempt())


def running_old() -> dict:
    """What is known about the version that did not start, when this is the last
    good one in its place. Empty otherwise."""
    return bad() if attempt().get("copy") == "old" else {}


def bad() -> dict:
    return launcher.read(config.CHECKOUT_ROOT, "bad")


def identity() -> str | None:
    """The version in the checkout now. Runs git: not on the event loop."""
    return launcher.identity(config.CHECKOUT_ROOT)


def good_copy() -> Path | None:
    return launcher.good_copy(config.CHECKOUT_ROOT)


def is_good() -> bool:
    """Whether this process runs a version that has proven itself."""
    return attempt().get("copy") == "old" or attempt().get("phase") == "good"


def _note(**fields) -> None:
    if not active():
        return
    with _lock:
        if all(_attempt.get(k) == v for k, v in fields.items()):
            return
        _attempt.update(fields)
        try:
            launcher.write(config.CHECKOUT_ROOT, "attempt", _attempt)
        except OSError:
            log.exception("Could not write down how this start goes")


def planned_stop() -> None:
    """This process ends because somebody wanted it to."""
    _note(planned=True)


def outside(cause: str) -> None:
    """Something that is not this version's fault keeps it from being ready.
    An empty *cause* when that is over."""
    _note(outside=cause)


def is_outside(exc: BaseException) -> bool:
    """No network, or Discord itself in trouble: not a fault of this version."""
    import aiohttp
    import discord

    if isinstance(exc, discord.HTTPException):
        return exc.status >= 500
    return isinstance(exc, (
        aiohttp.ClientConnectionError, asyncio.TimeoutError, ConnectionError, socket.gaierror,
        discord.GatewayNotFound, discord.ConnectionClosed))


# --- Good after ten minutes ---

async def watch(is_ready: Callable[[], bool], is_connected: Callable[[], bool]) -> None:
    """Follow this start until its version is good. For the life of the process."""
    if not active() or attempt().get("copy") != "main":
        return
    while not is_ready():
        await asyncio.sleep(_POLL_SECS)
    if attempt().get("phase") == "started":
        _note(phase="ready", outside="")
    await asyncio.sleep(GOOD_AFTER_SECS)
    while not is_connected():
        await asyncio.sleep(_POLL_SECS)
    try:
        # It ran well, so what comes after this is not "in a row" with what came
        # before. Counts for a version that cannot be kept, which is never good.
        launcher.drop(config.CHECKOUT_ROOT, "failures")
        kept = await asyncio.to_thread(keep_this_version)
    except Exception:
        log.exception("Could not keep a copy of this version, the last good one stays")
        return
    if kept:
        _note(phase="good")
        log.info("This version is good, a copy is kept at %s", kept)


def keep_this_version() -> Path | None:
    """Keep a copy of the commit this process was started from. None: it is not one."""
    root = config.CHECKOUT_ROOT
    here, sha = attempt().get("identity"), attempt().get("sha")
    if not sha or here != sha:
        log.info("This version has uncommitted changes, so it is not kept as a good one")
        return None
    others = launcher.git(root, "ls-files", "--others", "--exclude-standard", "--", "bot")
    if any(name.endswith(b".py") for name in others.splitlines()):
        log.info("There is code git does not know, so this version is not kept as a good one")
        return None
    kept = folder() / sha
    if not (kept / "bot" / "__main__.py").is_file():
        shutil.rmtree(kept, ignore_errors=True)
        with tempfile.TemporaryDirectory(prefix="keep-", dir=folder()) as tmp:
            packed = Path(tmp) / "code.tar"
            launcher.git(root, "archive", "--format=tar", f"--output={packed}", sha)
            with tarfile.open(packed) as tar:
                tar.extractall(Path(tmp) / "code", filter="data")
            os.replace(Path(tmp) / "code", kept)
            fsutil.fsync_dir(folder())
    launcher.write(root, "good", {
        "identity": here, "sha": sha, "since": time.time(), "packages": package_versions()})
    launcher.drop(root, "asked")
    for other in folder().iterdir():
        if other.is_dir() and len(other.name) == len(sha) and other != kept:
            shutil.rmtree(other, ignore_errors=True)
    return kept


def package_versions() -> dict[str, str]:
    return {dist.metadata["Name"]: dist.version
            for dist in importlib.metadata.distributions() if dist.metadata["Name"]}


def changed_packages() -> list[str]:
    """What is installed now and was not when the last good version was kept. The
    way back is the code only: the installed packages are shared."""
    before, now = launcher.read(config.CHECKOUT_ROOT, "good").get("packages") or {}, package_versions()
    return [f"{name} {before.get(name, 'missing')} → {now.get(name, 'missing')}"
            for name in sorted({*before, *now}) if before.get(name) != now.get(name)]


# --- Before a planned restart ---

def copy_state(state_file: Path) -> None:
    """Put the state aside as this version wrote it, for going back. After the last
    save, and only by a good version: one that is not good yet must not replace
    the copy from before it came."""
    if not active() or not is_good() or not state_file.exists():
        return
    target = folder() / "state-before.json"
    tmp = target.with_suffix(".tmp")
    try:
        launcher.copy_safely(state_file, tmp)
        os.replace(tmp, target)
    except OSError:
        log.exception("Could not put the state aside before the restart")


def remember_who_asked(channel_ids: list[str]) -> None:
    """The threads that hear it when the next version does not start."""
    if not active():
        return
    try:
        launcher.write(config.CHECKOUT_ROOT, "asked", {"channels": channel_ids})
    except OSError:
        log.exception("Could not write down who asked for this restart")


# --- After going back ---

def notice() -> dict:
    """What the owner still has to hear about going back. Empty for nothing."""
    return launcher.read(config.CHECKOUT_ROOT, "notice")


def told(found: dict, channel_id: str) -> None:
    """One place has heard it. The notice goes when all have."""
    found.setdefault("told", []).append(channel_id)
    launcher.write(config.CHECKOUT_ROOT, "notice", found)


def all_told() -> None:
    launcher.drop(config.CHECKOUT_ROOT, "notice")


def who_asked() -> list[str]:
    asked = launcher.read(config.CHECKOUT_ROOT, "asked").get("channels")
    return [str(c) for c in asked] if isinstance(asked, list) else []
