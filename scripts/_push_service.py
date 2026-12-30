"""A push service and a browser of our own, for ``test_app_push.py``,
``test_app_server.py`` and a test browser. Only on this machine: no test sends
anything to a real push service.

It opens a ping with code of its own, written from the RFCs with the standard
library where that is possible. Nothing here may come from
``bot/app_server/push.py``, or the sender would check itself.
"""

from __future__ import annotations

import asyncio
import base64
import contextlib
import datetime
import hashlib
import hmac
import ipaddress
import json
import ssl
import time
from dataclasses import dataclass, field
from pathlib import Path

import aiohttp.web
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.asymmetric.utils import encode_dss_signature
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.x509.oid import NameOID


def text64(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).decode().rstrip("=")


def from64(text: str) -> bytes:
    return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))


def certificate(folder: Path) -> tuple[ssl.SSLContext, ssl.SSLContext]:
    """What the service shows, and what trusts it and nothing else."""
    key = ec.generate_private_key(ec.SECP256R1())
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "localhost")])
    now = datetime.datetime.now(datetime.timezone.utc)
    made = (x509.CertificateBuilder().subject_name(name).issuer_name(name).public_key(key.public_key())
            .serial_number(x509.random_serial_number())
            .not_valid_before(now - datetime.timedelta(days=1)).not_valid_after(now + datetime.timedelta(days=2))
            .add_extension(x509.SubjectAlternativeName(
                [x509.DNSName("localhost"), x509.IPAddress(ipaddress.ip_address("127.0.0.1"))]), critical=False)
            .add_extension(x509.BasicConstraints(ca=True, path_length=0), critical=True)
            .sign(key, hashes.SHA256()))
    cert, private = folder / "push-cert.pem", folder / "push-key.pem"
    cert.write_bytes(made.public_bytes(serialization.Encoding.PEM))
    private.write_bytes(key.private_bytes(
        serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()))
    shows = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    shows.load_cert_chain(cert, private)
    return shows, ssl.create_default_context(cafile=str(cert))


@dataclass
class Browser:
    """What a browser keeps of one subscription."""
    endpoint: str
    key: ec.EllipticCurvePrivateKey = field(default_factory=lambda: ec.generate_private_key(ec.SECP256R1()))
    auth: bytes = b"sixteen bytes ok"

    @property
    def point(self) -> bytes:
        return self.key.public_key().public_bytes(
            serialization.Encoding.X962, serialization.PublicFormat.UncompressedPoint)

    def told(self) -> dict:
        """What the page sends to the bot."""
        return {"endpoint": self.endpoint, "p256dh": text64(self.point), "auth": text64(self.auth)}

    def open(self, body: bytes) -> bytes:
        """The text in a ping, without its padding."""
        salt, size, length = body[:16], int.from_bytes(body[16:20], "big"), body[20]
        sender, sealed = body[21:21 + length], body[21 + length:]
        if len(sealed) > size:
            raise ValueError("more than one record")
        shared = self.key.exchange(ec.ECDH(), ec.EllipticCurvePublicKey.from_encoded_point(ec.SECP256R1(), sender))
        secret = hkdf(self.auth, shared, b"WebPush: info\x00" + self.point + sender, 32)
        text = AESGCM(hkdf(salt, secret, b"Content-Encoding: aes128gcm\x00", 16)).decrypt(
            hkdf(salt, secret, b"Content-Encoding: nonce\x00", 12), sealed, None).rstrip(b"\x00")
        if text[-1:] != b"\x02":
            raise ValueError("the last record does not end like one")
        return text[:-1]


def hkdf(salt: bytes, secret: bytes, info: bytes, length: int) -> bytes:
    """RFC 5869 for at most one block."""
    root = hmac.new(salt, secret, hashlib.sha256).digest()
    return hmac.new(root, info + b"\x01", hashlib.sha256).digest()[:length]


def signed_by(authorization: str) -> tuple[dict, dict, str]:
    """The header and the claims of a signature, and the key that made it.
    Raises when that key did not."""
    scheme, _, rest = authorization.partition(" ")
    parts = dict(part.strip().split("=", 1) for part in rest.split(","))
    head, claims, signature = parts["t"].split(".")
    raw = from64(signature)
    if scheme != "vapid" or len(raw) != 64:
        raise ValueError("not a signature of RFC 8292")
    ec.EllipticCurvePublicKey.from_encoded_point(ec.SECP256R1(), from64(parts["k"])).verify(
        encode_dss_signature(int.from_bytes(raw[:32], "big"), int.from_bytes(raw[32:], "big")),
        f"{head}.{claims}".encode(), ec.ECDSA(hashes.SHA256()))
    return json.loads(from64(head)), json.loads(from64(claims)), parts["k"]


@dataclass
class Ping:
    headers: dict[str, str]
    body: bytes
    path: str
    at: float


class PushService:
    """The first part of an address says what it answers: a status, or ``slow``."""

    def __init__(self, folder: Path) -> None:
        self._shows, self.trusts = certificate(folder)
        self.pings: list[Ping] = []
        self.heard = lambda _ping: None
        self.port = 0
        self._made = 0

    @property
    def host(self) -> str:
        """The way ``Pusher(hosts=...)`` takes it."""
        return f"localhost:{self.port}"

    def browser(self, answers: str = "201") -> Browser:
        self._made += 1
        return Browser(f"https://{self.host}/{answers}/made-up-{self._made}-{'x' * 40}")

    async def _take(self, request: aiohttp.web.Request) -> aiohttp.web.StreamResponse:
        ping = Ping({k.lower(): v for k, v in request.headers.items()}, await request.read(), request.path, time.time())
        self.pings.append(ping)
        self.heard(ping)
        says = request.path.split("/")[1]
        if says == "slow":
            await asyncio.sleep(60)
        if says == "half":      # a status, and then the line goes dead
            answer = aiohttp.web.StreamResponse(status=201, headers={"Content-Length": "1000"})
            await answer.prepare(request)
            await asyncio.sleep(60)
        more = {"Location": f"https://{self.host}/201/elsewhere"} if says.startswith("3") else {}
        return aiohttp.web.Response(status=int(says), headers=more, text="Words of the push service")

    @contextlib.asynccontextmanager
    async def running(self):
        app = aiohttp.web.Application()
        app.router.add_route("*", "/{any:.*}", self._take)
        runner = aiohttp.web.AppRunner(app, access_log=None, shutdown_timeout=0.1)
        await runner.setup()
        site = aiohttp.web.TCPSite(runner, "127.0.0.1", 0, ssl_context=self._shows)
        await site.start()
        self.port = runner.addresses[0][1]
        try:
            yield self
        finally:
            await runner.cleanup()
