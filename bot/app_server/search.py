"""Finds back what was said.

The index (``search_index.py``) has its own thread, and a question comes after.

Design note: ``docs/design/search.md``.
"""

from __future__ import annotations

import asyncio
import logging
import time
from pathlib import Path

from bot.app_server.events import EventReader
from bot.app_server.inbox import Inbox
from bot.app_server.search_index import STOP_SECS, Index

log = logging.getLogger(__name__)


class Search:
    """Made and used on the event loop."""

    def __init__(self, file: Path, events_file: Path, inbox: Inbox) -> None:
        self._inbox = inbox
        self._index = Index(file, EventReader(events_file), inbox)

    def look(self) -> int:
        """Take in what is new. Holds nothing up, and may be called at any time."""
        return self._index.wake(self._inbox.sent_from_app())

    async def stop(self) -> None:
        """Before the inbox and the source stop. Within a second, and never raises."""
        thread = self._index.stop()
        until = time.monotonic() + STOP_SECS
        while thread is not None and thread.is_alive() and time.monotonic() < until:
            await asyncio.sleep(0.01)
        if thread is not None and thread.is_alive():
            log.warning("App: the index of the search did not stop in time")
