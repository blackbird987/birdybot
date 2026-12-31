"""Who gets in: one-time pairing codes, and the devices that used one.

A code is good for five minutes and one use, and a new one replaces the old.
Wrong tries are slowed down and never void a code: otherwise one bad guess would
send the owner back for a new one. Somebody who keeps guessing can still hold up
pairing, and only this tailnet reaches the port.

A code comes from ``/app pair``, from the bot's own machine (``pc_door.py``), or
from a device that is in already. Such a device is remembered on the one it added,
so that both can be forgotten together, and a code it opened is void as soon as it
is forgotten itself.

A device keeps a 256-bit random token. Here only its sha256 is stored, in
``config.APP_DEVICES_FILE``. A file that is there but cannot be read means that
nobody gets in, and that nothing overwrites it. Neither a code nor a token is
ever logged.

Where a device wants its pings is part of the device, so whatever ends a device
ends that too. It is a secret like the others: it never leaves this file but to
send.

Everything here is synchronous and guarded by one lock, so the web handlers on
the loop and the slash commands can share it.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import logging
import secrets
import threading
import time
from collections import deque
from collections.abc import Callable
from dataclasses import asdict, dataclass, field, replace
from pathlib import Path
from typing import NamedTuple

from bot.fsutil import atomic_write_json

log = logging.getLogger(__name__)

# Nothing in it looks like something else: no 0 and O, no 1, I and L, no U and V.
CODE_ALPHABET = "23456789ABCDEFGHJKMNPQRSTWXYZ"
CODE_LENGTH = 8
CODE_SECS = 300.0
TRIES = 10          # everybody together
TRIES_EACH = 5      # one address, so that a single bad one can't use up all of them
TRIES_SECS = 60.0
# Messages and taps from one device. Far above what a person sends, and low
# enough that a page gone wrong cannot start hundreds of turns.
SENDS = 20
SENDS_SECS = 60.0
# Codes one device can ask for. Each one is void again at the next.
CODES = 5
CODES_SECS = 300.0
# Test pings one device can ask for, and only for itself.
TESTS = 5
TESTS_SECS = 300.0
# Google can say that it does not know an address it has only just made, or take
# a ping for it and lose it (study/findings, 2026-12-30). So a ping waits until
# an address is SETTLE_SECS old, and "gone" is not believed before NEW_SECS.
SETTLE_SECS = 5.0
NEW_SECS = 60.0

# What a device wants pings about.
EVERYTHING, ONLY_ASKS = "all", "asks"
PINGS = (EVERYTHING, ONLY_ASKS)

# Where a code was asked for.
DISCORD, APP, PC = "discord", "app", "pc"

MAX_DEVICES = 10
UNUSED_SECS = 90 * 86400.0
# How often "last seen" is written. The clock of a device moves in memory.
SEEN_EVERY_SECS = 3600.0
NAME_CHARS = 40


class DevicesUnreadable(Exception):
    """The device file is there and cannot be read. Nobody gets in."""


class TooManyTries(Exception):
    def __init__(self, retry_after: int) -> None:
        super().__init__("too many tries")
        self.retry_after = retry_after


class DevicesFull(Exception):
    """There are ``MAX_DEVICES`` already."""


class NotPaired(Exception):
    """The device that asks is no longer paired."""


class LastDevice(Exception):
    """Nobody would be left to open the app."""


class AppProblem(Exception):
    """Why a code or a device cannot be had, in words for the owner. They are
    read in Discord and in the app, so they fit both."""


@dataclass(frozen=True)
class Offer:
    """A code for one more device."""
    code: str
    link: str
    until: float
    outdated: bool     # the app is being built again right now
    note: str = ""     # what this link can't do, and what to switch on for it


@dataclass(frozen=True)
class Push:
    """What a browser hands out to be pinged on: an address at its push service
    and the keys to encrypt with. Whoever has it can tell the device apart, so
    none of it shows when it is printed."""
    endpoint: str = field(repr=False)
    p256dh: str = field(repr=False)
    auth: str = field(repr=False)
    since: float = 0.0      # when it was stored here


@dataclass(frozen=True)
class Device:
    name: str
    hash: str           # sha256 of the token, hex
    created_at: float
    last_seen_at: float
    # The hash of the device whose code let this one in, and what that one was
    # called then. Empty when the code came from Discord or from this machine:
    # a word in here would make the whole list unreadable.
    added_by: str = ""
    added_by_name: str = ""
    push: Push | None = field(default=None, repr=False)
    pings: str = EVERYTHING     # one of PINGS

    @property
    def id(self) -> str:
        """What the app calls it. The hash itself never leaves this machine."""
        return _digest(f"own-app device {self.hash}")[:16]


class Paired(NamedTuple):
    token: str
    name: str
    added_by: str       # the name of the device whose code it was, or ""
    source: str = DISCORD   # or APP or PC
    id: str = ""        # what the app calls the new one
    by_id: str = ""     # and the one whose code it was
    code_id: str = ""   # tells one code from another and is no part of it
    alone: bool = False     # no other device is in, so nobody has to hear of it


class Forgotten(NamedTuple):
    """The names of who is out, and of who those had added and is still in."""
    gone: list[str]
    left: list[str]
    ids: list[str]                # of who is out


class _Code(NamedTuple):
    digest: str
    until: float
    by: str             # the hash of the device that asked for it, or ""
    # Only here, in memory. In the list of devices an earlier version would not
    # know them and refuse the whole list.
    source: str
    id: str


def with_added(device: Device, devices: list[Device]) -> list[Device]:
    """This one, and every one it let in, also through another."""
    found = [device]
    for known in found:
        found += [d for d in devices if d.added_by == known.hash and d not in found]
    return found


def _without(devices: list[Device], gone: set[str]) -> list[Device]:
    """The others. One that was added by a device that goes hangs on whoever had
    added that one from then on, so that a gap never hides who is behind it."""
    added_by = {d.hash: d.added_by for d in devices}

    def still_there(hash_: str) -> str:
        seen: set[str] = set()
        while hash_ in gone and hash_ not in seen:
            seen.add(hash_)
            hash_ = added_by.get(hash_, "")
        return "" if hash_ in gone else hash_

    return [replace(d, added_by=still_there(d.added_by)) for d in devices if d.hash not in gone]


def _digest(text: str) -> str:
    # A header can hold bytes that are no text, and those must not raise here.
    return hashlib.sha256(text.encode("utf-8", "surrogatepass")).hexdigest()


def _same(a: str, b: str) -> bool:
    return hmac.compare_digest(a.encode("ascii"), b.encode("ascii"))


def tidy_code(raw: str) -> str:
    """What was typed, without the spaces, dashes and small letters."""
    return "".join(c for c in raw.upper() if c.isascii() and c.isalnum())


def tidy_name(raw: str) -> str:
    # Backticks and markup would break out of the line /app devices shows it in.
    kept = "".join(c if c.isalnum() or c in " .-_()'" else " " for c in raw)
    return " ".join(kept.split())[:NAME_CHARS].strip() or "Phone"


def anybody_paired(path: Path) -> bool:
    """Whether the app is in use. Reads only, and a file it can't read is a no."""
    try:
        return any(time.time() - d.last_seen_at <= UNUSED_SECS for d in Access(path)._read())
    except DevicesUnreadable:
        return False


class Pace:
    """So many times in so many seconds. Raises ``TooManyTries`` past that."""

    def __init__(self, times: int, secs: float, clock: Callable[[], float]) -> None:
        self._times, self._secs, self._clock = times, secs, clock
        self._taken: deque[float] = deque()

    def take(self) -> None:
        now = self._clock()
        while self._taken and now - self._taken[0] >= self._secs:
            self._taken.popleft()
        if len(self._taken) >= self._times:
            raise TooManyTries(max(1, int(self._taken[0] + self._secs - now) + 1))
        self._taken.append(now)


class Access:
    def __init__(self, path: Path, *, clock: Callable[[], float] = time.time) -> None:
        self._path = path
        self._clock = clock
        self._lock = threading.RLock()
        self._devices: list[Device] | None = None   # None: not read yet
        self._saved_seen: dict[str, float] = {}
        self._code: _Code | None = None
        self._tries: deque[tuple[float, str]] = deque()   # (when, who)
        self._sends: dict[str, Pace] = {}            # by the device's hash
        self._codes: dict[str, Pace] = {}
        self._tests: dict[str, Pace] = {}

    # --- The file ---

    def _load(self) -> list[Device]:
        if self._devices is None:
            self._devices = self._read()
            self._saved_seen = {d.hash: d.last_seen_at for d in self._devices}
        self._drop_unused()
        return self._devices

    def _read(self) -> list[Device]:
        try:
            raw = json.loads(self._path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return []
        except (OSError, ValueError) as exc:
            raise DevicesUnreadable(type(exc).__name__) from None
        try:
            return [
                Device(name=str(d["name"]), hash=_checked_hash(d["hash"]),
                       created_at=float(d["created_at"]), last_seen_at=float(d["last_seen_at"]),
                       added_by=_checked_hash(d["added_by"]) if d.get("added_by") else "",
                       added_by_name=str(d.get("added_by_name", "")), push=_push_in(d),
                       pings=d["pings"] if d.get("pings") in PINGS else EVERYTHING)
                for d in raw["devices"]
            ]
        except (KeyError, TypeError, ValueError) as exc:
            raise DevicesUnreadable(type(exc).__name__) from None

    def _save(self, devices: list[Device]) -> None:
        """Write first: what could not be saved did not happen."""
        atomic_write_json(self._path, {"version": 1, "devices": [asdict(d) for d in devices]})
        self._devices = devices
        self._saved_seen = {d.hash: d.last_seen_at for d in devices}

    def _drop_unused(self) -> None:
        devices = self._devices or []
        now = self._clock()
        gone = {d.hash for d in devices if now - d.last_seen_at > UNUSED_SECS}
        if not gone:
            return
        kept = _without(devices, gone)
        self._void_code_of(gone)
        try:
            self._save(kept)
        except OSError as exc:
            log.warning("App devices: could not save (%s)", type(exc).__name__)
            self._devices = kept

    # --- Codes ---

    def new_code(self, by: str = "", *, source: str = DISCORD, id_: str = "") -> str:
        """A fresh code, in place of an older one. ``by`` is the device that asks
        (its hash), or nothing when the owner asks somewhere else. Raises
        ``DevicesFull``, ``DevicesUnreadable`` and ``NotPaired``."""
        with self._lock:
            devices = self._load()
            # It can have been forgotten since its request came in.
            if by and not any(d.hash == by for d in devices):
                raise NotPaired
            if len(devices) >= MAX_DEVICES:
                raise DevicesFull
            code = "".join(secrets.choice(CODE_ALPHABET) for _ in range(CODE_LENGTH))
            self._code = _Code(_digest(code), self._clock() + CODE_SECS, by, source, id_)
            return code

    def count_code(self, device: str) -> None:
        """One more code for this device. Raises ``TooManyTries``."""
        with self._lock:
            self._codes.setdefault(device, Pace(CODES, CODES_SECS, self._clock)).take()

    def code_until(self) -> float | None:
        """Until when the open code is good, or None without one."""
        with self._lock:
            return self._code.until if self._code is not None and self._clock() < self._code.until else None

    def code_open(self) -> bool:
        return self.code_until() is not None

    def _void_code_of(self, gone: set[str]) -> None:
        if self._code is not None and self._code.by in gone:
            self._code = None

    def drop_code(self) -> None:
        with self._lock:
            self._code = None

    def _take_try(self, who: str) -> None:
        """One more try. Raises ``TooManyTries`` past the limit of everybody
        together, or past the part of it that one address can use up."""
        now = self._clock()
        while self._tries and now - self._tries[0][0] >= TRIES_SECS:
            self._tries.popleft()
        own = [at for at, by in self._tries if by == who]
        since = own[0] if len(own) >= TRIES_EACH else self._tries[0][0] if len(self._tries) >= TRIES else None
        if since is not None:
            raise TooManyTries(max(1, int(since + TRIES_SECS - now) + 1))
        self._tries.append((now, who))

    def redeem(self, code: str, name: str, who: str = "") -> Paired | None:
        """The token and the name for the right code, or None. The token is not
        kept. ``who`` is the address that asks, and only counts tries.

        Raises ``TooManyTries``, ``DevicesFull``, ``DevicesUnreadable`` and
        ``OSError`` when the device could not be saved. The code stays good
        after those.
        """
        with self._lock:
            self._take_try(who)
            now = self._clock()
            right = _same(_digest(tidy_code(code)), self._code.digest if self._code else _digest(""))
            if not right or not self.code_open():
                return None
            devices = self._load()
            if self._code is None:
                return None     # who asked for it was too long unused, and went just now
            if len(devices) >= MAX_DEVICES:
                raise DevicesFull
            by, source, code_id = self._code.by, self._code.source, self._code.id
            by_name, by_id = next(((d.name, d.id) for d in devices if d.hash == by), ("", ""))
            token = secrets.token_urlsafe(32)
            name = self._free_name(tidy_name(name), devices)
            new = Device(name, _digest(token), now, now, by, by_name)
            self._save([*devices, new])
            self._code = None
            return Paired(token, name, by_name, source, new.id, by_id, code_id, alone=not devices)

    @staticmethod
    def _free_name(name: str, devices: list[Device]) -> str:
        taken = {d.name.lower() for d in devices}
        free, n = name, 2
        while free.lower() in taken:
            free, n = f"{name} {n}", n + 1
        return free

    # --- Devices ---

    def check(self, token: str) -> str | None:
        """Which device this token lets in (its hash), or None. Reads the file
        only once."""
        digest = _digest(token)
        with self._lock:
            try:
                devices = self._load()
            except DevicesUnreadable:
                return None
            # All of them, so the time says nothing about which one it was.
            found = [i for i, d in enumerate(devices) if _same(d.hash, digest)]
            if not found:
                return None
            devices[found[0]] = replace(devices[found[0]], last_seen_at=self._clock())
            return digest

    def id_of(self, device: str) -> str:
        """The id of the one with this hash, or nothing when it was forgotten."""
        with self._lock:
            return next((d.id for d in self._load() if d.hash == device), "")

    def count_send(self, device: str) -> None:
        """One more message or tap from this device. Raises ``TooManyTries``."""
        with self._lock:
            self._sends.setdefault(device, Pace(SENDS, SENDS_SECS, self._clock)).take()

    def count_test(self, device: str) -> None:
        """One more test ping for this device. Raises ``TooManyTries``."""
        with self._lock:
            self._tests.setdefault(device, Pace(TESTS, TESTS_SECS, self._clock)).take()

    # --- Where the pings go ---

    def push_of(self, device: str) -> Push | None:
        """Raises ``DevicesUnreadable``."""
        with self._lock:
            return next((d.push for d in self._load() if d.hash == device), None)

    def set_push(self, device: str, push: Push, pings: str | None = None) -> None:
        """This device can be pinged there from now on, and no other one is: a phone
        that is paired again keeps its address, and would get everything twice.
        Without ``pings`` it goes on getting what it got.

        Raises ``NotPaired`` when it was forgotten since its request came in,
        ``DevicesUnreadable``, and ``OSError`` when it could not be saved."""
        with self._lock:
            devices = self._load()
            if not any(d.hash == device for d in devices):
                raise NotPaired
            self._save([
                replace(d, push=replace(push, since=self._since(d, push)), pings=pings or d.pings)
                if d.hash == device
                else replace(d, push=None) if d.push is not None and d.push.endpoint == push.endpoint
                else d for d in devices])

    def _since(self, device: Device, push: Push) -> float:
        """The same address does not get young again by another setting."""
        known = device.push
        return known.since if known is not None and known.endpoint == push.endpoint else self._clock()

    def turn_off(self, device: str) -> None:
        """The device itself wants no more pings, however new its address is. What it
        wanted them about is kept for the next time. Raises like ``set_push``."""
        with self._lock:
            devices = self._load()
            if not any(d.hash == device for d in devices):
                raise NotPaired
            if any(d.hash == device and d.push is not None for d in devices):
                self._save([replace(d, push=None) if d.hash == device else d for d in devices])

    def settles_in(self, push: Push) -> float:
        """How many seconds to wait before a ping to this address."""
        return min(SETTLE_SECS, max(0.0, push.since + SETTLE_SECS - self._clock()))

    def drop_push(self, device: str, endpoint: str) -> bool:
        """The push service says that it does not know this address. False when
        that is not believed yet, or when the device has a newer one by now.
        Raises ``DevicesUnreadable``, and ``OSError`` when it could not be saved."""
        with self._lock:
            devices = self._load()
            push = next((d.push for d in devices if d.hash == device), None)
            if push is None or push.endpoint != endpoint or 0 <= self._clock() - push.since < NEW_SECS:
                return False
            self._save([replace(d, push=None) if d.hash == device else d for d in devices])
            return True

    def save_seen(self) -> None:
        """Write "last seen", at most once an hour for each device. Does disk
        work: call it off the loop."""
        with self._lock:
            devices = self._devices or []
            if any(d.last_seen_at - self._saved_seen.get(d.hash, 0) >= SEEN_EVERY_SECS for d in devices):
                try:
                    self._save(list(devices))
                except OSError as exc:
                    log.warning("App devices: could not save (%s)", type(exc).__name__)

    def devices(self) -> list[Device]:
        with self._lock:
            return list(self._load())

    def forget(self, name: str) -> Forgotten | None:
        """By its name, for the owner in Discord. None when there is none."""
        return self._forget(lambda d: d.name.lower() == name.strip().lower())

    def forget_id(self, id_: str, *, with_those_it_added: bool) -> Forgotten | None:
        """For the app. Raises ``LastDevice`` when nobody would be left: only
        Discord can let somebody in after that."""
        return self._forget(lambda d: d.id == id_, all_it_added=with_those_it_added, keep_one=True)

    def _forget(self, is_it: Callable[[Device], bool], *, all_it_added: bool = False,
                keep_one: bool = False) -> Forgotten | None:
        with self._lock:
            devices = self._load()
            device = next(filter(is_it, devices), None)
            if device is None:
                return None
            added = with_added(device, devices)
            out = added if all_it_added else [device]
            gone = {d.hash for d in out}
            kept = _without(devices, gone)
            if keep_one and not kept:
                raise LastDevice
            self._save(kept)
            self._void_code_of(gone)
            return Forgotten([d.name for d in out], [d.name for d in added if d.hash not in gone],
                             [d.id for d in out])

    def wanted(self) -> bool:
        """Whether anybody could use a listener now. Raises ``DevicesUnreadable``."""
        with self._lock:
            return bool(self._load()) or self.code_open()


def _checked_hash(value: object) -> str:
    text = str(value)
    if len(text) != 64 or not all(c in "0123456789abcdef" for c in text):
        raise ValueError("not a sha256")
    return text


def _push_in(device: dict) -> Push | None:
    """A damaged one only means that this device gets no pings. It must not lock
    everybody out, like the rest of the file does."""
    raw = device.get("push")
    if raw is None:
        return None
    try:
        parts = [raw[name] for name in ("endpoint", "p256dh", "auth")]
        if all(isinstance(part, str) and part for part in parts):
            return Push(*parts, since=float(raw.get("since", 0)))
    except (KeyError, TypeError, ValueError, AttributeError):
        pass
    log.warning("App devices: a place for pings can't be read, so that device gets none")
    return None
