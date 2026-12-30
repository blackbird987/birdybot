"""One ping to a device, over Web Push.

The browser on the device makes an address at its own push service (Google,
Mozilla, Microsoft or Apple), and the bot sends to that address. The text is
encrypted for the device (RFC 8291) and every ping has the same size, so the
push service sees neither what it says nor how long that is. It does see the
address, the time, this machine's internet address and the bot's public key.

The bot goes to an address that a device handed in, and a device can be lost. So
only the known push services are allowed, checked when an address is stored and
again before each send, with the same parser that sends. No redirect is followed
and nothing of an answer is read but its status.

An address like that also tells a device apart, so it never goes into a log, an
answer or an error. Neither does the private key.

The allowed hosts and the TLS context are arguments of ``Pusher``, so that a test
can hand in a push service of its own. There is no setting for them, on purpose.
"""

from __future__ import annotations

import asyncio
import base64
import contextvars
import ipaddress
import json
import logging
import os
import ssl
import threading
import time
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

import httpx
from cryptography.hazmat.primitives import hashes, hmac, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.asymmetric.utils import decode_dss_signature
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from bot.app_server.access import Push
from bot.fsutil import atomic_write_json

log = logging.getLogger(__name__)

# Chrome, Firefox, Edge and Safari. One that starts with a dot is the end of a
# name. Where each comes from is in docs/design/app-server.md.
HOSTS = (
    "fcm.googleapis.com", "updates.push.services.mozilla.com", ".notify.windows.com", ".push.apple.com",
)
ADDRESS_CHARS = 2048
AUTH_BYTES = 16
POINT_BYTES = 65

RECORD_BYTES = 4096
# Text and padding of every ping. A push service has to take a body of 4096
# bytes, and this leaves room for one that wraps it once more.
TEXT_BYTES = 2048

SEND_SECS = 8.0
# How long the push service keeps a test for a phone that is off.
TTL_SECS = 600
SIGNED_SECS = 12 * 3600     # 24 hours is the most (RFC 8292)


class BadAddress(Exception):
    """This subscription can't be used, in words for the owner. They can name the
    host and nothing else of the address."""


class NoKey(Exception):
    """The bot has no key to sign with, in words for the owner."""


@dataclass(frozen=True)
class Sent:
    """What the push service said. Only ``taken`` means that it has the ping, and
    that is not yet the phone. ``gone``: it no longer knows this address."""
    outcome: Literal["taken", "gone", "refused", "unreachable"]
    status: int | None = None


def b64(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def unb64(text: str) -> bytes:
    """Raises ``ValueError`` for anything else."""
    return base64.b64decode(text.rstrip("=") + "=" * (-len(text.rstrip("=")) % 4), altchars=b"-_", validate=True)


def _text(message: dict) -> bytes:
    return json.dumps(message, ensure_ascii=False, separators=(",", ":")).encode()


def fits(message: dict) -> bool:
    return len(_text(message)) <= TEXT_BYTES


def _hmac(key: bytes, data: bytes) -> bytes:
    made = hmac.HMAC(key, hashes.SHA256())
    made.update(data)
    return made.finalize()


def _point(key: ec.EllipticCurvePublicKey) -> bytes:
    return key.public_bytes(serialization.Encoding.X962, serialization.PublicFormat.UncompressedPoint)


def encrypt(text: bytes, *, device: bytes, auth: bytes, once: ec.EllipticCurvePrivateKey, salt: bytes,
            size: int) -> bytes:
    """The body of one ping (RFC 8291 with one record of RFC 8188).

    ``device`` and ``auth`` come from the device. ``once`` and ``salt`` are for
    this ping alone. The text is filled up to ``size`` bytes, and a longer one is
    a ``ValueError``: its length must never show.
    """
    if len(text) > size:
        raise ValueError(f"a ping holds {size} bytes at most")
    own = _point(once.public_key())
    shared = once.exchange(ec.ECDH(), ec.EllipticCurvePublicKey.from_encoded_point(ec.SECP256R1(), device))
    first = _hmac(_hmac(auth, shared), b"WebPush: info\0" + device + own + b"\1")
    root = _hmac(salt, first)
    key = _hmac(root, b"Content-Encoding: aes128gcm\0\1")[:16]
    nonce = _hmac(root, b"Content-Encoding: nonce\0\1")[:12]
    # 2 marks the end of the text in the last record.
    sealed = AESGCM(key).encrypt(nonce, text + b"\2" + bytes(size - len(text)), None)
    return salt + RECORD_BYTES.to_bytes(4, "big") + bytes([len(own)]) + own + sealed


# httpx writes the whole address of every request to its log, and httpcore the
# headers of the answer. `bot/app.py` turns both down, but this may not hang on that.
_sending: contextvars.ContextVar[bool] = contextvars.ContextVar("app_push_sending", default=False)


def _not_while_sending(_record: logging.LogRecord) -> bool:
    return not _sending.get()


for _name in ("httpx", "httpcore.connection", "httpcore.http11"):
    logging.getLogger(_name).addFilter(_not_while_sending)


class Pusher:
    """Sends pings, and holds the key they are signed with."""

    def __init__(self, key_file: Path, *, hosts: Sequence[str] = HOSTS, tls: ssl.SSLContext | None = None) -> None:
        """An entry of ``hosts`` can have a port. Every other address has none."""
        self._file = key_file
        self._hosts = tuple(hosts)
        self._tls = tls
        self._lock = threading.Lock()
        self._key: ec.EllipticCurvePrivateKey | None = None

    # --- The key ---

    def _signing_key(self) -> ec.EllipticCurvePrivateKey:
        """Made the first time somebody asks for it. Every device hangs on this
        one key, so a file that can't be read is never written over. Does disk
        work: call it off the loop."""
        with self._lock:
            if self._key is None:
                self._key = self._read_key() or self._new_key()
            return self._key

    def _read_key(self) -> ec.EllipticCurvePrivateKey | None:
        try:
            raw = unb64(json.loads(self._file.read_text(encoding="utf-8"))["private"])
            if len(raw) != 32:
                raise ValueError
            return ec.derive_private_key(int.from_bytes(raw, "big"), ec.SECP256R1())
        except FileNotFoundError:
            return None
        except (OSError, ValueError, KeyError, TypeError, AttributeError) as exc:
            log.warning("App push: the key could not be read (%s)", type(exc).__name__)
            raise NoKey("The bot can't read its key for notifications, so it sends none and changed nothing.") from None

    def _new_key(self) -> ec.EllipticCurvePrivateKey:
        key = ec.generate_private_key(ec.SECP256R1())
        try:
            atomic_write_json(self._file, {
                "version": 1, "private": b64(key.private_numbers().private_value.to_bytes(32, "big"))})
        except OSError as exc:
            log.warning("App push: the key could not be saved (%s)", type(exc).__name__)
            raise NoKey("The bot could not save its key for notifications, so there are none yet.") from None
        return key

    async def public_key(self) -> str:
        """What a browser needs to make an address that only this bot can use.
        Raises ``NoKey``."""
        return b64(_point((await asyncio.to_thread(self._signing_key)).public_key()))

    # --- Where to ---

    def check(self, push: Push) -> httpx.URL:
        """The address to send to. Raises ``BadAddress``."""
        address = push.endpoint
        if not (0 < len(address) <= ADDRESS_CHARS and address.isascii() and address.isprintable()
                and not set(address) & {" ", "\\"}):
            raise BadAddress("That is not an address of a push service.")
        try:
            url = httpx.URL(address)
            host, port = url.raw_host.decode("ascii"), url.port
        except (httpx.InvalidURL, ValueError):
            raise BadAddress("That is not an address of a push service.") from None
        if url.scheme != "https" or url.userinfo or not host or _is_ip(host):
            raise BadAddress("That is not an address of a push service.")
        if not self._knows(host, port):
            raise BadAddress(f"This browser uses a push service the bot does not know ({_place(host, port)[:100]}). "
                             "That is not your phone refusing it.")
        try:
            device, auth = unb64(push.p256dh), unb64(push.auth)
            if len(device) != POINT_BYTES or len(auth) != AUTH_BYTES:
                raise ValueError
            ec.EllipticCurvePublicKey.from_encoded_point(ec.SECP256R1(), device)
        except ValueError:
            raise BadAddress("The keys that came with this address are not right.") from None
        return url

    def _knows(self, host: str, port: int | None) -> bool:
        if port is not None:
            return _place(host, port) in self._hosts
        return any(host.endswith(known) and host != known if known.startswith(".") else host == known
                   for known in self._hosts)

    # --- Sending ---

    async def send(self, push: Push, message: dict, *, ttl: int = TTL_SECS) -> Sent:
        """One ping. ``ttl``: how many seconds the push service keeps it for a phone
        that is off. Raises ``BadAddress`` and ``NoKey``, and ``ValueError`` when
        the text does not fit. Takes ``SEND_SECS`` at most.

        It has no ``Topic``: Google keeps four messages with one for a phone that is
        off, and says nothing about which four (study/findings, 2026-12-30)."""
        url = self.check(push)
        body, signed, tls = await asyncio.to_thread(self._pack, push, url, message)
        quiet = _sending.set(True)
        status, trouble = None, ""
        try:
            async with (asyncio.timeout(SEND_SECS),
                        httpx.AsyncClient(follow_redirects=False, trust_env=False, verify=tls, timeout=None) as client,
                        client.stream("POST", url, content=body, headers={
                            "Authorization": signed, "TTL": str(ttl), "Urgency": "high",
                            "Content-Encoding": "aes128gcm", "Content-Type": "application/octet-stream",
                        }) as answer):
                status = answer.status_code
        except (TimeoutError, httpx.HTTPError, OSError) as exc:
            trouble = type(exc).__name__
        finally:
            _sending.reset(quiet)
        # An answer that broke off after its status is still an answer.
        if status is None:
            sent = Sent("unreachable")
        elif 200 <= status < 300:
            sent = Sent("taken", status)
        else:
            sent = Sent("gone" if status in (404, 410) else "refused", status)
        log.info("App push: %s (%s)", sent.outcome, status or trouble)
        return sent

    def _pack(self, push: Push, url: httpx.URL, message: dict) -> tuple[bytes, str, ssl.SSLContext]:
        """Runs in a worker: the key can come from the disk, and so do the
        certificates."""
        body = encrypt(
            _text(message),
            device=unb64(push.p256dh), auth=unb64(push.auth),
            once=ec.generate_private_key(ec.SECP256R1()), salt=os.urandom(16), size=TEXT_BYTES)
        if self._tls is None:
            self._tls = httpx.create_ssl_context(trust_env=False)
        return body, self._sign(url), self._tls

    def _sign(self, url: httpx.URL) -> str:
        """RFC 8292. There is no ``sub`` in it, which would be a way to reach
        whoever sends this: it is optional, and the push service is told nothing
        it does not need."""
        key = self._signing_key()
        claims = {"aud": f"https://{_place(url.raw_host.decode('ascii'), url.port)}",
                  "exp": int(time.time()) + SIGNED_SECS}
        text = ".".join(b64(json.dumps(part, separators=(",", ":")).encode())
                        for part in ({"typ": "JWT", "alg": "ES256"}, claims))
        r, s = decode_dss_signature(key.sign(text.encode(), ec.ECDSA(hashes.SHA256())))
        signature = b64(r.to_bytes(32, "big") + s.to_bytes(32, "big"))
        return f"vapid t={text}.{signature}, k={b64(_point(key.public_key()))}"


def _place(host: str, port: int | None) -> str:
    return host if port is None else f"{host}:{port}"


def _is_ip(host: str) -> bool:
    try:
        ipaddress.ip_address(host.strip("[]"))
    except ValueError:
        return False
    return True
