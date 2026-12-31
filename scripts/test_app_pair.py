"""Regression test for a pairing code asked for on the bot's own machine
(``bot/app_server/pc_door.py``, ``scripts/app_pair.py``, docs/design/app-server.md).

Pinned here: the code lets one device in, everybody hears of it, it is in no file
and no log, the door takes only the bot's own user and nobody in a sandbox, and
nothing of it can hold up the start or the stop of the bot.

The bot is the invented one of ``test_app_server.py``, in a folder of its own. The
running bot is never asked.

Run:  python scripts/test_app_pair.py             exit 0 = all pass
"""

from __future__ import annotations

import _bootstrap  # noqa: F401

import asyncio
import contextlib
import json
import logging
import os
import shutil
import socket
import stat
import subprocess
import sys
import tempfile
import time
import traceback
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import app_pair  # noqa: E402
from test_app_server import (  # noqa: E402
    FAILS, SEEN, TMP, Clock, Phone, Postbox, check, is_open, paired, stage, serving, until,
)

from bot import config  # noqa: E402
from bot.app_server import pc_door  # noqa: E402
from bot.app_server.access import CODES, Access  # noqa: E402
from bot.claude import sandbox  # noqa: E402

CODES_SEEN: list[str] = []


async def tried(server) -> None:
    """The door has been opened, or could not be."""
    await until(lambda: server._door._opening is not None and server._door._opening.done())


@contextlib.asynccontextmanager
async def bot(s, **more):
    """The server with its door, in a data folder of its own."""
    data = Path(tempfile.mkdtemp(dir=TMP))
    access = more.pop("access", None) or Access(data / "app_devices.json", clock=Clock())
    async with serving(s, access=access, inbox=Postbox(s), store=s.store, door=pc_door.folder_in(data), **more) as server:
        server.data = data
        await tried(server)
        yield server


async def asked(server) -> dict:
    answer = await asyncio.to_thread(app_pair.ask, server.data)
    CODES_SEEN.append(answer["code"])
    return answer


async def problem(server) -> str:
    try:
        await asked(server)
    except app_pair.Problem as exc:
        return str(exc)
    return ""


async def test_a_device_comes_in() -> None:
    print("\nA code from this machine")
    with stage(full=False) as (s, _):
        s.project("harbor")
        s.now = time.time()
        told: list[str] = []

        async def tell(text: str) -> None:
            told.append(text)

        async with bot(s, tell_owner=tell) as server:
            folder = server._door.path.parent
            check(stat.S_IMODE(folder.stat().st_mode) == 0o700 and stat.S_IMODE(server._door.path.stat().st_mode) == 0o600,
                  "the door is for this user only")
            check(not is_open(server), "nobody is paired, so the port is closed and the door is there all the same")
            first = await asked(server)
            check(is_open(server), "the port is open once there is a code")
            check(first["link"].endswith(f"/#/pair/{first['code']}") and first["until"] > 0, "the link has the code in it")
            words = app_pair.in_words(first)
            check(first["code"] in words and first["link"] in words and "`" not in words, "and all of it is on the screen", words)
            phone = Phone(server)
            check((await phone.pair(first["code"]))[0] == 200, "it lets a device in")
            check((await Phone(server).pair(first["code"], "Second"))[0] != 200, "and only one")
            check(await until(lambda: any("made on the bot's PC" in t for t in told)), "Discord says so", told)

            async def items() -> dict[str, dict]:
                return {i["key"].split(":")[1]: i for i in (await phone.get("home"))[1]["waiting"]}

            check(await items() == {}, "the first one hears of nobody")
            second = await asked(server)
            made = (await items())["code"]
            check("on the bot's PC" in made["detail"] and second["code"] not in json.dumps(made), "a device that is in hears of the next code, never which", made)
            tablet = Phone(server)
            await tablet.pair(second["code"], "Tablet")
            now = await items()
            check(list(now) == ["device"] and "Tablet came in with a code made on the bot's PC" in now["device"]["detail"], "and of the device that used it", now)

            print("\nWhat is kept of it")
            stored = json.loads((server.data / "app_devices.json").read_text(encoding="utf-8"))["devices"]
            by_discord = await paired(server, "Desk")
            also = json.loads((server.data / "app_devices.json").read_text(encoding="utf-8"))["devices"]
            check(by_discord.token and all(d.keys() == also[-1].keys() and not d["added_by"] for d in stored),
                  "a device looks like one from Discord in the list, which an older version can read")
            check([d.name for d in Access(server.data / "app_devices.json").devices()] == ["Phone", "Tablet", "Desk"], "and it is read again")
            files = b"".join(p.read_bytes() for p in server.data.rglob("*") if p.is_file())
            check(not any(c.encode() in files for c in CODES_SEEN), "no code is in a file")


async def test_limits() -> None:
    print("\nToo many, and no code at all")
    with stage(full=False) as (s, _):
        async with bot(s) as server:
            for _ in range(CODES):
                await asked(server)
            check(server._access.code_until() is not None and "a lot of codes" in await problem(server), "so many in five minutes")
        async with bot(s, app_dir=TMP / "no-such-app") as server:
            check("app to open yet" in await problem(server), "the reason is passed on")
            server._builds.hold.set()
        check(await problem(server) == app_pair.NOT_THERE, "a bot that is not there says so")
    check("scripts/app_pair" not in "".join(
        p.read_text(encoding="utf-8") for p in (ROOT / "bot" / "config.py", ROOT / "CLAUDE.md")), "no session is told of the script")


async def raw(path: Path, said: bytes) -> bytes:
    reader, writer = await asyncio.open_unix_connection(str(path))
    writer.write(said)
    try:
        return await asyncio.wait_for(reader.read(), 5)
    finally:
        writer.close()


# What a process in there would do. It gets as far as the socket on purpose.
KNOCK = """
import socket, sys
s = socket.socket(socket.AF_UNIX)
try:
    s.connect(sys.argv[1])
except OSError as exc:
    print("not reached"); sys.exit()
s.sendall(b"code\\n")
print(s.recv(4096).decode())
"""


async def test_who_may_ask() -> None:
    print("\nWho may ask")
    with stage(full=False) as (s, _):
        async with bot(s) as server:
            path = server._door.path
            check(await raw(path, b"something else\n") == b"", "only the one question is answered")
            with mock.patch.object(pc_door.os, "getuid", return_value=os.getuid() + 1):
                check(b"sandbox" in await raw(path, pc_door.ASK), "another user is not")
            check(server._access.code_until() is None, "and there is no code after that")

            async def knock(*before: str) -> str:
                done = await asyncio.to_thread(subprocess.run, [*before, sys.executable, "-c", KNOCK, str(path)],
                                               capture_output=True, text=True, timeout=30)
                return done.stdout + done.stderr

            check('"code"' in await knock(), "a plain process of the same user is, which no file right can tell from the owner")
            server._access.drop_code()
            bwrap = shutil.which("bwrap")
            if bwrap is None:
                print("  SKIP  bwrap is not installed, so nothing here can be put in a sandbox")
            else:
                said = await knock(bwrap, "--dev-bind", "/", "/", "--unshare-pid", "--unshare-net")
                check("sandbox" in said and '"code"' not in said, "one in a sandbox is not, even when it can see the socket", said)
                said = await knock(bwrap, "--dev-bind", "/", "/", "--tmpfs", str(server.data))
                check("not reached" in said, "and with the data folder hidden it does not get there", said)
            check(server._access.code_until() is None, "and there is no code after that")

    home = Path.home()
    settings = sandbox.build_settings(
        working_dir=str(home / "x" / "repo" / ".worktrees" / "t-1"), repo_path=str(home / "x" / "repo"), is_worktree=True,
        tmp_dir="/tmp/a", cache_dir="/tmp/b", hosts=[], deny_env=[], hook_cfg="", attachments_dir=None, env_files=[], other_repos=[],
    )["sandbox"]["filesystem"]
    door = str(pc_door.folder_in(config.DATA_DIR))
    hidden = [str(home) if p == "~/" else p for p in settings["denyRead"]]
    check(any(sandbox.is_within(door, p) for p in hidden)
          and not any(sandbox.is_within(door, p) for p in settings["allowRead"] + settings["allowWrite"]),
          "a sandboxed session has the folder hidden from it")


async def test_nothing_waits_for_it() -> None:
    print("\nA start and a stop")
    with stage(full=False) as (s, _):
        folder = pc_door.folder_in(Path(tempfile.mkdtemp(dir=TMP)))
        folder.mkdir()
        with socket.socket(socket.AF_UNIX) as old:
            old.bind(str(folder / pc_door.SOCKET_NAME))
        async with serving(s, door=folder) as server:
            await tried(server)
            server.data = folder.parent
            check((await asked(server))["code"], "a socket that was left behind is replaced")
            check(stat.S_IMODE(folder.stat().st_mode) == 0o700, "and a folder that was too open is closed")

        elsewhere = Path(tempfile.mkdtemp(dir=TMP))
        for what, make in (
            ("a file in its place", lambda p: p.write_text("mine", encoding="utf-8")),
            ("a link in its place", lambda p: p.symlink_to(elsewhere, target_is_directory=True)),
            ("a path that is too long", lambda p: None),
        ):
            data = Path(tempfile.mkdtemp(dir=TMP))
            if "long" in what:
                data = data / ("x" * 120)
            place = pc_door.folder_in(data)
            make(place)
            seen = len(SEEN)
            async with serving(s, door=place) as server:
                await tried(server)
                said = [line for line in SEEN[seen:] if "can't be asked for" in line]
                check(len(said) == 1 and (await server.pair()).code and is_open(server), f"{what}: logged once, and the rest works", SEEN[seen:])
        check(list(elsewhere.iterdir()) == [], "nothing was put behind the link")

        async with bot(s) as server:
            async def never():
                await asyncio.sleep(60)

            server._door._pair = never
            asking = [asyncio.create_task(raw(server._door.path, said)) for said in (pc_door.ASK, b"")]
            await until(lambda: len(server._door._asking) == 2)
            started = time.monotonic()
            await server.stop()
            took = time.monotonic() - started
            check(took < 2, f"a question that is open does not hold up the stop ({took:.1f} s)")
            await asyncio.gather(*asking, return_exceptions=True)
        async with serving(s) as server:
            check(server._door is None, "without a folder there is no door")


async def main() -> None:
    for test in (test_a_device_comes_in, test_limits, test_who_may_ask, test_nothing_waits_for_it):
        try:
            await test()
        except Exception:
            traceback.print_exc()
            check(False, f"{test.__name__} ran to its end")
    check(CODES_SEEN and not any(c in line for line in SEEN for c in CODES_SEEN), "no code was ever logged")


if __name__ == "__main__":
    handler = logging.Handler(logging.DEBUG)
    handler.emit = lambda r: SEEN.append(logging.Formatter().format(r))  # type: ignore[method-assign]
    logging.getLogger().addHandler(handler)
    logging.getLogger("bot").setLevel(logging.DEBUG)
    try:
        if hasattr(socket, "SO_PEERCRED"):
            asyncio.run(main())
        else:
            print("SKIP: this door is only there on Linux")
    finally:
        shutil.rmtree(TMP, ignore_errors=True)
    print(f"\n{'FAIL' if FAILS else 'OK'}: {len(FAILS)} failure(s)")
    sys.exit(1 if FAILS else 0)
