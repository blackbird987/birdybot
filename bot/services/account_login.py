"""Signing a Claude account in again without anybody at the PC.

The CLI does the signing in, in an empty folder of its own: it gives a link, the
owner opens it on the phone, and the code that comes back goes to the CLI. Nothing
in here talks to the login service or refreshes a token.

1. One at a time, for ten minutes at most, with nothing of the bot's environment.
   However it ends, no process and no folder stays. What a dead bot left behind goes
   at its next start (``clear_leftovers``).
2. The link and the code open the account while they live. They are in memory only:
   never in a log, an error, a message or a file. A failure is logged by its name.
3. Nothing of the account's own folder is touched before the new login is proven:
   the CLI says it is signed in, and it is the account that folder already has.
4. Then its credentials file is replaced in one step, and only that. The old login is
   never put back over a new one that arrived: it can be used up by then, and any
   write to that file counts as "signed in again".
5. A session that was still running can write the old login back, so there is a look
   a minute later.

Docs: docs/design/multi-account.md.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import os
import re
import secrets
import shutil
import signal
import sys
import tempfile
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Literal, NamedTuple
from urllib.parse import urlsplit

from bot import config
from bot.claude.auth_health import account_label
from bot.services.auth_sync import put_credentials

log = logging.getLogger(__name__)

# The only host the CLI is known to send somebody to (2.1.354).
LINK_HOST = "claude.ai"
LIMIT_SECS = 600.0
LINK_SECS = 45.0
CHECK_SECS = 60.0
STATUS_SECS = 30.0
GONE_SECS = 1.0             # a stop of the bot waits for this too
LOOK_AGAIN_SECS = 60.0
# How long the app is told how the last one ended.
KEEP_SECS = 3600.0
CODE_CHARS = 1000
# The end date of a login moves by weeks when somebody signs in, and by moments
# when the server only says it again.
SAME_END_SECS = 3600.0
_OUTPUT_BYTES = 64 * 1024
_PROMPT = b"Paste code here"
_URL = re.compile(rb"https?://[\x21-\x7e]+(?=\s)")
_ESCAPES = re.compile(rb"\x1b\][^\x07\x1b]*(?:\x07|\x1b\\)|\x1b\[[0-?]*[ -/]*[@-~]")

Step = Literal["starting", "code", "checking", "saving", "done", "failed"]
_GOING: tuple[Step, ...] = ("starting", "code", "checking", "saving")

AT_THE_PC = "Sign in at the PC instead."
_NOT_KNOWN = f"The bot does not know which account this folder is for, so it can't tell whether the login fits. {AT_THE_PC}"
_OTHER = "That is another account than the one this place is for, so nothing changed. Sign in with the right one."
_NO_LINK = f"The link to sign in did not come. {AT_THE_PC}"
_STRANGE = f"The link to sign in goes to an address the bot does not know, so it is not shown. {AT_THE_PC}"
_REFUSED = "That code did not work, so nothing changed. Start again, and copy the whole code."
_NO_ANSWER = "No answer came to that code, so nothing changed. Try again."
_TOO_LATE = "It took more than ten minutes, so nothing changed. Start again when you have a moment."
_STOPPED = "Stopped. Nothing changed."
_NOT_SAVED = f"The new login could not be saved, so the old one is still there. {AT_THE_PC}"
_BROKE = f"Signing in did not work here, and nothing changed. {AT_THE_PC}"
_DONE = "Signed in. Work can use this account again."
_NOT_HELD = ("The old login came back: something that was still running on this account wrote it. "
             "Sign in again when nothing runs on it.")


class Failed(Exception):
    """What the owner reads. Never made from what the CLI said."""


class Identity(NamedTuple):
    account: str
    org: str


@dataclass(frozen=True)
class Kept:
    """What tells one login from another, without keeping either."""
    token: str
    ends: float | None


@dataclass
class Login:
    account: str                # the folder it is for
    until: float
    id: str = field(default_factory=lambda: secrets.token_hex(8))
    step: Step = "starting"
    link: str | None = field(default=None, repr=False)
    text: str = ""
    ended_at: float | None = None

    @property
    def going(self) -> bool:
        return self.step in _GOING


def can_sign_in() -> bool:
    """Elsewhere the CLI keeps a login in another place, or opens a browser anyway."""
    return sys.platform == "linux" and config.PROVIDER == "claude"


def root() -> Path:
    return config.DATA_DIR / "account-login"


def good_code(code: str) -> bool:
    return 0 < len(code) <= CODE_CHARS and all("!" <= c <= "~" for c in code)


def _json(path: Path) -> dict:
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return value if isinstance(value, dict) else {}


def _identity(settings: Path) -> Identity | None:
    about = _json(settings).get("oauthAccount")
    account, org = ((about.get("accountUuid"), about.get("organizationUuid"))
                    if isinstance(about, dict) else (None, None))
    if not (isinstance(account, str) and account):
        return None
    return Identity(account, org if isinstance(org, str) else "")


def known_identity(account: str) -> Identity | None:
    """Whose login belongs in this folder, as the CLI wrote it down there. Without
    ``CLAUDE_ACCOUNTS`` the CLI runs without a folder and keeps that one up."""
    folder = Path(account).expanduser()
    return _identity((folder if config.CLAUDE_ACCOUNTS else folder.parent) / ".claude.json")


def _same(known: Identity, new: Identity) -> bool:
    # One person can have a login in more than one organisation.
    return known.account == new.account and (not known.org or not new.org or known.org == new.org)


def _kept(credentials: dict) -> Kept:
    oauth = credentials.get("claudeAiOauth")
    oauth = oauth if isinstance(oauth, dict) else {}
    token, ends = oauth.get("refreshToken"), oauth.get("refreshTokenExpiresAt")
    return Kept(hashlib.sha256(token.encode()).hexdigest() if isinstance(token, str) and token else "",
                ends / 1000 if isinstance(ends, int | float) and not isinstance(ends, bool) else None)


def _came_back(now: Kept, old: Kept, new: Kept) -> bool:
    """Whether the old login is there again, also after it was refreshed once."""
    if now.token == new.token or not old.token:
        return False
    if now.token == old.token:
        return True
    if None in (now.ends, old.ends, new.ends):
        return False
    return abs(now.ends - old.ends) < SAME_END_SECS <= abs(now.ends - new.ends)


def _environment(folder: Path) -> dict[str, str]:
    """Named one by one, so that no key of the bot's gets in."""
    here = str(folder)
    return {"PATH": os.environ.get("PATH", os.defpath), "LANG": os.environ.get("LANG", "C.UTF-8"),
            "HOME": here, "CLAUDE_CONFIG_DIR": here, "TMPDIR": here, "BROWSER": "/bin/true"}


def _end_all_in(folder: Path) -> int:
    """Kill what was started for this folder, found by the environment it got."""
    mark, killed = f"CLAUDE_CONFIG_DIR={folder}".encode(), 0
    try:
        pids = [int(name) for name in os.listdir("/proc") if name.isdigit()]
    except OSError:
        return 0
    for pid in pids:
        try:
            if pid != os.getpid() and mark in Path(f"/proc/{pid}/environ").read_bytes().split(b"\0"):
                os.kill(pid, signal.SIGKILL)
                killed += 1
        except OSError:
            continue    # gone, or somebody else's
    return killed


def _remove(folder: Path) -> None:
    _end_all_in(folder)
    for _ in range(5):
        shutil.rmtree(folder, ignore_errors=True)
        if not folder.exists():
            return
        time.sleep(0.1)     # something that was just killed still wrote
    log.warning("Sign-in: its folder could not be removed, the next start tries again")


def clear_leftovers() -> None:
    """What a login left that was cut off by the end of the bot. Not on the loop."""
    try:
        folders = list(root().iterdir())
    except OSError:
        return
    for folder in folders:
        _remove(folder)
    if folders:
        log.info("Sign-in: %d leftover(s) removed", len(folders))


def _find_link(said: bytes) -> tuple[str | None, bool]:
    """The link, and whether there was one that goes elsewhere."""
    strange = False
    for found in _URL.findall(_ESCAPES.sub(b"", said)):
        link = found.decode("ascii")
        try:
            parts = urlsplit(link)
            good = (parts.scheme, parts.netloc) == ("https", LINK_HOST)
        except ValueError:
            good = False
        if good:
            return link, False
        strange = True
    return None, strange


class AccountLogins:
    """Used on the event loop only. ``signed_in`` is told of the folder that has a new
    login, ``not_held`` of one that lost it again."""

    def __init__(self, signed_in: Callable[[str], None], not_held: Callable[[str], None]) -> None:
        self._signed_in = signed_in
        self._not_held = not_held
        self._last: Login | None = None
        self._task: asyncio.Task | None = None
        self._looks: set[asyncio.Task] = set()      # of a minute later
        self._code: asyncio.Future[str] | None = None

    @property
    def current(self) -> Login | None:
        """The one that goes on, or how the last one ended."""
        last = self._last
        if last is not None and last.ended_at is not None and time.time() - last.ended_at > KEEP_SECS:
            self._last = last = None
        return last

    def start(self, account: str) -> Login | None:
        """None while another one is going on."""
        if self._last is not None and self._last.going:
            return None
        login = self._last = Login(account, time.time() + LIMIT_SECS)
        self._code = asyncio.get_running_loop().create_future()
        self._task = asyncio.create_task(self._run(login, self._code))
        return login

    def give_code(self, id_: str, code: str) -> bool:
        """False when this one is not waiting for a code."""
        login = self._last
        if login is None or login.id != id_ or login.step != "code" or self._code is None or self._code.done():
            return False
        login.step, login.link = "checking", None
        self._code.set_result(code)
        return True

    def stop(self, id_: str) -> bool:
        """False when there is nothing to stop, or not any more."""
        login = self._last
        if login is None or login.id != id_ or login.step not in ("starting", "code", "checking"):
            return False
        self._end(login, "failed", _STOPPED)
        if self._task is not None:
            self._task.cancel()
        return True

    async def close(self) -> None:
        """The bot stops."""
        going = [t for t in (self._task, *self._looks) if t is not None and not t.done()]
        for task in going:
            task.cancel()
        if going:
            await asyncio.wait(going, timeout=3.0)

    @staticmethod
    def _end(login: Login, step: Step, text: str) -> None:
        if login.going:
            login.step, login.text, login.link, login.ended_at = step, text, None, time.time()

    async def _run(self, login: Login, code: asyncio.Future[str]) -> None:
        label = account_label(login.account)
        try:
            log.info("Sign-in: started for %s", label)
            old, new = await self._sign_in(login, code)
        except Failed as exc:
            self._end(login, "failed", str(exc))
            log.info("Sign-in: nothing changed for %s", label)
            return
        except asyncio.CancelledError:
            self._end(login, "failed", _STOPPED)
            log.info("Sign-in: stopped for %s", label)
            raise
        except Exception as exc:
            # Its text can hold what the CLI said.
            self._end(login, "failed", _BROKE)
            log.error("Sign-in: failed for %s (%s)", label, type(exc).__name__)
            return
        self._end(login, "done", _DONE)
        log.info("Sign-in: %s has a new login", label)
        look = asyncio.create_task(self._look_again(login, old, new))
        self._looks.add(look)
        look.add_done_callback(self._looks.discard)
        self._signed_in(login.account)

    async def _look_again(self, login: Login, old: Kept, new: Kept) -> None:
        await asyncio.sleep(LOOK_AGAIN_SECS)
        now = _kept(await asyncio.to_thread(_json, _credentials(login.account)))
        if _came_back(now, old, new):
            login.step, login.text = "failed", _NOT_HELD
            log.warning("Sign-in: the old login of %s came back", account_label(login.account))
            self._not_held(login.account)

    async def _sign_in(self, login: Login, code: asyncio.Future[str]) -> tuple[Kept, Kept]:
        known = await asyncio.to_thread(known_identity, login.account)
        if known is None:
            raise Failed(_NOT_KNOWN)
        root().mkdir(mode=0o700, parents=True, exist_ok=True)
        folder = Path(tempfile.mkdtemp(dir=root()))     # 0700
        proc: asyncio.subprocess.Process | None = None
        try:
            proc = await asyncio.create_subprocess_exec(
                config.CLAUDE_BINARY, "auth", "login", "--claudeai", cwd=folder, env=_environment(folder),
                stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT,
                start_new_session=True)
            try:
                async with asyncio.timeout(login.until - time.time()):
                    await self._talk(login, proc, code)
                    await self._prove(folder, known)
            except TimeoutError:
                raise Failed(_TOO_LATE) from None
            login.step = "saving"
            # Never half of it: a stop of the bot waits for the thread.
            return await asyncio.shield(asyncio.to_thread(_save, folder, login.account))
        finally:
            try:
                await _gone(proc)
            finally:
                await asyncio.shield(asyncio.to_thread(_remove, folder))

    async def _talk(self, login: Login, proc: asyncio.subprocess.Process, code: asyncio.Future[str]) -> None:
        """Until the CLI is done with the code."""
        said = bytearray()

        async def hear() -> bool:
            more = await proc.stdout.read(4096)
            said.extend(more)
            del said[:-_OUTPUT_BYTES]
            return bool(more)

        strange = False
        try:
            async with asyncio.timeout(LINK_SECS):
                while login.link is None and not (strange and _PROMPT in said):
                    if not await hear():
                        break
                    login.link, strange = _find_link(bytes(said))
        except TimeoutError:
            pass
        if login.link is None:
            raise Failed(_STRANGE if strange else _NO_LINK)
        login.step = "code"

        # Its end counts, not that of its output: something it started can hold that open.
        hearing, ending = asyncio.ensure_future(hear()), asyncio.ensure_future(proc.wait())
        try:
            while not code.done():
                await asyncio.wait({hearing, code, ending}, return_when=asyncio.FIRST_COMPLETED)
                if ending.done() or (hearing.done() and not hearing.result()):
                    raise Failed(_BROKE)
                if hearing.done():
                    hearing = asyncio.ensure_future(hear())
            # The question of before the code can still be on its way.
            asked = max(1, said.count(_PROMPT))
            proc.stdin.write(code.result().encode() + b"\n")
            try:
                await proc.stdin.drain()
                async with asyncio.timeout(CHECK_SECS):
                    while not ending.done():
                        await asyncio.wait({hearing, ending}, return_when=asyncio.FIRST_COMPLETED)
                        if not hearing.done():
                            continue
                        if not hearing.result():
                            break
                        if said.count(_PROMPT) > asked:
                            raise Failed(_REFUSED)      # it asks once more
                        hearing = asyncio.ensure_future(hear())
                    ended = await ending
            except TimeoutError:
                raise Failed(_NO_ANSWER) from None
            except OSError:
                raise Failed(_REFUSED) from None        # gone before it read the code
        finally:
            hearing.cancel()
            ending.cancel()
            said.clear()
        if ended != 0:
            raise Failed(_REFUSED)

    @staticmethod
    async def _prove(folder: Path, known: Identity) -> None:
        proc = await asyncio.create_subprocess_exec(
            config.CLAUDE_BINARY, "auth", "status", cwd=folder, env=_environment(folder),
            stdin=asyncio.subprocess.DEVNULL, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL,
            start_new_session=True)
        try:
            async with asyncio.timeout(STATUS_SECS):
                said, _ = await proc.communicate()
            status = json.loads(said)
        except (TimeoutError, ValueError):
            raise Failed(_BROKE) from None
        finally:
            await _gone(proc)
        new = await asyncio.to_thread(_identity, folder / ".claude.json")
        if not isinstance(status, dict) or status.get("loggedIn") is not True or new is None:
            raise Failed(_BROKE)
        if not _same(known, new):
            raise Failed(_OTHER)


async def _gone(proc: asyncio.subprocess.Process | None) -> None:
    """End it, and wait until it is gone: a killed process can live on for a moment,
    and write in the folder that is cleared next."""
    if proc is None or proc.returncode is not None:
        return
    try:
        os.killpg(proc.pid, signal.SIGKILL)     # a session of its own, so its group is its pid
    except OSError:
        pass
    try:
        async with asyncio.timeout(GONE_SECS):
            await proc.wait()
    except TimeoutError:
        log.warning("Sign-in: the CLI did not end after it was killed")


def _credentials(account: str) -> Path:
    return Path(account).expanduser() / ".credentials.json"


def _save(folder: Path, account: str) -> tuple[Kept, Kept]:
    """What was there and what is there now."""
    fresh = _json(_credentials(str(folder)))
    if not _kept(fresh).token:
        raise Failed(_BROKE)
    path = _credentials(account)
    old = _json(path)
    try:
        # The file can also hold logins of MCP servers, which are not part of this.
        put_credentials(path, {**old, **fresh})
    except OSError as exc:
        log.error("Sign-in: the credentials file was not written (%s)", type(exc).__name__)
        raise Failed(_NOT_SAVED) from None
    return _kept(old), _kept(fresh)
