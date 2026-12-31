"""Signing a Claude account in again from the own app.

A stand-in for the CLI, never the real one: it gives an invented link, reads a code
and writes an invented login. No account folder of this machine is read or written,
and nothing talks to a login service.

Pinned here: nothing changes unless the login is proven to be of the account that
folder is for, however it ends no process and no folder stays, and neither the link
nor the code is in a log, an event, the state or any file.

Usage: ``python scripts/test_account_login.py``   Exit 1 on failure.
Docs: docs/design/multi-account.md.
"""

from __future__ import annotations

import _bootstrap  # noqa: F401  -- relaunches under .venv if deps are missing

import asyncio
import contextlib
import json
import logging
import os
import shutil
import signal
import stat
import subprocess
import sys
import time
import traceback
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import test_app_server as base  # its folder, its server and the phone that asks it
from test_app_inbox import new_bot
from test_app_server import Phone, Postbox, check, paired, serving, stage, until

from _app_world import SPARE_ACCOUNT
from bot import config
from bot.app_server.inbox import NotSent
from bot.claude import auth_health
from bot.claude.runner import ClaudeRunner
from bot.discord import account_alerts, app_accounts, taps
from bot.discord.app_inbox import AppInbox
from bot.engine import notices, waiting
from bot.services import account_login, auth_sync
from bot.services.account_login import AccountLogins
from bot.store import event_log

FAILS, SEEN, TMP = base.FAILS, base.SEEN, base.TMP
REAL_KEEP = notices.keep

LINK = "https://claude.ai/oauth/authorize?code=true&state=INVENTED-LINK-7Q"
CODE = "INVENTED-CODE-7Q#STATE-7Q"
OLD_TOKEN, NEW_TOKEN = "invented-refresh-old", "invented-refresh-new"
MINE, OTHERS = "90000000-0000-4000-8000-000000000001", "90000000-0000-4000-8000-000000000002"
ORG, OTHER_ORG = "90000000-0000-4000-8000-0000000000a1", "90000000-0000-4000-8000-0000000000a2"
DAY = 86400

STAND_IN = r'''
import json, os, pathlib, subprocess, sys, time
beside = pathlib.Path(__file__).parent
how = json.loads((beside / "how.json").read_text())
here = pathlib.Path(os.environ["CLAUDE_CONFIG_DIR"])
def say(text): print(text, end="", flush=True)
if sys.argv[1:] == ["auth", "status"]:
    signed_in = (here / ".credentials.json").exists() and not how.get("status_says_no")
    say(json.dumps({"loggedIn": signed_in}))
    sys.exit(0 if signed_in else 1)
assert sys.argv[1:] == ["auth", "login", "--claudeai"], sys.argv
(beside / "saw.json").write_text(json.dumps({
    "env": dict(os.environ), "pid": os.getpid(), "cwd": os.getcwd(), "mode": here.stat().st_mode & 0o777}))
if how.get("child"):
    kid = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(120)"], start_new_session=True)
    (beside / "child").write_text(str(kid.pid))
say("Opening browser to sign in\n")
if how.get("no_link") == "ends":
    sys.exit(1)
if how.get("no_link"):
    time.sleep(120)
link = how.get("link")
# In two pieces, the way a pipe can hand it over.
say("If it does not open: \x1b[4m" + link[:30]); time.sleep(0.05); say(link[30:] + "\x1b[0m\n\nPaste code here if prompted > ")
while True:
    code = sys.stdin.readline().strip()
    if code == how["code"]:
        break
    if how.get("silent"):
        time.sleep(120)
    if how.get("asks_again"):
        say("\nThat is not right: " + code + "\nPaste code here if prompted > ")
        continue
    say("\nLogin failed: " + code + "\n")
    sys.exit(1)
(here / ".credentials.json").write_text(json.dumps({"claudeAiOauth": how["login"]}))
(here / ".claude.json").write_text(json.dumps({"oauthAccount": how["who"]} if how.get("who") else {}))
say("\nLogin successful\n")
'''


def oauth(token: str, days: float) -> dict:
    return {"accessToken": f"invented-access-{token}", "refreshToken": token, "scopes": ["user:inference"],
            "expiresAt": int((time.time() + 8 * 3600) * 1000), "refreshTokenExpiresAt": int((time.time() + days * DAY) * 1000)}


def who(account: str = MINE, org: str = ORG) -> dict:
    return {"accountUuid": account, "organizationUuid": org, "emailAddress": "somebody@example.com"}


class Place:
    """A machine with one account folder and the stand-in for the CLI."""

    def __init__(self, folder: Path) -> None:
        self.folder, self.bin = folder, folder / "bin"
        self.account = folder / ".claude-spare"
        self.bin.mkdir()
        self.account.mkdir()
        self.cli = self.bin / "claude"
        self.cli.write_text(f"#!{sys.executable}\n{STAND_IN}", encoding="utf-8")
        self.cli.chmod(0o755)
        self.credentials = self.account / ".credentials.json"
        self.old = {"claudeAiOauth": oauth(OLD_TOKEN, 1), "mcpOAuth": {"some-server": {"accessToken": "invented-mcp"}}}
        self.credentials.write_text(json.dumps(self.old), encoding="utf-8")
        self.settings = self.account / ".claude.json"
        self.settings.write_text(json.dumps({"oauthAccount": who(), "projects": {"kept": 1}}), encoding="utf-8")
        self.told: list[tuple[str, str]] = []
        self.does()

    def does(self, **how: object) -> None:
        (self.bin / "how.json").write_text(json.dumps(
            {"code": CODE, "link": LINK, "login": oauth(NEW_TOKEN, 28), "who": who()} | how), encoding="utf-8")

    def logins(self) -> AccountLogins:
        return AccountLogins(lambda f: self.told.append(("in", f)), lambda f: self.told.append(("back", f)))

    def saw(self) -> dict:
        return json.loads((self.bin / "saw.json").read_text(encoding="utf-8"))

    def token(self) -> str:
        return json.loads(self.credentials.read_text(encoding="utf-8"))["claudeAiOauth"]["refreshToken"]

    def print_(self) -> tuple[bytes, int, bytes]:
        """All that must stay as it is when a login does not go through."""
        return self.credentials.read_bytes(), self.credentials.stat().st_mtime_ns, self.settings.read_bytes()

    def runs(self) -> list[int]:
        """The processes that still have a folder for a login, also one that was ended before it could write its pid."""
        mark, found = f"CLAUDE_CONFIG_DIR={account_login.root()}/".encode(), []
        for proc in Path("/proc").iterdir():
            with contextlib.suppress(OSError):
                if proc.name.isdigit() and any(x.startswith(mark) for x in (proc / "environ").read_bytes().split(b"\0")):
                    found.append(int(proc.name))
        return found

    def left(self) -> list[str]:
        root = account_login.root()
        return [p.name for p in root.iterdir()] if root.exists() else []


@contextlib.contextmanager
def limits(**secs: float):
    saved = {k: getattr(account_login, k) for k in secs}
    for k, v in secs.items():
        setattr(account_login, k, v)
    try:
        yield
    finally:
        for k, v in saved.items():
            setattr(account_login, k, v)


@contextlib.contextmanager
def place():
    folder = TMP / f"login-{time.monotonic_ns()}"
    folder.mkdir()
    it = Place(folder)
    saved = {k: getattr(config, k) for k in ("CLAUDE_BINARY", "CLAUDE_ACCOUNTS", "DATA_DIR", "PROVIDER")}
    config.CLAUDE_BINARY, config.CLAUDE_ACCOUNTS = str(it.cli), [str(it.account)]
    config.DATA_DIR, config.PROVIDER = folder / "data", "claude"
    config.DATA_DIR.mkdir()
    auth_health.clear_cache()
    try:
        yield it
    finally:
        for k, v in saved.items():
            setattr(config, k, v)
        auth_health.clear_cache()


def alive(pid: int) -> bool:
    try:
        return Path(f"/proc/{pid}/stat").read_text().rsplit(")", 1)[1].split()[0] != "Z"
    except OSError:
        return False


async def ended(logins: AccountLogins) -> account_login.Login:
    await until(lambda: not logins.current.going, 10)
    await until(lambda: logins._task.done(), 10)
    return logins.current


async def tried(it: Place, code: str = CODE, **how: object):
    """A whole login, with the code as soon as it is asked for."""
    it.does(**how)
    logins = it.logins()
    login = logins.start(str(it.account))
    await until(lambda: login.step == "code" or not login.going, 10)
    if login.step == "code":
        logins.give_code(login.id, code)
    return await ended(logins)


# --- The login itself ------------------------------------------------------------


async def test_works() -> None:
    print("\nA login that works")
    os.environ["INVENTED_API_KEY"] = "invented-key"
    with place() as it, limits(LOOK_AGAIN_SECS=0.1):
        settings = it.settings.read_bytes()
        it.does(child=True)
        logins = it.logins()
        login = logins.start(str(it.account))
        check(login.going and logins.start(str(it.account)) is None, "one at a time")
        await until(lambda: login.step == "code", 10)
        check(login.link == LINK, "the link comes through whole, without what a terminal adds")
        check(LINK not in repr(login), "and not in what a log would print of it")
        saw = it.saw()
        check(set(saw["env"]) - {"LC_CTYPE", "PWD", "SHLVL", "_"} <= {"PATH", "LANG", "HOME", "CLAUDE_CONFIG_DIR", "TMPDIR", "BROWSER"},
              "it gets nothing of the bot's environment", sorted(saw["env"]))
        folder = Path(saw["env"]["HOME"])
        check(folder.parent == account_login.root() and saw["env"]["CLAUDE_CONFIG_DIR"] == str(folder) and saw["mode"] == 0o700
              and saw["env"]["BROWSER"] == "/bin/true", "a folder of its own, for this user only, and no browser")
        check(it.token() == OLD_TOKEN, "nothing is changed while it waits")
        check(not logins.give_code("another", CODE) and logins.give_code(login.id, CODE) and login.link is None,
              "the code goes to this one only, and the link is gone after that")
        check(not logins.give_code(login.id, CODE), "and it takes one code")
        done = await ended(logins)
        check(done.step == "done" and it.told[:1] == [("in", str(it.account))], "it is done, and the bot is told", (done.step, done.text))
        now = json.loads(it.credentials.read_text(encoding="utf-8"))
        check(now["claudeAiOauth"]["refreshToken"] == NEW_TOKEN and now["mcpOAuth"] == it.old["mcpOAuth"],
              "the new login is in, and the logins of MCP servers are still there")
        check(stat.S_IMODE(it.credentials.stat().st_mode) == 0o600, "for this user only")
        check(it.settings.read_bytes() == settings, "the rest of the account's folder is as it was")
        check(sorted(p.name for p in it.account.iterdir()) == [".claude.json", ".credentials.json"], "and no copy of the old one is there")
        child = int((it.bin / "child").read_text())
        check(it.left() == [] and not alive(saw["pid"]) and await until(lambda: not alive(child), 3), "no folder and no process stays, not even one it started")
        await until(lambda: not logins._looks, 10)
        check(it.told == [("in", str(it.account))], "a login that holds is not mentioned again")
        login.ended_at -= account_login.KEEP_SECS + 1
        check(logins.current is None, "and after an hour nothing is said of it")


async def test_refused() -> None:
    print("\nLogins that must not go in")
    cases = (
        ("another account", {"who": who(OTHERS)}, "another account"),
        ("another organisation of the same person", {"who": who(MINE, OTHER_ORG)}, "another account"),
        ("a login that does not say whose it is", {"who": None}, "did not work"),
        ("a CLI that says it is signed out", {"status_says_no": True}, "did not work"),
        ("a wrong code, and the CLI ends", {"code": "something-else"}, "code did not work"),
        ("a wrong code, and the CLI asks again", {"code": "something-else", "asks_again": True}, "code did not work"),
        ("a login without a login in it", {"login": {"accessToken": "x"}}, "did not work"),
        ("a link to another host", {"link": "https://claude.ai.example.ts.net/oauth/authorize?x"}, "does not know"),
        ("a link that is not https", {"link": "http://claude.ai/oauth/authorize?state=xxxxxx"}, "does not know"),
        ("a link with a name in front", {"link": "https://claude.ai@example.ts.net/oauth/authorize"}, "does not know"),
        ("no link", {"no_link": "ends"}, "did not come"),
    )
    for label, how, says in cases:
        with place() as it:
            before = it.print_()
            got = await tried(it, **how)
            check(got.step == "failed" and says in got.text, f"{label}: refused", (got.step, got.text))
            check(it.print_() == before and it.told == [] and it.left() == [] and it.runs() == [],
                  "  and all is as it was", (it.print_() == before, it.told, it.left()))
    with place() as it:
        it.settings.write_text("{}", encoding="utf-8")
        got = await tried(it)
        check(got.step == "failed" and "at the PC" in got.text and not (it.bin / "saw.json").exists(),
              "a folder nobody knows the account of: refused before the CLI is even asked", got.text)
    with place() as it:
        config.CLAUDE_BINARY = str(it.bin / "not-there")
        got = await tried(it)
        check(got.step == "failed" and it.left() == [], "no CLI: refused, and no folder stays", got.text)
    with place() as it:
        # A kill takes a moment to arrive, longer on a busy machine. The folder waits for it.
        real, order = account_login._remove, []
        account_login._remove = lambda folder: (order.append(Path(f"/proc/{it.saw()['pid']}").exists()), real(folder))[1]
        try:
            got = await tried(it, code="something-else", asks_again=True)
        finally:
            account_login._remove = real
        check(got.step == "failed" and order == [False], "the folder goes only when the CLI is really gone", order)


async def test_the_folder_without_a_list() -> None:
    print("\nA bot without a list of accounts")
    with place() as it:
        config.CLAUDE_ACCOUNTS = []
        folder = it.folder / ".claude"
        it.account.rename(folder)
        it.account, it.credentials = folder, folder / ".credentials.json"
        (it.folder / ".claude.json").write_text(json.dumps({"oauthAccount": who()}), encoding="utf-8")
        (folder / ".claude.json").write_text(json.dumps({"oauthAccount": who(OTHERS)}), encoding="utf-8")
        check((await tried(it)).step == "done" and it.token() == NEW_TOKEN, "the CLI keeps whose it is next to that folder")


async def test_time() -> None:
    print("\nStopped, too late, and no answer")
    with place() as it:
        before = it.print_()
        logins = it.logins()
        login = logins.start(str(it.account))
        await until(lambda: login.step == "code", 10)
        check(not logins.stop("another") and logins.stop(login.id) and login.step == "failed" and login.link is None, "stopped at once")
        check(not logins.stop(login.id), "and once")
        await until(lambda: logins._task.done(), 5)
        check(it.print_() == before and it.left() == [] and it.runs() == [], "nothing changed and nothing stays")
        again = logins.start(str(it.account))
        check(again is not None and again.id != login.id and not logins.give_code(login.id, CODE), "another one can start, and the old one gets no code")
        await logins.close()
    for label, secs, how, code, says in (
        ("nobody came back with a code", {"LIMIT_SECS": 1.0}, {}, None, "more than ten minutes"),
        ("no link comes", {"LINK_SECS": 0.5}, {"no_link": "waits"}, None, "did not come"),
        ("no answer to the code", {"CHECK_SECS": 0.5}, {"silent": True}, "something", "No answer"),
    ):
        with place() as it, limits(**secs):
            before = it.print_()
            it.does(**how)
            logins = it.logins()
            login = logins.start(str(it.account))
            if code:
                await until(lambda: login.step == "code", 10)
                logins.give_code(login.id, code)
            got = await ended(logins)
            check(got.step == "failed" and says in got.text and it.print_() == before and it.left() == [] and it.runs() == [],
                  f"{label}: it ends by itself", got.text)


async def test_restart() -> None:
    print("\nThe bot stops halfway")
    with place() as it:
        before = it.print_()
        logins = it.logins()
        login = logins.start(str(it.account))
        await until(lambda: login.step == "code", 10)
        started = time.monotonic()
        await logins.close()
        check(time.monotonic() - started < 2 and it.print_() == before and it.left() == [] and it.runs() == [],
              "a stop of the bot ends it quickly, and nothing stays")
    with place() as it:
        # A bot that was killed cleans nothing up. This is what it leaves.
        folder = account_login.root() / "left-behind"
        folder.mkdir(parents=True)
        (folder / ".credentials.json").write_text("{}", encoding="utf-8")
        orphan = subprocess.Popen([sys.executable, str(it.cli), "auth", "login", "--claudeai"], env=account_login._environment(folder),
                                  stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, start_new_session=True)
        other = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"], env={"CLAUDE_CONFIG_DIR": str(it.account)})
        try:
            await until(lambda: (it.bin / "saw.json").exists(), 5)
            await asyncio.to_thread(account_login.clear_leftovers)
            check(orphan.wait(5) == -signal.SIGKILL and it.left() == [], "the next start ends what still runs and takes the folder away")
            check(other.poll() is None, "and leaves a session of the account alone")
        finally:
            for proc in (orphan, other):
                if proc.poll() is None:
                    proc.kill()
                proc.wait()
            orphan.stdin.close()
        await asyncio.to_thread(account_login.clear_leftovers)
        check(True, "a start with nothing to clear is fine")


async def test_writes() -> None:
    print("\nA write that fails")
    def fails(*_a: object, **_kw: object) -> None:
        raise OSError("no space left")

    def half(path: Path, text: str) -> None:
        path.write_text(text[: len(text) // 2] if NEW_TOKEN in text else text, encoding="utf-8")

    for label, writes in (("on the way", fails), ("and leaves half of it", half)):
        with place() as it:
            before, real = it.print_(), auth_sync.atomic_write_text
            auth_sync.atomic_write_text = writes
            try:
                got = await tried(it)
            finally:
                auth_sync.atomic_write_text = real
            check(got.step == "failed" and "could not be saved" in got.text and it.print_() == before and it.told == [],
                  f"{label}: the old login is there, with its old time", got.text)
    with place() as it:
        real, auth_sync.CREDENTIALS_PATH = auth_sync.CREDENTIALS_PATH, it.folder / "new" / ".credentials.json"
        try:
            check(auth_sync.write_credentials({"claudeAiOauth": {}}) and stat.S_IMODE(auth_sync.CREDENTIALS_PATH.stat().st_mode) == 0o600,
                  "one fetched from the other machine is for this user only as well")
        finally:
            auth_sync.CREDENTIALS_PATH = real


async def test_comes_back() -> None:
    print("\nThe old login comes back")
    refreshed = oauth("invented-refresh-third", 1)
    for label, login, back in (("a session that still ran wrote it", None, True), ("it refreshed the old one first", refreshed, True),
                               ("the new one was refreshed", oauth("invented-refresh-fourth", 28), False)):
        with place() as it, limits(LOOK_AGAIN_SECS=1.0):
            it.does()
            logins = it.logins()
            started = logins.start(str(it.account))
            await until(lambda: started.step == "code", 10)
            logins.give_code(started.id, CODE)
            await until(lambda: started.step == "done", 10)
            it.credentials.write_text(json.dumps({"claudeAiOauth": login} if login else it.old), encoding="utf-8")
            await until(lambda: not logins._looks, 10)
            check((started.step == "failed" and "came back" in started.text) == back and (("back", str(it.account)) in it.told) == back,
                  f"{label}: {'said' if back else 'fine'}", (started.step, it.told))


# --- What the bot does with it ----------------------------------------------------


def bot_for(it: Place):
    bot = new_bot()
    bot._runner = ClaudeRunner(store=bot._store)
    bot._ark = SimpleNamespace(sent=[])
    get = bot.get_channel

    async def send(content=None, *, embed=None, view=None):  # noqa: ANN001, ANN202
        bot._ark.sent.append(content or embed.title)

    bot.get_channel = lambda id_: SimpleNamespace(send=send) if id_ == bot._lobby_channel_id else get(id_)
    return bot, AppInbox(bot)


def one(accounts) -> object:  # noqa: ANN001
    return accounts.accounts[0]


async def said_no(work) -> str:  # noqa: ANN001
    try:
        await work
    except NotSent as exc:
        return f"{exc.args[0] if exc.args else ''} {exc}"
    return ""


async def test_the_panel() -> None:
    print("\nThe accounts in the app")
    with place() as it, limits(LOOK_AGAIN_SECS=0.2):
        bot, inbox = bot_for(it)
        folder, id_ = str(it.account), auth_health.account_id(str(it.account))
        now = one(await inbox.accounts())
        check((now.id, now.label, now.state, now.can) == (id_, "spare", "works", ("sign_in",)), "one that works can be signed in again too", now)
        check(str(it.folder) not in repr(now) and "example.com" not in repr(now), "no path and no address of it")

        bot._runner._record_auth_alert(folder)
        await account_alerts.look(bot)
        bad = one(await inbox.accounts())
        check(bad.state == "out" and bad.can == ("sign_in", "check", "retry", "wait") and bad.text and bad.since, "one Claude turned away", bad)

        def listed() -> list:
            return waiting.collect(bot._store, bot._forums.forum_projects)

        def not_held() -> list:
            return [k for k in notices.read(bot._store) if k.startswith("notice:login_not_held")]

        def waits() -> list[str]:
            return [i.detail for i in listed() if i.kind == "account"]

        check(len(waits()) == 1, "it stands in the list", waits())
        await inbox.on_account(id_, "wait")
        off = one(await inbox.accounts())
        check(waits() == [] and off.waits_until and "wait" not in off.can and "sign_in" in off.can, "waiting takes it off, and it still can be signed in", off)
        check("stale" in await said_no(inbox.on_account(id_, "wait")), "and it can't be done twice")
        check("not_found" in await said_no(inbox.on_account("nobody", "check")), "an account that is not there")
        await inbox.on_account(id_, "retry")
        check(bot._runner._pick_account() == folder and one(await inbox.accounts()).state == "out",
              "after \"try again\" the next task tries it, and only a run that works closes the matter")
        for reason in auth_health.NO_LOGIN_REASONS:
            bot._runner._record_auth_alert(folder, reason)
            can = one(await inbox.accounts()).can
            check("sign_in" not in can and "retry" in can and "stale" in await said_no(inbox.on_account(id_, "sign_in")),
                  f"signing in is not offered when it can't help ({reason})", can)
        bot._store.resolve_account_alert(folder)
        bot._store.drop_account_alert(folder)
        bot._runner.retry_account_now(folder)

        print("\nA login from there, to the end")
        bot._runner._record_auth_alert(folder)
        await account_alerts.look(bot)
        REAL_KEEP(bot._store, "login_not_held", id_, "It did not hold.")
        seen_before = len(bot._ark.sent)
        await inbox.on_account(id_, "sign_in")
        await inbox.on_account(id_, "sign_in")      # the answer to the first one got lost
        going = (await inbox.accounts())
        check(going.sign_in and going.sign_in.account == id_ and "sign_in" not in one(going).can, "it goes on", going.sign_in)
        await until(lambda: inbox._logins.current.step == "code", 10)
        now = (await inbox.accounts()).sign_in
        check(now.link == LINK and LINK not in repr(now), "the app gets the link, a log would not")
        state = json.dumps(bot._store._platform_state if hasattr(bot._store, "_platform_state") else {}, default=str)
        check(LINK not in state, "and it is not in the state")
        await inbox.sign_in_code(now.id, CODE)
        check("stale" in await said_no(inbox.sign_in_code(now.id, CODE)), "a second code comes too late")
        await until(lambda: inbox._logins.current.step == "done", 10)
        await until(lambda: len(bot._ark.sent) > seen_before, 5)
        check(one(await inbox.accounts()).state == "works" and waits() == [], "the account is back, and its notice is gone", (one(await inbox.accounts()), waits()))
        check(any("back in rotation" in t for t in bot._ark.sent), "Discord says so", bot._ark.sent)
        check(not not_held(), "what was said of the last try is gone")
        it.credentials.write_text(json.dumps(it.old), encoding="utf-8")
        await until(lambda: inbox._logins.current.step == "failed", 5)
        check(not_held(), "one that does not hold is said")

        print("\nStopping")
        await inbox.on_account(id_, "sign_in")
        await until(lambda: inbox._logins.current.step == "code", 10)
        await inbox.stop()
        check(it.left() == [], "a stop of the bot takes it along")
        check("unavailable" in await said_no(inbox.accounts()), "and nothing new starts")
    with place() as it:
        config.PROVIDER = "cursor"
        _, inbox = bot_for(it)
        got = await inbox.accounts()
        check(got.why_not == app_accounts.NOT_HERE and "sign_in" not in one(got).can, "where it can't work it says so")


async def test_fetching() -> None:
    print("\nA login from the other machine")
    this, that = 900000000000000001, 900000000000000002
    wrote: list[dict] = []

    def message(author: int, webhook: int | None = None):  # noqa: ANN202
        return SimpleNamespace(author=SimpleNamespace(id=author), webhook_id=webhook, content="x", delete=AsyncMock())

    async def pulled(*messages: object) -> tuple[str | None, int]:
        wrote.clear()

        async def history(limit: int):  # noqa: ANN202
            for m in messages:
                yield m

        bot = SimpleNamespace(user=SimpleNamespace(id=this), get_channel=lambda _id: SimpleNamespace(history=history))
        return await auth_sync.pull_credentials(bot, 1), len(wrote)

    names = ("parse_message", "decrypt", "write_credentials")
    saved, peer = {n: getattr(auth_sync, n) for n in names}, config.PEER_BOT_ID
    auth_sync.parse_message = lambda _c: ("another-pc", "payload")
    auth_sync.decrypt = lambda _p, _s: {"claudeAiOauth": {}}
    auth_sync.write_credentials = lambda data: wrote.append(data) or True
    try:
        config.PEER_BOT_ID = that
        stranger = message(900000000000000003)
        check(await pulled(stranger, message(this, webhook=5)) == (None, 0) and not stranger.delete.await_count, "one somebody else wrote is left alone")
        check(await pulled(stranger, message(that)) == ("another-pc", 1), "one of the other bot is taken")
        check(await pulled(message(this)) == ("another-pc", 1), "and one of this bot")
        config.PEER_BOT_ID = None
        check(await pulled(message(that)) == (None, 0), "with no other machine set up only this bot counts")
    finally:
        config.PEER_BOT_ID = peer
        for n, v in saved.items():
            setattr(auth_sync, n, v)


async def test_discords_buttons() -> None:
    print("\nOne core for Discord and the app")
    with place() as it:
        bot, _ = bot_for(it)
        folder = str(it.account)
        check(not taps.retry_account(bot, folder).done and not taps.snooze_account(bot, folder).done, "nothing to do for one that works")
        bot._runner._record_auth_alert(folder)
        check(taps.snooze_account(bot, folder).done and taps.retry_account(bot, folder).done, "and both work for one that is out")
        runner = MagicMock()
        runner.reconcile_account_health.side_effect = RuntimeError("somebody@example.com")
        taps.check_accounts(SimpleNamespace(_runner=runner))
        check(not any("somebody@example.com" in s for s in SEEN), "a check that breaks is logged by its name only")


# --- Over the line -----------------------------------------------------------------


async def test_routes() -> None:
    print("\nWhat a phone can ask")
    with stage() as (s, _):
        box = Postbox(s)
        async with serving(s, inbox=box) as server:
            phone, spare = await paired(server), auth_health.account_id(SPARE_ACCOUNT)
            check((await Phone(server).get("accounts"))[0] == 401, "nothing without a device")
            check((await Phone(server).post(f"accounts/{spare}/action", {"action": "sign_in"}))[0] == 401 and box.sign_in is None, "and nothing to do")
            status, now = await phone.get("accounts")
            check(status == 200 and [a["state"] for a in now["accounts"]] == ["works", "out"] and now["sign_in"] is None, "how they are", now)
            check(SPARE_ACCOUNT not in json.dumps(now), "without a folder in it")
            check((await phone.post(f"accounts/{spare}/action", {"action": "delete"}))[0] == 400, "only what an account can do")
            check((await phone.post("accounts/nobody/action", {"action": "check"}))[0] == 404, "only one that is there")
            status, now = await phone.post(f"accounts/{spare}/action", {"action": "sign_in"})
            check(status == 200 and now["sign_in"]["step"] in ("starting", "code"), "signing in starts", now)
            await until(lambda: box.sign_in.step == "code")
            status, headers, body = await phone.ask("GET", "/api/v1/accounts")
            id_ = json.loads(body)["sign_in"]["id"]
            check(json.loads(body)["sign_in"]["link"].startswith("https://claude.ai/") and headers["Cache-Control"] == "no-store", "the link is kept by nobody on the way")
            for bad in ("", "two words", "é", "x" * 1001, 5, None):
                status, got = await phone.post(f"sign-in/{id_}/code", {"code": bad})
                check(status == 400 and box.codes == 0, "something that can't be a code stays out", (type(bad).__name__, status))
            check((await phone.post("sign-in/another/code", {"code": CODE}))[0] == 409, "a code for another one")
            status, now = await phone.post(f"sign-in/{id_}/code", {"code": f" {CODE}\n"})
            check(status == 200 and box.codes == 1 and CODE not in json.dumps(now), "the code goes in, and is in no answer", now)
            await until(lambda: box.sign_in.step == "done")
            check([a["state"] for a in (await phone.get("accounts"))[1]["accounts"]] == ["works", "works"], "and it works")
            await phone.post(f"accounts/{spare}/action", {"action": "sign_in"})
            id_ = box.sign_in.id
            check((await phone.post(f"sign-in/{id_}/stop", {}))[1]["sign_in"]["step"] == "failed", "one can be stopped")
            check((await phone.ask("POST", f"/api/v1/sign-in/{id_}/code", body={"code": CODE}, Origin="https://example.ts.net",
                                   Content_Type="application/json"))[0] == 403, "another website can't give one")
            statuses = [(await phone.post(f"sign-in/{id_}/code", {"code": CODE}))[0] for _ in range(80)]
            check(429 in statuses, "guessing goes slowly", sorted(set(statuses)))


async def test_nothing_written_down() -> None:
    print("\nWhat is kept of it")
    event_log.stop(10)
    check(len([s for s in SEEN if "Sign-in" in s]) > 10, "the bot's log says that somebody signed in")
    secrets_ = (CODE, LINK, "INVENTED-LINK", "INVENTED-CODE", NEW_TOKEN, OLD_TOKEN)
    check(not [s for s in SEEN if any(x in s for x in secrets_)], "never the link, the code or the login", [s for s in SEEN if any(x in s for x in secrets_)][:1])
    kept = []
    for path in TMP.rglob("*"):
        # The invented account folders and the stand-in's own instructions are where they belong.
        if path.is_file() and path.name not in (".credentials.json", "how.json") and any(x.encode() in path.read_bytes() for x in secrets_):
            kept.append(str(path.relative_to(TMP)))
    check(EVENTS.exists() and not kept, "and no file has it, the event log and the state included", kept)


EVENTS = TMP / "events.db"
TESTS = [test_works, test_refused, test_the_folder_without_a_list, test_time, test_restart, test_writes, test_comes_back,
         test_the_panel, test_fetching, test_discords_buttons, test_routes, test_nothing_written_down]


async def main() -> None:
    for test in TESTS:
        try:
            await test()
        except Exception:
            traceback.print_exc()
            check(False, f"{test.__name__} ran to its end")


if __name__ == "__main__":
    handler = logging.Handler(logging.DEBUG)
    handler.emit = lambda r: SEEN.append(logging.Formatter().format(r))  # type: ignore[method-assign]
    logging.getLogger().addHandler(handler)
    logging.getLogger("bot").setLevel(logging.DEBUG)
    try:
        if sys.platform == "linux":
            event_log.start(EVENTS)
            asyncio.run(main(), debug=False)
        else:
            print("SKIP: signing in from the app is only there on Linux")
    finally:
        shutil.rmtree(TMP, ignore_errors=True)
    print(f"\n{'FAIL' if FAILS else 'OK'}: {len(FAILS)} failure(s)")
    for label in FAILS:
        print(f"  - {label}")
    sys.exit(1 if FAILS else 0)
