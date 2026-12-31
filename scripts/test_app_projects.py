"""Harness: projects from the own app (``bot/discord/app_projects.py``), and the one
place that makes, adds, hides and describes them for Discord as well
(``bot/engine/projects.py``, ``bot/engine/workspace.py``).

    python scripts/test_app_projects.py

Real folders and real git, all under a throwaway folder. ``gh`` is a script of our own:
nothing here can make a repo on GitHub. No live bot, no Discord, no network.
"""

from __future__ import annotations

import _bootstrap  # noqa: F401

import asyncio
import contextlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import traceback
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import discord

import test_app_inbox as base
from test_app_closing import world
from test_app_inbox import KEY, TMP, check, new_id, patched, refused, running, settle

from bot import config
from bot.app_server.inbox import NewProject, NotSent
from bot.discord import app_projects, channels, forums, wizard
from bot.engine import commands, projects, repo_desc, workspace
from bot.store.records import DeployState
from bot.store.state import StateStore

FAILS = base.FAILS


async def words(work) -> str:  # noqa: ANN001
    """What the owner reads when it was refused."""
    try:
        return f"no: {await work}"
    except NotSent as exc:
        return str(exc.message)


def about(store, name: str) -> str:  # noqa: ANN001
    return (store.get_repo_description_entry(name) or {}).get("text", "")


def git(folder: Path, *args: str) -> None:
    subprocess.run(["git", *args], cwd=folder, check=True, capture_output=True)


@contextlib.contextmanager
def github(says: str = "", code: int = 0):  # noqa: ANN201
    """A ``gh`` that writes down what it was asked. Nothing else is called that here."""
    folder = Path(tempfile.mkdtemp(dir=TMP))
    asked = folder / "asked"
    script = folder / "gh"
    script.write_text(f'#!/bin/sh\nprintf "%s\\n" "$*" >> "{asked}"\nprintf "%s" "{says}" >&2\nexit {code}\n')
    script.chmod(0o755)
    before = os.environ["PATH"]
    os.environ["PATH"] = f"{folder}:{before}"
    try:
        yield lambda: asked.read_text().splitlines() if asked.exists() else []
    finally:
        os.environ["PATH"] = before


@contextlib.contextmanager
def without_github():  # noqa: ANN201
    """git is there, ``gh`` is not."""
    folder = Path(tempfile.mkdtemp(dir=TMP))
    (folder / "git").symlink_to(shutil.which("git"))
    before = os.environ["PATH"]
    os.environ["PATH"] = str(folder)
    try:
        yield
    finally:
        os.environ["PATH"] = before


@contextlib.contextmanager
def places(*names: str):  # noqa: ANN201
    """A folder with projects in it, and a bot whose projects are there."""
    root = Path(os.path.realpath(tempfile.mkdtemp(dir=TMP))) / "work"
    root.mkdir()
    bot, inbox, _ = world()
    for name in list(bot._store.list_repos()):
        bot._store.remove_repo(name)
    for name in ("harbor", "ferry", *names):
        (root / name).mkdir()
    for name in ("harbor", "ferry"):
        bot._store.add_repo(name, str(root / name))
    bot._store.switch_repo("harbor")
    bot.told = []
    for name in ("on_repo_added", "on_repo_visibility_changed", "on_repo_meta_changed"):
        async def told(*args: object, name: str = name) -> None:
            bot.told.append((name, *args))

        setattr(bot.posts, name, told)
    with patched(config, WORKSPACE_ROOTS=str(root), DATA_DIR=root / "data"):
        yield root, bot, inbox


async def folder(inbox, name: str) -> str:  # noqa: ANN001
    return next(f.id for f in (await inbox.project_folders()).folders if f.name == name)


async def test_names() -> None:
    print("\nNames")
    store = StateStore(Path(tempfile.mkdtemp(dir=TMP)) / "state.json", TMP / "results")
    for name in ("harbor", "smart-home", "the_deep"):
        store.add_repo(name, f"/x/{name}")
    store.set_repo_dormant("smart-home", True)

    def why(name: str, **more: bool) -> str | None:
        try:
            projects.check_name(store, name, **more)
        except projects.Refused as no:
            return no.why
        return None

    for bad in ("", "a b", "a/b", "../x", "/etc", ".hidden", "-rf", "--public", "list", "Clear", "x" * 65, "naïve", "a\n"):
        check(why(bad) == "invalid", f"not a name: {bad[:12]!r}")
    check(why("harbor") == "taken" and why("harbor", similar_ok=True) == "taken", "a taken name is refused, also when a similar one is fine")
    check(why("Harbor", similar_ok=True) == "taken", "and one that would have the same forum")
    check(channels.sanitize_channel_name("Harbor") == channels.sanitize_channel_name("harbor"), "which is what Discord makes of it")
    check(why("smarthome") == "similar" and why("smarthome", similar_ok=True) is None, "a similar one is asked about, a hidden one counts")
    check(why("lighthouse") is None, "another one is fine")
    with projects._claiming("lighthouse"):
        check(why("lighthouse", similar_ok=True) == "taken", "a name that is being made is taken")
    check(why("lighthouse") is None, "and free again after that")


class Said:
    """What Discord says."""

    def __init__(self, store) -> None:  # noqa: ANN001
        self.sent: list[str] = []
        self.ctx = SimpleNamespace(store=store, messenger=self, channel_id="1", repo_name=None, platform="test")

    async def send_text(self, _channel: str, text: str, **_kw: object) -> None:
        self.sent.append(text)

    def __getattr__(self, _name: str):  # noqa: ANN204
        return AsyncMock()

    async def repo(self, text: str) -> tuple[bool, str]:
        self.sent.clear()
        return await commands.on_repo(self.ctx, text), " ".join(self.sent)


async def test_discord() -> None:
    print("\nThe same in Discord")
    with places("other", "harbors", "lamp") as (root, bot, _), github() as asked:
        store, said = bot._store, Said(bot._store)
        done, text = await said.repo(f"add harbor {root / 'other'}")
        check(not done and "already exists" in text and store.list_repos()["harbor"] == str(root / "harbor"),
              "/repo add no longer points a project at another folder", text)
        done, text = await said.repo(f"add harbor {root / 'harbor'}")
        check(done and text.startswith("Repo 'harbor' added"), "the same one once more is fine")
        done, text = await said.repo(f"add harbors {root / 'harbors'}")
        check(not done and "Similar repo(s) already registered: harbor." in text and "--force" in text and "harbors" not in store.list_repos(),
              "a similar name is asked about", text)
        done, text = await said.repo(f"add harbors {root / 'harbors'} --force")
        check(done and text == f"Repo 'harbors' added: {root / 'harbors'}", "and goes in with --force", text)
        done, text = await said.repo(f'add lamp "{root / "lamp"}"')
        check(done and store.list_repos()["lamp"] == str(root / "lamp"), "with quotes, as ever")
        done, text = await said.repo(f"create quay {root / 'quay'} --github")
        check(done and "nothing to push yet" in text and asked() == [f"repo create quay --private --source {root / 'quay'}"],
              "a new one on GitHub has nothing to push, and says so", (text, asked()))
        check(store.get_active_repo()[0] == "quay", "and there it does become the active one")
        (root / "full").mkdir()
        git(root / "full", "init", "-q")
        done, text = await said.repo(f"create full {root / 'full'} --github --public")
        check(done and "already a git repo" in text and len(asked()) == 1, "a folder that is a repo is taken as it is, and stays off GitHub", text)

        outcomes = [await commands.on_repo(said.ctx, f'add {name} "{root / "other"}"') for name in ("harbor", "fresh")]
        check(outcomes == [False, True], "the wizard hears whether it was added, and does not look the name up")
        source = Path(wizard.__file__).read_text()
        check(source.count("if await commands.on_repo(") == 2, "and goes by that in both its forms")


async def test_folders() -> None:
    print("\nWhat can be picked")
    with places("lamp", "old lamp") as (root, bot, inbox):
        outside = root.parent / "outside"
        outside.mkdir()
        (root / ".hidden").mkdir()
        (root / ".worktrees").mkdir()
        (root / "data").mkdir()
        (root / "a file").write_text("x")
        (root / "way-out").symlink_to(outside)
        (root / "way-in").symlink_to(root / "lamp")
        (root / "nowhere").symlink_to(root / "gone")
        (root / "lamp" / "inside").mkdir()
        os.utime(root / "old lamp", (1, 1))
        os.utime(root / "lamp", (time.time() + 60,) * 2)
        now = await inbox.project_folders()
        names = [f.name for f in now.folders]
        check(sorted(names) == ["ferry", "harbor", "lamp", "old lamp"], "folders right below, no links, files, dots or the bot's data", names)
        check(names[0] == "lamp" and names[-1] == "old lamp", "newest first", names)
        check({f.name: f.project for f in now.folders} == {"ferry": "ferry", "harbor": "harbor", "lamp": None, "old lamp": None},
              "each says whether it is a project")
        check([r.name for r in now.roots] == ["work"] and str(root) not in repr(now), "no path in it", now)

        lamp = await folder(inbox, "lamp")
        for bad in ("..", "/etc", str(outside), str(root / "lamp"), "../outside", ".", "", ".hidden", "data", now.roots[0].id, lamp + "/inside"):
            check(await refused(inbox.add_project(new_id(), NewProject("tower", folder=bad))) == "stale", f"not to be picked: {bad.replace(str(root), '')[:20]!r}")
        for bad in ("..", "/etc", str(root), lamp):
            check(await refused(inbox.add_project(new_id(), NewProject("tower", root=bad))) == "stale", f"nor a place for a new one: {bad.replace(str(root), '')[:20]!r}")
        for bad in ("..", "../outside/x", "/etc/x", "a/b", ".git"):
            check(await refused(inbox.add_project(new_id(), NewProject(bad, root=now.roots[0].id))) == "bad_request", f"nor a name that leads out: {bad!r}")

        (root / "lamp").rename(root / "lamp-moved")
        (root / "lamp").symlink_to(outside)
        check(await refused(inbox.add_project(new_id(), NewProject("tower", folder=lamp))) == "stale",
              "a folder that became a link in between is not taken")
        (root / "lamp").unlink()
        (root / "lamp").mkdir()
        check(await refused(inbox.add_project(new_id(), NewProject("tower", folder=lamp))) == "stale", "nor another one with its name")
        check(sorted(bot._store.list_repos()) == ["ferry", "harbor"] and not list(outside.iterdir()), "nothing was added by any of it")
        check(await refused(inbox.add_project(new_id(), NewProject("tower", folder=await folder(inbox, "ferry")))) == "stale",
              "one that is a project already is no new one")

        link = root.parent / "link"
        link.symlink_to(root)
        with patched(config, WORKSPACE_ROOTS=f"{link},{root},{root / 'nothing'}"):
            check(len((await inbox.project_folders()).roots) == 1, "a place named twice is one, one that is gone is none")

    print("\nPlaces nobody named")
    with places() as (root, bot, inbox):
        home = root.parent / "home"
        (home / "secret-things").mkdir(parents=True)
        (home / "code" / "boat").mkdir(parents=True)
        (home / ".config" / "tool").mkdir(parents=True)
        (home / "bot" / ".worktrees" / "t-1").mkdir(parents=True)
        for name, path in {"one": home / "one", "two": home / "code" / "boat", "three": home / ".config" / "tool",
                           "four": home / "bot" / ".worktrees" / "t-1"}.items():
            path.mkdir(exist_ok=True)
            bot._store.add_repo(name, str(path))
        with patched(config, WORKSPACE_ROOTS=""), patched(Path, home=staticmethod(lambda: home)):
            now = await inbox.project_folders()
            check(sorted(r.name for r in now.roots) == ["code", "work"], "not the home folder, nothing hidden, no worktrees", now.roots)
        with patched(config, WORKSPACE_ROOTS=str(home)), patched(Path, home=staticmethod(lambda: home)):
            now = await inbox.project_folders()
            check([r.name for r in now.roots] == ["home"] and "secret-things" in [f.name for f in now.folders], "unless the owner names it")
        with patched(config, WORKSPACE_ROOTS=str(root / "data")):
            (root / "data").mkdir()
            check((await inbox.project_folders()).roots == (), "never the bot's own data, named or not")


async def test_slow_disk() -> None:
    print("\nA disk that does not answer")
    with places("lamp") as (_, bot, inbox):
        free = threading.Event()

        def stuck(*_a: object) -> None:
            free.wait(20)

        with patched(workspace, _look=stuck, LOOK_SECS=0.05):
            began = time.monotonic()
            check([await refused(inbox.project_folders()) for _ in range(5)] == ["unavailable"] * 5, "is said")
            check(time.monotonic() - began < 2 and workspace._under_way == 3, "without piling up threads", workspace._under_way)
            check(await refused(inbox.add_project(new_id(), NewProject("tower", folder="x"))) == "unavailable" and "tower" not in bot._store.list_repos(),
                  "and nothing is added")
        free.set()
        for _ in range(100):
            if workspace._under_way == 0:
                break
            await asyncio.sleep(0.01)
        check(workspace._under_way == 0 and len((await inbox.project_folders()).folders) == 3, "after that it works again")


async def test_add() -> None:
    print("\nAdding a folder")
    async with running() as log:
        with places("lamp", "harbors", "ferries") as (root, bot, inbox):
            (root / "lamp" / "README.md").write_text("# Lamp\n\nTurns the light on at dusk.\n")
            before = sorted(p.name for p in (root / "lamp").iterdir())
            one = new_id()
            asked = NewProject("lamp", folder=await folder(inbox, "lamp"))
            both = await asyncio.gather(inbox.add_project(one, asked), inbox.add_project(one, asked))
            await settle()
            store = bot._store
            check(both == ["lamp", "lamp"] and store.list_repos()["lamp"] == str(root / "lamp"), "it is a project", both)
            check(bot.told == [("on_repo_added", "lamp")], "with a forum, asked for once", bot.told)
            check(sorted(p.name for p in (root / "lamp").iterdir()) == before, "and nothing in the folder was touched")
            check(store.get_active_repo()[0] == "harbor", "it did not become the active one in Discord")
            check(about(store, "lamp") == "Turns the light on at dusk.", "it has its description", about(store, "lamp"))
            check(await inbox.add_project(one, asked) == "lamp" and len(bot.told) == 1, "the same tap once more is the same project")
            check(await refused(inbox.add_project(new_id(), NewProject("lamp", folder=await folder(inbox, "harbors")))) == "bad_request",
                  "a taken name is refused")

            tap = NewProject("harbors", folder=await folder(inbox, "harbors"))
            said = await words(inbox.add_project(two := new_id(), tap))
            check(said == "You already have harbor. Is this another project?" and store.get_app_send(two) is None, "a similar one is asked about", said)
            store.set_repo_dormant("ferry", True)
            said = await words(inbox.add_project(new_id(), NewProject("ferrys", folder=await folder(inbox, "ferries"))))
            check("ferry (hidden)" in said, "a hidden one too, and it says that it is hidden", said)
            check(await inbox.add_project(new_id(), NewProject("harbors", folder=tap.folder, similar_ok=True)) == "harbors", "and goes in when that is fine")
            check(await words(inbox.add_project(new_id(), NewProject(KEY, folder=tap.folder))) == app_projects._KEY_IN_NAME, "a key is no name")
            check(KEY not in json.dumps(store.get_app_send(two) or {}), "and is kept nowhere")

            print("\nTwo at once")
            taps = [inbox.add_project(new_id(), NewProject("tower", root=(await inbox.project_folders()).roots[0].id)) for _ in range(2)]
            got = await asyncio.gather(*(refused(t) for t in taps))
            check(sorted(got) == ["bad_request", "no: tower"], "one name for two is one project", got)
            await settle()

            print("\nAfter a restart in between")
            cut = new_id()
            store.put_app_send(cut, "project:quay", [])
            check(await inbox.add_project(cut, NewProject("quay", root=(await inbox.project_folders()).roots[0].id)) == "quay",
                  "a tap that was cut off starts over")
            await settle()
    check("lamp" not in json.dumps(log.events), "none of it is in the event log")


async def test_new() -> None:
    print("\nA new one")
    with places("lamp") as (root, bot, inbox), github() as asked:
        place = (await inbox.project_folders()).roots[0].id
        check(await inbox.add_project(new_id(), NewProject("tower", root=place)) == "tower", "is made")
        await settle()
        check((root / "tower" / ".git").is_dir() and asked() == [] and bot._store.list_repos()["tower"] == str(root / "tower"),
              "a folder with git in it, and GitHub hears nothing", asked())
        check(bot._store.get_active_repo()[0] == "harbor", "it is not the active one in Discord")
        said = await words(inbox.add_project(new_id(), NewProject("lamp", root=place)))
        check("There is a folder with that name already" in said and "lamp" not in bot._store.list_repos() and not (root / "lamp" / ".git").exists(),
              "a folder that is there is not taken over", said)
        (root / "dangling").symlink_to(root / "gone")
        check(await refused(inbox.add_project(new_id(), NewProject("dangling", root=place))) == "bad_request" and not (root / "gone").exists(),
              "nor a link that leads nowhere")

        def broken(*_a: object, **_kw: object) -> None:
            raise subprocess.CalledProcessError(1, ["git", str(root)])

        with patched(projects.subprocess, run=broken):
            said = await words(inbox.add_project(new_id(), NewProject("pier", root=place)))
        check(said == app_projects._NOT_MADE and not (root / "pier").exists() and "pier" not in bot._store.list_repos(), "when git fails nothing stays behind", said)

        print("\nGitHub")
        await inbox.add_project(new_id(), NewProject("quay", root=place, github=True))
        await settle()
        check(asked() == [f"repo create quay --private --source {root / 'quay'}"], "private, always", asked())
        told = [o for o in inbox.desk().outcomes if o.repo == "quay"]
        check([(o.title, o.ok) for o in told] == [("Made on GitHub", True)], "and it is told", told)
    with places() as (root, bot, inbox), github("GraphQL: Name already exists on this account", 1):
        place = (await inbox.project_folders()).roots[0].id
        check(await inbox.add_project(new_id(), NewProject("quay", root=place, github=True)) == "quay", "a GitHub that refuses")
        await settle()
        told = [o for o in inbox.desk().outcomes if o.repo == "quay"]
        check("quay" in bot._store.list_repos() and (root / "quay" / ".git").is_dir(), "leaves a project that works")
        check(len(told) == 1 and not told[0].ok and "Name already exists" in told[0].text and "works" in told[0].text and str(root) not in told[0].text,
              "and says both", told)
    with places() as (root, bot, inbox), without_github():
        now = await inbox.project_folders()
        check(not now.github, "without the program it is not offered")
        await inbox.add_project(new_id(), NewProject("quay", root=now.roots[0].id, github=True))
        await settle()
        told = [o for o in inbox.desk().outcomes if o.repo == "quay"]
        check("quay" in bot._store.list_repos() and "not on this machine" in told[0].text, "and asked all the same it says why not", told)


async def test_slow_add() -> None:
    print("\nOne that takes long")
    with places("lamp") as (root, bot, inbox):
        go = threading.Event()
        real = projects._prepare

        def slow(*args: object):  # noqa: ANN202
            go.wait(10)
            return real(*args)

        place = (await inbox.project_folders()).roots[0].id
        with patched(app_projects, ANSWER_SECS=0.05), patched(projects, _prepare=slow):
            one, tap = new_id(), NewProject("tower", root=place)
            check(await words(inbox.add_project(one, tap)) == app_projects._TAKES_LONGER, "the app hears so")
            go.set()
            await settle()
            check("tower" in bot._store.list_repos() and await inbox.add_project(one, tap) == "tower", "and it goes on, once")
            go.clear()
            two = new_id()
            (root / "pier").mkdir()
            check(await words(inbox.add_project(two, NewProject("pier", root=place))) == app_projects._TAKES_LONGER, "when that ends in a no")
            go.set()
            await settle()
            told = [o for o in inbox.desk().outcomes if not o.ok]
            check(len(told) == 1 and told[0].title == "pier was not added", "it is told after all", told)


async def test_hide() -> None:
    print("\nHiding")
    with places() as (_, bot, inbox):
        store = bot._store
        await inbox.hide_project("ferry", True)
        check(store.is_repo_dormant("ferry"), "at once")
        await inbox.hide_project("ferry", True)
        await settle()
        check(bot.told == [("on_repo_visibility_changed", "ferry", True)], "its forum moves once", bot.told)
        await inbox.hide_project("ferry", False)
        await settle()
        check(not store.is_repo_dormant("ferry") and bot.told[-1] == ("on_repo_visibility_changed", "ferry", False), "and back")
        store.set_deploy_state("harbor", DeployState(self_managed=True))
        check(await refused(inbox.hide_project("harbor", True)) == "bad_request" and not store.is_repo_dormant("harbor"), "not the bot's own")
        check(await refused(inbox.hide_project("nothing", True)) == "not_found", "nor one that is not there")

        async def broken(*_a: object) -> None:
            raise RuntimeError("no")

        bot.posts.on_repo_visibility_changed = broken
        await inbox.hide_project("ferry", True)
        await settle()
        check(store.is_repo_dormant("ferry"), "also when Discord refuses to move the forum")


async def test_description() -> None:
    print("\nThe description")
    async with running() as log:
        with places() as (root, bot, inbox):
            store, ferry = bot._store, root / "ferry"
            (ferry / "README.md").write_text("# Ferry\n\nTimes of the ferries.\n")
            await repo_desc.refresh_repo_description(store, "ferry", str(ferry))
            check(about(store, "ferry") == "Times of the ferries." and "ferry" not in inbox._look(time.time()).by_hand, "it starts as its own")
            await inbox.describe_project("ferry", "  When the  ferries\nleave ")
            await settle()
            check(about(store, "ferry") == "When the ferries leave", "written by hand, on one line", about(store, "ferry"))
            check(json.loads((ferry / ".claude" / "repo.json").read_text())["description"] == "When the ferries leave"
                  and bot.told == [("on_repo_meta_changed", "ferry")], "where /repo desc puts it, and Discord shows it")
            cap = inbox._look(time.time())
            check("ferry" in cap.by_hand and "harbor" not in cap.by_hand, "the app knows which of the two it is")
            await inbox.describe_project("ferry", "")
            check(about(store, "ferry") == "Times of the ferries." and "ferry" not in inbox._look(time.time()).by_hand, "empty is its own again")
            check(await refused(inbox.describe_project("ferry", "x" * 121)) == "bad_request", "no more than a line")
            check(await words(inbox.describe_project("ferry", f"Uses {KEY}")) == app_projects._KEY_IN_TEXT, "no key in it")
            check(await refused(inbox.describe_project("nothing", "x")) == "not_found", "not of one that is not there")

            shutil.rmtree(ferry / ".claude", ignore_errors=True)
            outside = root.parent / "elsewhere"
            outside.mkdir()
            (ferry / ".claude").symlink_to(outside)
            check(await words(inbox.describe_project("ferry", "Boats")) == app_projects._NOT_WRITTEN and not list(outside.iterdir()),
                  "it never lands outside the project")
            (ferry / ".claude").unlink()

            async def full(*_a: object) -> None:
                raise OSError(28, "No space left on device", str(ferry))

            with patched(projects, describe=full):
                said = await words(inbox.describe_project("ferry", "Boats"))
            check(said == app_projects._NOT_WRITTEN and str(root) not in said, "a disk that is full, without a path in what it says", said)
    check(KEY not in json.dumps(log.events), "and a key is not in the event log")


async def test_refused_forum() -> None:
    print("\nA forum that Discord refuses")
    with places("lamp") as (root, bot, inbox):
        guild, category = MagicMock(spec=discord.Guild), MagicMock(spec=discord.CategoryChannel)
        forum = MagicMock(spec=discord.ForumChannel, id=9001, available_tags=[])
        guild.get_channel = lambda id_: {7: category, 9001: forum}.get(id_)
        client = MagicMock()
        client.get_guild = lambda _id: guild
        real = forums.ForumManager(client, bot._store, 1, category_id=7)
        tries = []

        async def ensure(*_a: object, **_kw: object) -> object:
            tries.append(1)
            if len(tries) == 1:
                raise discord.Forbidden(MagicMock(status=403, reason="no"), "no")
            return forum

        async def added(name: str) -> None:
            with contextlib.suppress(discord.Forbidden):     # as DiscordMessenger.on_repo_added does
                await real.get_or_create_forum(name)

        bot.posts.on_repo_added = added
        post = SimpleNamespace(id=9002)
        with patched(channels, ensure_forum=ensure, create_forum_post=AsyncMock(return_value=(post, None))), \
                patched(forums, load_access_config=lambda: SimpleNamespace()), \
                patched(forums.access_mod, buttons_disabled_for=lambda *_a: False), \
                patched(real, _auto_follow_thread=AsyncMock()):
            await inbox.add_project(new_id(), NewProject("lamp", folder=await folder(inbox, "lamp")))
            await settle()
            check("lamp" in bot._store.list_repos() and "lamp" not in real.forum_projects and tries == [1], "the project is there without one")
            thread = await real.get_or_create_session_thread("lamp", None, "new-session")
            check(thread is post and real.forum_projects["lamp"].forum_channel_id == "9001" and "9002" in real.forum_projects["lamp"].threads,
                  "and its first session makes it")


async def main() -> int:
    for test in [value for name, value in globals().items() if name.startswith("test_") and callable(value)]:
        try:
            await test()
        except Exception:
            traceback.print_exc()
            FAILS.append(f"{test.__name__} crashed")
    print(f"\n{'All checks passed.' if not FAILS else f'{len(FAILS)} FAILED: ' + '; '.join(FAILS)}")
    return 1 if FAILS else 0


if __name__ == "__main__":
    try:
        code = asyncio.run(main())
    finally:
        shutil.rmtree(TMP, ignore_errors=True)
    sys.exit(code)
