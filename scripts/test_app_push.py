"""Regression test for the pings to a device (bot/app_server/push.py).

Pinned here: the encryption against the example in the RFC, that every ping has
one size, what a push service gets to see, which addresses the bot will never
send to, and that its key is made once and never written over.

The push service is invented (``_push_service.py``), on this machine, and opens
the pings with code of its own. Nothing here goes to a real one.

Run:  python scripts/test_app_push.py            exit 0 = all pass
"""

from __future__ import annotations

import _bootstrap  # noqa: F401

import asyncio
import json
import logging
import shutil
import socket
import stat
import sys
import tempfile
import time
import traceback
from dataclasses import replace
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from cryptography.hazmat.primitives.asymmetric import ec  # noqa: E402

from _push_service import Browser, PushService, from64, signed_by, text64  # noqa: E402

from bot.app_server import push as push_mod  # noqa: E402
from bot.app_server.access import Push  # noqa: E402
from bot.app_server.push import HOSTS, BadAddress, NoKey, Pusher, Sent, encrypt  # noqa: E402

TMP = Path(tempfile.mkdtemp(prefix="app_push_"))
FAILS: list[str] = []
SEEN: list[str] = []


def check(cond: object, label: str, detail: object = "") -> None:
    print(f"  {'PASS' if cond else 'FAIL'}  {label}")
    if not cond:
        if detail != "":
            print(f"        {detail!r}"[:1500])
        FAILS.append(label)


def push(browser: Browser) -> Push:
    return Push(**browser.told())


def refused(pusher: Pusher, one: Push) -> str:
    """Why this address is not taken, or nothing when it is."""
    try:
        pusher.check(one)
    except BadAddress as exc:
        return str(exc)
    return ""


# --- The example in RFC 8291, section 5 and appendix A ---------------------

RFC = {
    "text": "V2hlbiBJIGdyb3cgdXAsIEkgd2FudCB0byBiZSBhIHdhdGVybWVsb24",
    "as_private": "yfWPiYE-n46HLnH0KqZOF1fJJU3MYrct3AELtAQ-oRw",
    "ua_public": "BCVxsr7N_eNgVRqvHtD0zTZsEc6-VV-JvLexhqUzORcxaOzi6-AYWXvTBHm4bjyPjs7Vd8pZGH6SRpkNtoIAiw4",
    "ua_private": "q1dXpw3UpT5VOmu_cf_v6ih07Aems3njxI-JWgLcM94",
    "salt": "DGv6ra1nlYgDCS1FRnbzlw",
    "auth": "BTBZMqHH6r4Tts7J_aSIgg",
    "body": ("DGv6ra1nlYgDCS1FRnbzlwAAEABBBP4z9KsN6nGRTbVYI_c7VJSPQTBtkgcy27mlmlMoZIIgDll6e3vCYLocInmYWAmS6TlzAC8wEqKK6PBru3jl7A_yl95bQpu6cVPT"
             "pK4Mqgkf1CXztLVBSt2Ks3oZwbuwXPXLWyouBWLVWGNWQexSgSxsj_Qulcy4a-fN"),
}


def test_the_example() -> None:
    print("\nThe example in RFC 8291")
    text = from64(RFC["text"])
    check(text == b"When I grow up, I want to be a watermelon", "it is the example")
    body = encrypt(text, device=from64(RFC["ua_public"]), auth=from64(RFC["auth"]),
                   once=ec.derive_private_key(int.from_bytes(from64(RFC["as_private"]), "big"), ec.SECP256R1()),
                   salt=from64(RFC["salt"]), size=len(text))
    check(text64(body) == RFC["body"], "the body comes out byte for byte", text64(body))
    check(len(body) == 144, "and has 144 bytes", len(body))
    reader = Browser("", ec.derive_private_key(int.from_bytes(from64(RFC["ua_private"]), "big"), ec.SECP256R1()),
                     from64(RFC["auth"]))
    check(reader.open(from64(RFC["body"])) == text, "the invented browser opens the example of the RFC too")


# --- What goes out ---------------------------------------------------------


async def test_a_ping(service: PushService, pusher: Pusher) -> None:
    print("\nA ping")
    browser = service.browser()
    texts = ["", "Ready", "é" * 500, "x" * 1900]
    for text in texts:
        sent = await pusher.send(push(browser), {"v": 1, "body": text})
        check(sent == Sent("taken", 201), f"it is taken ({len(text)} characters)", sent)
    got = service.pings[-len(texts):]
    check([json.loads(browser.open(p.body))["body"] for p in got] == texts, "the browser reads what was sent")
    check({len(p.body) for p in got} == {2151}, "every ping has the same size", [len(p.body) for p in got])
    check(len({p.body[:16] for p in got}) == len({p.body[21:86] for p in got}) == len(got),
          "each has a salt and a key of its own")

    head = got[-1].headers
    check((head["ttl"], head["urgency"], head["content-encoding"], head["content-type"], head["content-length"])
          == ("600", "high", "aes128gcm", "application/octet-stream", "2151"), "the headers are right", head)
    await pusher.send(push(browser), {}, ttl=12 * 3600)
    longer = service.pings[-1].headers
    check(longer["ttl"] == "43200" and set(longer) == set(head), "one that has to wait longer says so, and is otherwise the same", longer)
    check("topic" not in head and set(head) <= {
        "host", "accept", "accept-encoding", "connection", "user-agent", "content-length", "authorization", "ttl",
        "urgency", "content-encoding", "content-type"}, "and there are no others", sorted(head))
    kind, claims, key = signed_by(head["authorization"])
    check(kind == {"typ": "JWT", "alg": "ES256"}, "the signature holds and is of the right kind", kind)
    check(claims["aud"] == f"https://{service.host}", "it is for this push service alone", claims)
    check(11 * 3600 < claims["exp"] - time.time() <= 24 * 3600, "it is over within a day", claims)
    check(set(claims) == {"aud", "exp"}, "it does not say who sends it", claims)
    check(key == await pusher.public_key(), "it is made with the key the browser was given")
    check(from64(key) not in {p.body[21:86] for p in got}, "and that key encrypts nothing")

    before = len(service.pings)
    try:
        await pusher.send(push(browser), {"body": "x" * 2048})
        check(False, "a text that does not fit is an error")
    except ValueError:
        check(len(service.pings) == before, "a text that does not fit is an error, and nothing is sent")


async def test_answers(service: PushService, pusher: Pusher) -> None:
    print("\nWhat the push service says")
    for says, wanted in (("200", "taken"), ("404", "gone"), ("410", "gone"), ("400", "refused"), ("403", "refused"),
                         ("429", "refused"), ("500", "refused")):
        sent = await pusher.send(push(service.browser(says)), {})
        check(sent == Sent(wanted, int(says)), f"{says} is {wanted}", sent)
    for says in ("301", "302", "307", "308"):
        before = len(service.pings)
        sent = await pusher.send(push(service.browser(says)), {})
        check(sent == Sent("refused", int(says)) and [p.path.split("/")[1] for p in service.pings[before:]] == [says],
              f"a redirect ({says}) is not followed", sent)
    sent = await pusher.send(push(service.browser("half")), {})
    check(sent == Sent("taken", 201), "nothing of an answer is waited for but its status", sent)

    whole, push_mod.SEND_SECS = push_mod.SEND_SECS, 0.4
    try:
        began = time.monotonic()
        sent = await pusher.send(push(service.browser("slow")), {})
        check(sent == Sent("unreachable") and time.monotonic() - began < 2, "a slow one is given up on", sent)
        with socket.socket() as silent:     # takes a connection and says nothing at all
            silent.bind(("127.0.0.1", 0))
            silent.listen()
            host = f"localhost:{silent.getsockname()[1]}"
            deaf = Pusher(TMP / "key.json", hosts=(host,), tls=service.trusts)
            sent = await deaf.send(replace(push(service.browser()), endpoint=f"https://{host}/x"), {})
            check(sent == Sent("unreachable"), "also one that never says hello", sent)
    finally:
        push_mod.SEND_SECS = whole
    check(whole <= 10, "it takes seconds and not minutes", whole)
    gone = Pusher(TMP / "key.json", hosts=(host,), tls=service.trusts)
    sent = await gone.send(replace(push(service.browser()), endpoint=f"https://{host}/x"), {})
    check(sent == Sent("unreachable"), "nobody there is said as it is", sent)
    stranger = Pusher(TMP / "key.json", hosts=(service.host,))
    before = len(service.pings)
    sent = await stranger.send(push(service.browser()), {})
    check(sent == Sent("unreachable") and len(service.pings) == before, "a certificate nobody vouches for gets nothing", sent)


# --- Where to --------------------------------------------------------------


async def test_addresses(service: PushService) -> None:
    print("\nWhich addresses are taken")
    pusher = Pusher(TMP / "key.json")
    good = replace(push(service.browser()), endpoint="https://fcm.googleapis.com/fcm/send/abc:def")
    for fine in (good.endpoint, "https://fcm.googleapis.com/wp/x", "https://FCM.googleapis.com:443/wp/x",
                 "https://updates.push.services.mozilla.com/wpush/v2/x", "https://db5.notify.windows.com/w/?token=a%2fb",
                 "https://web.push.apple.com/x"):
        check(not refused(pusher, replace(good, endpoint=fine)), f"taken: {fine[:60]}")
    unknown = {
        "a look-alike in front": "https://fcm.googleapis.com.example.org/x",
        "a look-alike behind": "https://evilfcm.googleapis.com/x",
        "another machine of the same company": "https://www.googleapis.com/x",
        "a name without its dot": "https://evilnotify.windows.com/x",
        "the bare end of a name": "https://notify.windows.com/x",
        "a dot too many": "https://fcm.googleapis.com./x",
        "another port": "https://fcm.googleapis.com:8443/x",
        "this machine": "https://localhost/x",
        "the test's own service, without being told": service.browser().endpoint,
        "a machine in the house": "https://printer.example.org/secret-part",
        "letters that look the same": "https://f\u0441m.googleapis.com/x",
    }
    bad = {
        "http": "http://fcm.googleapis.com/x", "an address in the house": "https://192.0.2.1/x",
        "this machine by number": "https://127.0.0.1/x", "the same in the new way": "https://[::1]/x",
        "a name and a password": "https://a:b@fcm.googleapis.com/x", "only a name": "https://a@fcm.googleapis.com/x",
        "a backslash": "https://fcm.googleapis.com\\@example.org/x", "a line end": "https://fcm.googleapis.com/x\r\nHost: y",
        "a space": "https://fcm.googleapis.com/ x", "no name": "https:///x", "no scheme": "fcm.googleapis.com/x",
        "a file": "file:///etc/passwd", "nothing": "", "far too long": "https://fcm.googleapis.com/" + "x" * 2048,
        "a port that is none": "https://fcm.googleapis.com:99999999/x",
    }
    before = len(service.pings)
    for what, address in (unknown | bad).items():
        one = replace(good, endpoint=address)
        why = refused(pusher, one)
        try:
            await pusher.send(one, {})
            again = False
        except BadAddress:
            again = True
        check(why and again, f"refused when stored and again before sending: {what}", why)
        if what in unknown and address.isascii():
            check("does not know" in why and "not your phone" in why and "secret-part" not in why,
                  "  and it says that the phone is not to blame", why)
    check(len(service.pings) == before, "nothing went out")
    why = refused(pusher, replace(good, endpoint="https://printer.example.org/secret-part"))
    check("(printer.example.org)" in why, "the message names the host", why)
    numbered = Pusher(TMP / "key.json", hosts=(*HOSTS, "2130706433", "0x7f.1"))
    check(refused(numbered, replace(good, endpoint="https://0x7f000001/x")), "a number written as a name is no known host")

    print("\nThe keys that come with it")
    point = from64(good.p256dh)
    for what, one in {
        "a point that is not on the curve": replace(good, p256dh=text64(point[:-1] + bytes([point[-1] ^ 1]))),
        "a short one": replace(good, p256dh=text64(point[:33])), "a packed one": replace(good, p256dh=text64(b"\2" + point[1:33])),
        "no text": replace(good, p256dh="?!"), "none": replace(good, p256dh=""),
        "a short secret": replace(good, auth=text64(b"short")), "no secret": replace(good, auth=""),
        "letters from elsewhere": replace(good, auth="é" * 22),
    }.items():
        check("keys" in refused(pusher, one), f"refused: {what}", refused(pusher, one))
    check(not refused(pusher, replace(good, p256dh=good.p256dh + "=")), "with or without the signs at the end")


# --- The key ---------------------------------------------------------------


async def test_the_key() -> None:
    print("\nThe bot's own key")
    path = TMP / "own" / "key.json"
    path.parent.mkdir()
    pusher = Pusher(path)
    check(not path.exists(), "there is none before somebody asks")
    keys = await asyncio.gather(*(pusher.public_key() for _ in range(8)))
    check(len(set(keys)) == 1 and len(from64(keys[0])) == 65, "eight at once get the same one", keys)
    if sys.platform != "win32":
        check(stat.S_IMODE(path.stat().st_mode) == 0o600, "the file is for this user only")
    check([p.name for p in path.parent.iterdir()] == ["key.json"], "nothing else stays behind")
    check(await Pusher(path).public_key() == keys[0], "it is the same after a restart")
    private = json.loads(path.read_text(encoding="utf-8"))["private"]
    check(len(from64(private)) == 32 and private not in repr(vars(pusher)), "the private part does not show")

    for broken in ("", "{", "[]", "null", '{"private": 5}', '{"private": "AAAA"}', '{"private": "%s"}' % text64(bytes(32)),
                   '{"private": "%s"}' % text64(b"\xff" * 32)):
        path.write_text(broken, encoding="utf-8")
        try:
            await Pusher(path).public_key()
            check(False, f"a damaged file is an error ({broken[:20]})")
        except NoKey as exc:
            check(path.read_text(encoding="utf-8") == broken and "can't read its key" in str(exc),
                  f"a damaged file is an error and stays as it is ({broken[:20]})", str(exc))
    if sys.platform != "win32":
        locked = TMP / "locked"
        locked.mkdir()
        locked.chmod(0o500)
        try:
            await Pusher(locked / "key.json").public_key()
            check(False, "a key that can't be saved is not used")
        except NoKey:
            check(True, "a key that can't be saved is not used")
        finally:
            locked.chmod(0o700)
    SECRETS.append(private)


SECRETS: list[str] = []


def test_nothing_written_down(service: PushService) -> None:
    print("\nWhat is written down")
    text = "\n".join(SEEN)
    check("App push: taken (201)" in text and "App push: unreachable (TimeoutError)" in text, "the outcome is in the log")
    check("made-up" not in text and service.host not in text and "vapid" not in text and "googleapis" not in text,
          "an address never is", [line for line in SEEN if service.host in line][:3])
    SECRETS.append(json.loads((TMP / "key.json").read_text(encoding="utf-8"))["private"])
    check(not any(secret in text for secret in SECRETS), "and neither is a key")
    browser = service.browser()
    check(not any(part in repr(push(browser)) for part in browser.told().values()), "printing one shows nothing of it")


async def main() -> None:
    folder = TMP / "service"
    folder.mkdir()
    service = PushService(folder)
    async with service.running():
        pusher = Pusher(TMP / "key.json", hosts=(service.host,), tls=service.trusts)
        for test in (test_the_example, lambda: test_a_ping(service, pusher), lambda: test_answers(service, pusher),
                     lambda: test_addresses(service), test_the_key, lambda: test_nothing_written_down(service)):
            try:
                got = test()
                if asyncio.iscoroutine(got):
                    await got
            except Exception:
                traceback.print_exc()
                check(False, "every test ran to its end")


if __name__ == "__main__":
    handler = logging.Handler(logging.DEBUG)
    handler.emit = lambda r: SEEN.append(logging.Formatter().format(r))  # type: ignore[method-assign]
    logging.getLogger().addHandler(handler)
    # The lowest level for all: httpx writes the whole address of a request.
    logging.getLogger().setLevel(logging.DEBUG)
    try:
        asyncio.run(main())
    finally:
        shutil.rmtree(TMP, ignore_errors=True)
    print(f"\n{'FAIL' if FAILS else 'OK'}: {len(FAILS)} failure(s)")
    for label in FAILS:
        print(f"  - {label}")
    sys.exit(1 if FAILS else 0)
