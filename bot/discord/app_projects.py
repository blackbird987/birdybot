"""Projects from the own app: adding one, making one, hiding it and its description.

A tap is answered once the project is registered. Its forum in Discord, its
description and GitHub follow, and what GitHub said is an outcome like that of a deploy.

Docs: docs/design/app-server.md, "Projects: rules that must hold".
"""

from __future__ import annotations

import asyncio
import logging
import os
import shutil

from bot import secret_detect
from bot.app_server.inbox import Folders, NewProject, NotSent, PickFolder, PickRoot
from bot.app_server.text import plain_line
from bot.discord.app_settings import AppSettings
from bot.engine import projects, quiet, repo_desc, waiting, workspace

log = logging.getLogger(__name__)

ANSWER_SECS = 8.0        # after that the app hears that it takes longer
_WRITE_SECS = 5.0
NAME_CHARS = 80

_KEY_IN_NAME = "That looks like a key or a password, so it was not used as a name and nothing was kept of it."
_KEY_IN_TEXT = "That looks like it has a key or a password in it, so nothing was kept of it."
_BAD_NAME = ("A name is letters, digits, - and _, 64 at the most. It can't start with a hyphen, and a few words "
             "the bot uses itself are taken.")
_SLOW_DISK = "The disk does not answer right now. Try again in a moment."
_GONE = "That folder changed or is gone. Pick one from the list as it is now."
_TAKES_LONGER = "It takes longer than usual. The project shows up under Projects when it is there."
_NOT_MADE = "The folder could not be made, so nothing was added. The bot's log has the details."
_NOT_WRITTEN = "The bot could not write it in the project's folder, so nothing changed."


class AppProjects(AppSettings):
    """Projects, on top of the other taps."""

    def __init__(self, bot) -> None:
        super().__init__(bot)
        # What is being added, by the id of its tap: None once it is there, else the no.
        self._adding: dict[str, asyncio.Future[NotSent | None]] = {}

    # --- a new one ---

    async def project_folders(self) -> Folders:
        self._check_ready()
        found = await self._places()
        return Folders(
            tuple(PickRoot(r.id, plain_line(r.name, NAME_CHARS)) for r in found.roots),
            tuple(PickFolder(f.id, plain_line(f.name, NAME_CHARS), f.root.id, f.project, f.changed)
                  for f in found.folders),
            github=shutil.which("gh") is not None)

    async def _places(self) -> workspace.Workspace:
        try:
            return await workspace.look(self._bot._store.list_repos())
        except workspace.TooSlow:
            raise NotSent("unavailable", _SLOW_DISK) from None

    async def add_project(self, client_id: str, wanted: NewProject) -> str:
        store = self._bot._store
        about = f"project:{wanted.name}"
        there = self._adding.get(client_id)
        if there is None:
            if (earlier := store.get_app_send(client_id)) is not None:
                # One that is not there was cut off by a restart, and starts over.
                if (name := earlier["thread_id"].removeprefix("project:")) in store.list_repos():
                    return name
            self._check_ready()
            if client_id in self._open:
                raise NotSent("bad_request", "That id is taken.")
            self._needs_discord("Adding a project")
            # Before anything is kept, and the refusal does not repeat it.
            if secret_detect.scan(wanted.name):
                raise NotSent("bad_request", _KEY_IN_NAME)
            try:
                projects.check_name(store, wanted.name, similar_ok=wanted.similar_ok)
            except projects.Refused as no:
                raise self._refusal(no) from None
            quiet.note_owner_seen(store)
            store.put_app_send(client_id, about, [])
            there = self._adding[client_id] = asyncio.get_running_loop().create_future()
            self._start_turn(self._add(client_id, wanted, there))
        done, _ = await asyncio.wait({there}, timeout=ANSWER_SECS)
        if not done:
            raise NotSent("unavailable", _TAKES_LONGER)
        if (no := there.result()) is not None:
            raise no
        return wanted.name

    async def _add(self, client_id: str, wanted: NewProject, there: asyncio.Future) -> None:
        store, name = self._bot._store, wanted.name
        began = asyncio.get_running_loop().time()
        no: NotSent | None = NotSent("unavailable", _NOT_MADE)
        try:
            path = await self._register(wanted)
            no = None
        except NotSent as exc:
            no = exc
        except Exception as exc:
            log.error("App: adding a project failed (%s)", type(exc).__name__)
        finally:
            if no is not None:
                store.drop_app_send(client_id)
                if asyncio.get_running_loop().time() - began >= ANSWER_SECS:     # nobody waits for the answer
                    self._ended(f"project:{name}", None, f"{name} was not added", no.message, ok=False)
            self._adding.pop(client_id, None)
            there.set_result(no)
        if no is not None:
            return
        log.info("App: a project was added")
        waiting.notify_changed()
        try:
            await projects.settle(store, self._bot.messenger, name, path)
        except Exception as exc:
            log.warning("App: a new project has no forum or description yet (%s)", type(exc).__name__)
        if wanted.github and wanted.root:
            await self._to_github(name, path)
        waiting.notify_changed()

    async def _register(self, wanted: NewProject) -> str:
        store = self._bot._store
        now = await self._places()
        try:
            if wanted.root:
                root = next((r for r in now.roots if r.id == wanted.root), None)
                if root is None:
                    raise NotSent("stale", _GONE)
                return (await projects.create(store, wanted.name, root.path / wanted.name,
                                              similar_ok=wanted.similar_ok, switch=False, only_new=True)).path
            folder = next((f for f in now.folders if f.id == wanted.folder), None)
            if folder is None:
                raise NotSent("stale", _GONE)
            if folder.project:
                raise NotSent("stale", f"That folder is a project already: {folder.project}.")
            projects.add(store, wanted.name, str(folder.path), similar_ok=wanted.similar_ok)
            return str(folder.path)
        except projects.Refused as no:
            raise self._refusal(no) from None

    def _refusal(self, no: projects.Refused) -> NotSent:
        """In the words of the app: those of Discord are about commands, and can have a path in them."""
        names = projects.labels(self._bot._store, no.similar)
        if no.why == "invalid":
            return NotSent("bad_request", _BAD_NAME)
        if no.why == "taken":
            return NotSent("bad_request", f"That name is too close to a project you have: {names}. Pick another one.")
        if no.why == "similar":
            return NotSent("similar", f"You already have {names}. Is this another project?")
        if no.why == "exists":
            return NotSent("bad_request", "There is a folder with that name already. Pick it from the "
                                          "folders, or take another name.")
        log.warning("App: a project was not made (%s)", type(no.__cause__).__name__)
        return NotSent("unavailable", _NOT_MADE)

    async def _to_github(self, name: str, path: str) -> None:
        try:
            problem = await projects.put_on_github(name, path, "private")
        except FileNotFoundError:
            problem = "The GitHub program (gh) is not on this machine"
        except Exception as exc:
            log.error("App: making a repo on GitHub failed (%s)", type(exc).__name__)
            problem = "The bot's log has the details"
        if problem:
            text = f"{plain_line(problem, 300).rstrip('.')}. The project itself is on the PC and works."
            self._ended(f"project:{name}", name, "Not made on GitHub", text, ok=False)
        else:
            self._ended(f"project:{name}", name, "Made on GitHub", "It is private.", ok=True)

    # --- one that is there ---

    async def hide_project(self, name: str, hidden: bool) -> None:
        self._check_ready()
        store = self._bot._store
        if name not in store.list_repos():
            raise NotSent("not_found", "The bot does not have this project any more.")
        if hidden and projects.is_own(store, name):
            raise NotSent("bad_request", "The bot's own project stays: its page in Discord is where the bot is run from.")
        quiet.note_owner_seen(store)
        if store.is_repo_dormant(name) == hidden:
            return
        projects.set_hidden(store, name, hidden)
        # Its forum moves after the answer: Discord can take its time.
        self._start_turn(projects.move_forum(self._bot.messenger, name, hidden))
        waiting.notify_changed()

    async def describe_project(self, name: str, text: str) -> None:
        """Empty is back to what the project says of itself."""
        self._check_ready()
        store = self._bot._store
        path = store.list_repos().get(name)
        if path is None:
            raise NotSent("not_found", "The bot does not have this project any more.")
        if secret_detect.scan(text):
            raise NotSent("bad_request", _KEY_IN_TEXT)
        line = plain_line(text, repo_desc.MAX_LEN + 1)
        if len(line) > repo_desc.MAX_LEN:
            raise NotSent("bad_request", f"A description is one line of {repo_desc.MAX_LEN} characters at the most.")
        quiet.note_owner_seen(store)
        try:
            await asyncio.wait_for(self._write(name, path, line or None), _WRITE_SECS)
        except (OSError, TimeoutError) as exc:       # the text of it can have a path in it
            log.warning("App: a description was not written (%s)", type(exc).__name__)
            raise NotSent("unavailable", _NOT_WRITTEN) from None
        self._start_turn(self._bot.messenger.on_repo_meta_changed(name))
        waiting.notify_changed()

    async def _write(self, name: str, path: str, text: str | None) -> None:
        folder = repo_desc.repo_json_path(path).parent
        if not await asyncio.to_thread(_inside, str(folder), path):
            raise OSError("the settings folder leads out of the project")
        await projects.describe(self._bot._store, name, path, text)
        await repo_desc.refresh_repo_description(self._bot._store, name, path)


def _inside(folder: str, path: str) -> bool:
    root = os.path.realpath(path)
    return os.path.commonpath((root, os.path.realpath(folder))) == root
