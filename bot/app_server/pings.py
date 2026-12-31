"""Tells a device what is new in the owner's inbox.

What stands in the inbox, and since when it is new, comes from ``World.places``.
In here is only what each device was told of. For each place there is one mark: the
moment of the newest that was dealt with. A mark moves when the push service took
the ping, and without one for what needs none: the device had the session on its
screen, or the owner brought it back from Later by hand.

So nothing is ever queued. What could not be sent, at night or without internet, is
due for as long as it stands in the inbox and its mark is older. A bot that dies
between sending and writing sends one twice, and the tag takes the double away.

A device without marks is one that just turned this on: what stands there then is
written down as dealt with. Ids and times only, in ``config.APP_PINGS_FILE``.
Rules: docs/design/app-server.md.
"""

from __future__ import annotations

import asyncio
import json
import logging
import secrets
import time
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any, NamedTuple

from bot.app_server.access import ONLY_ASKS, Access, Device, DevicesUnreadable, Push
from bot.app_server.model import INBOX_FOR, News, Place, World
from bot.app_server.push import BadAddress, NoKey, Pusher, fits
from bot.app_server.source import Source
from bot.engine.waiting import DAY, one_line
from bot.fsutil import atomic_write_json

log = logging.getLogger(__name__)

# One look took the event loop 13 ms on the owner's own state, and a worker 60.
LOOK_SECS = 10.0
# Without a look for this long, everything there is seems to appear at once.
GAP_SECS = 60.0
# How long a place has to stand there before it is told: an answer is followed by
# the next step of a chain within seconds. Longer for what is old as it appears,
# such as the last answer of a session just before its next turn starts.
SETTLE_SECS = 10.0
SETTLE_OLD_SECS = 60.0
OLD_SECS = 120.0
# More than this at once is one ping that says how many.
MANY = 3
# A change within one turn does not sound a second time this soon.
SAME_TURN_SECS = 120.0
# How long the push service keeps one for a phone that is off.
TTL_SECS = 12 * 3600
WAITS = (30.0, 120.0, 600.0, 1800.0)
WAIT_LAST_SECS = 3600.0
# A mark goes when its place was gone this long, and never while it stands there.
KEEP_SECS = INBOX_FOR + DAY
KEEP_TIMELESS_SECS = 3600.0
# Not right after a start or a gap: what was not read yet is not gone.
PRUNE_AFTER_SECS = 3600.0
SHOWN_SECS = 600.0
STOP_SECS = 1.0
TITLE_CHARS = 120
BODY_CHARS = 300
# The tag of that one. Also in app/public/worker.js and app/src/lib/shown.ts.
COUNT_TAG = "inbox"
# Under a ping for a device that is off the tailnet: what it opens is not there then.
TURN_ON = "Turn on Tailscale to open this"


@dataclass(frozen=True)
class Mark:
    at: float | None            # the newest moment that was dealt with
    asked: bool                 # whether it asked something then
    gone_at: float | None = None


@dataclass
class Row:
    """What one device was told of."""
    held: bool = False          # quiet hours kept something from it
    marks: dict[str, Mark] = field(default_factory=dict)


class _Due(NamedTuple):
    place: Place
    news: News
    settled: bool


@dataclass(frozen=True)
class _Stood:
    since: float
    needs: float                # seconds, before it is told
    now: tuple                  # what is new in it
    now_since: float


@dataclass
class _Trouble:
    endpoint: str
    refused: bool
    tries: int
    again_at: float
    # Told that often, and refused. It is quiet until there is something else.
    gave_up_on: frozenset[tuple[str, float | None]] | None = None


def due(place: Place, mark: Mark | None, only_asks: bool) -> News | None:
    """What this device has not been told of. An older item that surfaces is not
    new: only a later moment is, or that it asks something now and did not."""
    news = place.asks if only_asks else place.newest
    if news is None or mark is None:
        return news
    if news.at is not None and (mark.at is None or news.at > mark.at):
        return news
    return place.asks if place.asks is not None and not mark.asked else None


def dealt_with(place: Place, mark: Mark | None) -> Mark:
    moments = [at for at in (place.newest.at, mark.at if mark else None) if at is not None]
    return Mark(max(moments, default=None), place.asks is not None)


def _back_from_later(place: Place, mark: Mark | None) -> Mark | None:
    """The mark for one that the owner brought back by hand, or that came back
    because the list was short. What came after that is news as ever."""
    until = place.dealt_until
    if until is None or (mark is not None and mark.at is not None and mark.at >= until):
        return None
    asks = place.asks
    return Mark(until, asks is not None and (asks.at is None or asks.at <= until))


class Pings:
    """Made and used on the event loop only. ``ready``: the sessions are known and
    what a restart cut off was started again. ``quiet``: nothing may be sent now.
    ``away``: whether a device (its hash) is off the tailnet, asked in a worker."""

    def __init__(self, access: Access, source: Source, pusher: Pusher, file: Path, *,
                 ready: Callable[[], bool], quiet: Callable[[], bool],
                 away: Callable[[str], bool] = lambda _device: False,
                 clock: Callable[[], float] = time.time) -> None:
        self._access = access
        self._source = source
        self._pusher = pusher
        self._file = file
        self._ready = ready
        self._quiet = quiet
        self._away = away
        self._clock = clock
        self._rows: dict[str, Row] | None = None     # None: not read yet
        self._written: dict | None = None
        self._reading = asyncio.Lock()
        self._writing = asyncio.Lock()
        self._task: asyncio.Task | None = None
        self._said = ""
        # In memory only. After a start all of it begins anew.
        self._stood: dict[str, _Stood] = {}
        self._looked_at: float | None = None         # the moment the last look was about
        self._looked_until = 0.0
        self._rush_until = 0.0
        self._prune_from = 0.0
        self._shown: dict[tuple[str, str], float] = {}
        self._told: dict[tuple[str, str], tuple[float, float | None]] = {}
        self._trouble: dict[str, _Trouble] = {}

    # --- The loop ---

    def start(self) -> None:
        if self._task is None:
            self._task = asyncio.create_task(self._run(), name="app pings")

    async def stop(self) -> None:
        """What is on its way is dropped, and is still due after the start."""
        if self._task is not None:
            self._task.cancel()
            await asyncio.wait({self._task}, timeout=STOP_SECS)

    async def _run(self) -> None:
        while True:
            try:
                await self.look()
                self._say("")
            except Exception as exc:
                self._say(type(exc).__name__)
            await asyncio.sleep(LOOK_SECS)

    def _say(self, trouble: str) -> None:
        """Once, and not at every look."""
        if trouble and trouble != self._said:
            log.warning("App pings: a look failed (%s)", trouble)
        self._said = trouble

    async def look(self) -> None:
        """What is new, for each device that has pings on."""
        try:
            devices = [d for d in self._access.devices() if d.push is not None]
        except DevicesUnreadable:
            return      # who has them on is not known, so no marks go either
        rows = await self._load()
        for gone in rows.keys() - {d.id for d in devices}:
            self._forget(gone)
        if not devices or not self._ready():
            self._stood.clear()
            self._shown.clear()
            self._looked_at = None
            await self._save()
            return
        world, places = await self._source.ask(lambda w: (w, w.places()), usage=False)
        self._watch(places, world.now)
        quiet = self._quiet()
        # One that does not answer holds up no other.
        ends = await asyncio.gather(*(self._serve(d, world, places, quiet) for d in devices), return_exceptions=True)
        # Before the file: a disk that refuses is not a gap in the looks, and as one
        # it would keep every place from settling.
        self._looked_until = self._clock()
        await self._save()
        for end in ends:
            if isinstance(end, BaseException):
                raise end

    def _watch(self, places: list[Place], now: float) -> None:
        """Since when each place stands there."""
        back = self._looked_at is not None and now < self._looked_at
        if self._looked_at is None or back or now - self._looked_until > GAP_SECS:
            self._stood.clear()
            self._rush_until = now + SETTLE_OLD_SECS
            self._prune_from = now + PRUNE_AFTER_SECS
        if back:
            self._trouble.clear()
            self._shown.clear()
            self._told.clear()
        self._looked_at = now
        stood: dict[str, _Stood] = {}
        for place in places:
            at = place.newest.at
            new = (at, place.asks and place.asks.at, place.asks is not None)
            was = self._stood.get(place.id)
            if was is None:
                old = at is None or now - at > OLD_SECS or now < self._rush_until
                stood[place.id] = _Stood(now, SETTLE_OLD_SECS if old else SETTLE_SECS, new, now)
            else:
                stood[place.id] = was if was.now == new else replace(was, now=new, now_since=now)
        self._stood = stood
        self._shown = {k: at for k, at in self._shown.items() if now - at < SHOWN_SECS}
        self._told = {k: told for k, told in self._told.items() if now - told[0] < SAME_TURN_SECS}

    # --- One device ---

    async def _serve(self, device: Device, world: World, places: list[Place], quiet: bool) -> None:
        rows, now = self._rows, world.now
        assert rows is not None
        if device.id not in rows:
            rows[device.id] = Row(marks={p.id: dealt_with(p, None) for p in places})
            return
        row = rows[device.id]
        new = self._find_due(device, row, places, now)
        self._prune(row, {p.id for p in places}, now)
        urgent = [d for d in new if d.settled and d.place.urgent]
        ripe = [d for d in new if d.settled and not d.place.urgent]
        if quiet:
            row.held = row.held or bool(ripe)
        # By itself and never in a count, and what quiet hours held stays held.
        for one in sorted(urgent, key=lambda d: d.news.at or 0):
            if not self._may_try(device, [one]):
                return
            told = await self._source.run(_one, world, one, True)
            if not await self._send(device, row, [one], told, world, places):
                return
        if quiet:
            return
        if not new:
            row.held = False
            self._trouble.pop(device.id, None)
        if not ripe or not self._may_try(device, ripe):
            return
        units = {d.place.root for d in ripe}
        if len(units) > (1 if row.held else MANY):
            told = await self._source.run(_count, world, ripe)
            if not await self._send(device, row, ripe, told, world, places):
                return
        else:
            for one in sorted(ripe, key=lambda d: d.news.at or 0):
                told = await self._source.run(_one, world, one, self._sounds(device, one.place, now))
                if not await self._send(device, row, [one], told, world, places):
                    return
        row.held = False

    def _find_due(self, device: Device, row: Row, places: list[Place], now: float) -> list[_Due]:
        only_asks, found = device.pings == ONLY_ASKS, []
        for place in places:
            mark = row.marks.get(place.id)
            if back := _back_from_later(place, mark):
                mark = row.marks[place.id] = back
            news, stood = due(place, mark, only_asks), self._stood[place.id]
            if news is None:
                # What this device does not want to hear of is dealt with as well,
                # or all of it would come the moment it wants to.
                if only_asks and due(place, mark, False):
                    row.marks[place.id] = dealt_with(place, mark)
            elif self._shown.get((device.hash, place.id), 0) >= stood.now_since:
                row.marks[place.id] = dealt_with(place, mark)
            else:
                found.append(_Due(place, news, now - stood.since >= stood.needs))
        return found

    def _prune(self, row: Row, here: set[str], now: float) -> None:
        """An item can be away for a while and come back with the same moment: a
        session that works, git that can't answer, an Undo. So it goes by how long
        the place is gone, and never by how old its moment is."""
        for id_, mark in list(row.marks.items()):
            if id_ in here:
                if mark.gone_at is not None:
                    row.marks[id_] = replace(mark, gone_at=None)
            elif mark.gone_at is None or mark.gone_at > now:
                row.marks[id_] = replace(mark, gone_at=now)
            elif now >= self._prune_from and now - mark.gone_at > (
                    KEEP_TIMELESS_SECS if mark.at is None else KEEP_SECS):
                del row.marks[id_]

    def _sounds(self, device: Device, place: Place, now: float) -> bool:
        told = self._told.get((device.id, place.id))
        return not (told and place.turn_at is not None and told[1] == place.turn_at
                    and now - told[0] < SAME_TURN_SECS)

    # --- Sending ---

    def _may_try(self, device: Device, new: list[_Due]) -> bool:
        push, trouble = device.push, self._trouble.get(device.id)
        if push is None or self._access.settles_in(push) > 0:
            return False
        if trouble is None or trouble.endpoint != push.endpoint:
            self._trouble.pop(device.id, None)
            return True
        if trouble.gave_up_on is not None:
            return not _names(new) <= trouble.gave_up_on
        return self._clock() >= trouble.again_at

    async def _send(self, device: Device, row: Row, new: list[_Due], told: dict,
                    world: World, places: list[Place]) -> bool:
        """Whether the push service took it. Only then the marks move."""
        push = await self._source.run(self._access.push_of, device.hash)
        if push is None or device.push is None or push.endpoint != device.push.endpoint:
            return False        # turned off, forgotten or moved a moment ago
        away = await asyncio.to_thread(self._away, device.hash)
        message = _fitting({
            "v": 1, "id": secrets.token_urlsafe(12), "at": world.now, **told, "open": [p.id for p in places],
        }, TURN_ON if away else "")
        try:
            outcome = (await self._pusher.send(push, message, ttl=TTL_SECS)).outcome
        except (BadAddress, NoKey) as exc:
            # Neither says anything about the phone. The first one stays as it is.
            outcome = "refused" if isinstance(exc, BadAddress) else "unreachable"
        if outcome == "taken":
            self._trouble.pop(device.id, None)
            for one in new:
                row.marks[one.place.id] = dealt_with(one.place, row.marks.get(one.place.id))
                self._told[device.id, one.place.id] = (world.now, one.place.turn_at)
            await self._save()
            return True
        if outcome == "gone":
            await self._gone(device, push)
        else:
            self._failed(device, push, new, refused=outcome == "refused")
        return False

    async def _gone(self, device: Device, push: Push) -> None:
        try:
            if await self._source.run(self._access.drop_push, device.hash, push.endpoint):
                self._forget(device.id)
                return
        except (OSError, DevicesUnreadable) as exc:
            log.warning("App pings: an address that is gone could not be dropped (%s)", type(exc).__name__)
        # Not believed of an address this new (``access.NEW_SECS``).
        self._trouble[device.id] = _Trouble(push.endpoint, False, 0, self._clock() + WAITS[0])

    def _failed(self, device: Device, push: Push, new: list[_Due], *, refused: bool) -> None:
        was = self._trouble.get(device.id)
        tries = was.tries if was is not None and was.refused == refused else 0
        wait = WAITS[tries] if tries < len(WAITS) else WAIT_LAST_SECS
        self._trouble[device.id] = _Trouble(
            push.endpoint, refused, tries + 1, self._clock() + wait,
            _names(new) if refused and tries >= len(WAITS) else None)

    # --- What the rest of the server tells ---

    def seen(self, device: str, thread_id: str, at: float) -> None:
        """This device (its hash) got a session as it was at ``at``. A phone that is
        locked stops asking, so it had this on its screen."""
        key = (device, thread_id)
        self._shown[key] = max(at, self._shown.get(key, 0))

    async def off(self, device_id: str) -> None:
        """Turned off. With the next on it starts anew."""
        await self._load()
        self._forget(device_id)
        await self._save()

    def _forget(self, device_id: str) -> None:
        if self._rows is not None:
            self._rows.pop(device_id, None)
        self._trouble.pop(device_id, None)

    # --- The file ---

    async def _load(self) -> dict[str, Row]:
        async with self._reading:
            if self._rows is None:
                self._rows = await self._source.run(self._read)
                self._written = _plain(self._rows)
            return self._rows

    def _read(self) -> dict[str, Row]:
        """Runs in a worker. What can't be read is like a device that is new."""
        try:
            raw = json.loads(self._file.read_text(encoding="utf-8"))
            return {str(id_): Row(row["held"] is True, {
                str(place): Mark(None if at is None else float(at), asked is True,
                                 None if gone_at is None else float(gone_at))
                for place, (at, asked, gone_at) in row["marks"].items()
            }) for id_, row in raw["devices"].items()}
        except FileNotFoundError:
            return {}
        except (OSError, ValueError, KeyError, TypeError, AttributeError) as exc:
            log.warning("App pings: what was told already could not be read (%s), so what stands in the Inbox "
                        "now counts as told", type(exc).__name__)
            return {}

    async def _save(self) -> None:
        """Only when something changed. One that fails is tried again at the next
        look: what is in memory is what counts until then."""
        async with self._writing:
            if self._rows is None:
                return
            rows = _plain(self._rows)
            if rows == self._written:
                return
            await self._source.run(lambda: atomic_write_json(self._file, {"version": 1, "devices": rows}, indent=None))
            self._written = rows


def _plain(rows: dict[str, Row]) -> dict:
    return {id_: {"held": row.held, "marks": {
        place: [mark.at, mark.asked, mark.gone_at] for place, mark in row.marks.items()
    }} for id_, row in rows.items()}


def _names(new: Iterable[_Due]) -> frozenset[tuple[str, float | None]]:
    return frozenset((d.place.id, d.news.at) for d in new)


# --- What a ping says. Only app/public/worker.js reads this. ---


def _one(world: World, one: _Due, sound: bool) -> dict[str, Any]:
    """Runs in a worker: the text can come from the event log."""
    title, body = world.told(one.news)
    thread = one.place.thread_id
    return {"title": one_line(title, TITLE_CHARS), "body": one_line(body, BODY_CHARS), "tag": one.place.id,
            "to": f"#/thread/{thread}" if thread else "#/", "sound": sound}


def _count(world: World, new: list[_Due]) -> dict[str, Any]:
    first: dict[str, _Due] = {}
    for one in sorted(new, key=lambda d: d.news.at or 0, reverse=True):
        first.setdefault(one.place.root, one)
    lines = [one_line(world.told(one.news)[0], TITLE_CHARS) for one in list(first.values())[:MANY]]
    if more := len(first) - len(lines):
        lines.append(f"and {more} more")
    return {"title": f"{len(first)} new in the Inbox", "body": "\n".join(lines), "tag": COUNT_TAG, "to": "#/",
            "sound": True, "places": [d.place.id for d in new]}


def _fitting(message: dict[str, Any], last_line: str = "") -> dict[str, Any]:
    """Everything in one ping. A list is left out whole and never cut: the page
    would take away what is missing from it. ``last_line`` stays whatever goes."""
    text = message["body"]

    def with_text(body: str) -> dict[str, Any]:
        return message | {"body": "\n".join(filter(None, (body, last_line)))}

    for name in ("open", "places"):
        if fits(with_text(text)):
            return with_text(text)
        message = {k: v for k, v in message.items() if k != name}
    while not fits(with_text(text)) and text:
        text = text[:len(text) // 2]
    return with_text(text)
