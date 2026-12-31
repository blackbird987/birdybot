"""Lets the owner ask for a pairing code on the bot's own machine, without
Discord: ``scripts/app_pair.py`` asks here, over a Unix socket.

The socket is in a folder of the bot's data that only this user can enter, and
who asks is checked again when they connect: the same user, and not from inside
a sandbox. A session that runs without one is the same user and does get in.
File rights cannot tell it from the owner, so every paired device hears of every
code (docs/design/app-server.md, "Devices").

The code is in the answer and nowhere else: not in a file, not in the log.
Nothing here holds up a start or a stop. What goes wrong is logged by its type.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import socket
import stat
import struct
import time
from collections.abc import Awaitable, Callable
from pathlib import Path

from bot.app_server.access import CODES, CODES_SECS, AppProblem, Offer, Pace, TooManyTries

log = logging.getLogger(__name__)

SOCKET_NAME = "pair.sock"
ASK = b"code\n"
HEAR_SECS = 5.0
ANSWER_SECS = 60.0      # a first look at the build and the port take seconds


def folder_in(data_dir: Path) -> Path:
    return Path(data_dir) / "app-door"


def _same_world(pid: int) -> bool:
    """Whether that process sees the same files as the bot. One in a sandbox has
    a view of its own, and one that can't be looked at counts as that."""
    try:
        return os.readlink(f"/proc/{pid}/ns/mnt") == os.readlink("/proc/self/ns/mnt")
    except OSError:
        return False


def _may_ask(sock: socket.socket) -> bool:
    pid, uid, _ = struct.unpack("3i", sock.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, 12))
    return uid == os.getuid() and pid > 0 and _same_world(pid)


class PcDoor:
    """Made and used on the event loop only."""

    def __init__(self, folder: Path, pair: Callable[[], Awaitable[Offer]]) -> None:
        self._folder = folder
        self._pair = pair
        self._pace = Pace(CODES, CODES_SECS, time.monotonic)
        self._opening: asyncio.Task | None = None
        self._server: asyncio.Server | None = None
        self._asking: set[asyncio.Task] = set()
        self._stopping = False

    @property
    def path(self) -> Path:
        return self._folder / SOCKET_NAME

    def start(self) -> None:
        if self._opening is None and not self._stopping:
            self._opening = asyncio.create_task(self._open())

    async def _open(self) -> None:
        if not hasattr(socket, "SO_PEERCRED"):
            return      # Linux only: elsewhere nobody can say who asks
        try:
            self._folder.mkdir(mode=0o700, parents=True, exist_ok=True)
            # Not through a link, and not in a folder of somebody else.
            fd = os.open(self._folder, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
            try:
                if os.fstat(fd).st_uid != os.getuid():
                    raise PermissionError
                os.fchmod(fd, 0o700)
            finally:
                os.close(fd)
            # What a bot that died left behind. Anything but a socket stays.
            if self.path.exists() and stat.S_ISSOCK(self.path.lstat().st_mode):
                self.path.unlink()
            self._server = await asyncio.start_unix_server(self._ask, path=str(self.path), limit=64)
            os.chmod(self.path, 0o600)
        except Exception as exc:
            log.warning("App: a pairing code can't be asked for on this machine (%s)", type(exc).__name__)

    async def _ask(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        task = asyncio.current_task()
        self._asking.add(task)
        try:
            answer = await self._answer(reader, writer)
            if answer is not None:
                writer.write(json.dumps(answer).encode() + b"\n")
                await asyncio.wait_for(writer.drain(), HEAR_SECS)
        except Exception as exc:
            log.warning("App: a question on this machine went wrong (%s)", type(exc).__name__)
        finally:
            self._asking.discard(task)
            writer.close()

    async def _answer(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> dict | None:
        # Heard before it is refused: closing on something unread takes the reason away.
        said = await asyncio.wait_for(reader.readline(), HEAR_SECS)
        if self._stopping or said != ASK:
            return None
        if not _may_ask(writer.get_extra_info("socket")):
            log.warning("App: somebody who may not asked for a pairing code on this machine")
            return {"problem": "This can't be asked from inside a sandbox."}
        try:
            self._pace.take()
            offer = await asyncio.wait_for(self._pair(), ANSWER_SECS)
        except TooManyTries as exc:
            return {"problem": f"That is a lot of codes. Try again in {exc.retry_after} seconds."}
        except AppProblem as exc:
            return {"problem": str(exc)}
        return {"code": offer.code, "link": offer.link, "until": offer.until,
                "outdated": offer.outdated, "note": offer.note}

    async def stop(self) -> None:
        """At once, and never raises."""
        self._stopping = True
        if self._opening is not None:
            self._opening.cancel()
        if self._server is not None:
            self._server.close()    # not waited for: that lasts as long as a caller does
        for task in list(self._asking):
            task.cancel()
