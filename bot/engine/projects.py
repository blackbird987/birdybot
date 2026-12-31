"""Projects: adding one, making one, hiding it and what is said about it.

What ``/repo``, the wizard in Discord and the own app all do, once. Nothing here
posts anything: a caller gets what came of it, or ``Refused`` with the reason, and
says it in its own words. The texts in ``Refused`` are the ones of Discord.

Which folders the app may pick from is in bot/engine/workspace.py.

Docs: docs/design/app-server.md, "Projects: rules that must hold".
"""

from __future__ import annotations

import asyncio
import contextlib
import difflib
import logging
import re
import subprocess
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from bot import config
from bot.claude.gitpaths import git_toplevel
from bot.claude.runner import git_fail_reason
from bot.engine import repo_desc
from bot.procutil import run_capture
from bot.textutil import sanitize_channel_name

log = logging.getLogger(__name__)

# "clear" is reserved for the same reason the subcommand names are: it is
# an argument `/repo desc [name] clear` has to be able to tell apart from
# a repo name, and a repo actually called "clear" would make that command
# print a blurb instead of clearing one.
RESERVED = {"add", "switch", "list", "create", "remove", "delete",
            "desc", "deploy", "clear", "hide", "unhide"}

_GIT_SECS = 30
_GITHUB_SECS = 90

Why = Literal["invalid", "taken", "similar", "missing", "exists", "failed"]
Visibility = Literal["private", "public"]


class Refused(Exception):
    """Nothing was registered."""

    def __init__(self, why: Why, text: str, similar: tuple[str, ...] = ()) -> None:
        super().__init__(text)
        self.why, self.text, self.similar = why, text, similar


@dataclass(frozen=True)
class Made:
    path: str
    how: Literal["made", "repo", "inside"]   # it was a git repo already, or a folder in one
    toplevel: str = ""                       # of that bigger one


# --- names ---

def validate_name(name: str) -> str | None:
    """Return error message if invalid, None if ok."""
    # Not one with a hyphen first: on a command line that is an option.
    if not re.fullmatch(r"[a-zA-Z0-9_][a-zA-Z0-9_-]*", name):
        return "Repo name must be alphanumeric (hyphens/underscores ok)."
    if name.lower() in RESERVED:
        return f"'{name}' is a reserved word."
    if len(name) > 64:
        return "Repo name too long (max 64 chars)."
    return None


def _normalized(name: str) -> str:
    return re.sub(r"[-_. ]", "", name.lower())


def similar_names(name: str, repos: dict[str, str]) -> list[str]:
    """Registered repo names close enough to ``name`` to be the same project.

    Case-insensitive equality, one name containing the other once separators
    are dropped (`smart-home` vs `smarthome`, shorter name 4+ characters), or
    a difflib ratio of 0.8+.
    Hidden repos count: forgetting one is the reason this check exists.
    """
    want = _normalized(name)
    out = []
    for existing in repos:
        have = _normalized(existing)
        if not want or not have:
            continue
        # Containment needs a few letters to mean anything: "ai" sits inside
        # half the names on any machine.
        contains = min(len(want), len(have)) >= 4 and (want in have or have in want)
        if (want == have or contains
                or difflib.SequenceMatcher(None, want, have).ratio() >= 0.8):
            out.append(existing)
    return out


# Names that are being registered. The list has them only once git is done, and
# two requests can ask for the same one.
_claimed: set[str] = set()


def _taken(store, name: str) -> str | None:
    """The project that has this name, or would share a forum with it."""
    forum = sanitize_channel_name(name)
    return next((n for n in (*store.list_repos(), *_claimed)
                 if n == name or sanitize_channel_name(n) == forum), None)


def check_name(store, name: str, *, similar_ok: bool = False) -> None:
    """Raises ``Refused`` when a new project can't have this name, or when it looks
    like one that is there and nobody said that that is fine."""
    if err := validate_name(name):
        raise Refused("invalid", err)
    if (there := _taken(store, name)) == name:
        raise Refused("taken", f"Repo '{name}' already exists. Use /repo switch {name}", (name,))
    if there:
        raise Refused("taken", f"Repo '{name}' would share its Discord forum with '{there}'. "
                      "Pick another name.", (there,))
    if not similar_ok and (similar := similar_names(name, store.list_repos())):
        raise Refused("similar", f"Similar repo(s) already registered: {labels(store, similar)}.", tuple(similar))


def labels(store, names: list[str] | tuple[str, ...]) -> str:
    return ", ".join(f"{n} (hidden)" if store.is_repo_dormant(n) else n for n in names)


@contextlib.contextmanager
def _claiming(name: str) -> Iterator[None]:
    _claimed.add(name)
    try:
        yield
    finally:
        _claimed.discard(name)


# --- adding ---

def add(store, name: str, path: str, *, similar_ok: bool = False) -> None:
    """Register a folder that is there. The same name for the same folder once more
    is fine, and brings a hidden one back."""
    if store.list_repos().get(name) != path:
        check_name(store, name, similar_ok=similar_ok)
    store.add_repo(name, path)


async def create(store, name: str, path: Path, *, similar_ok: bool = False, switch: bool = True,
                 only_new: bool = False) -> Made:
    """Register a project in this folder, making it a git repo when it is none.

    A folder that is one already is registered as it is, and one inside a bigger
    repo as a part of it. ``only_new``: the folder may not be there yet.
    ``switch``: it becomes the active project of ``/repo``.
    """
    check_name(store, name, similar_ok=similar_ok)
    with _claiming(name):
        try:
            made = await asyncio.to_thread(_prepare, path, only_new)
        except FileExistsError:
            raise Refused("exists", f"Failed to create directory: {path} is there already") from None
        except (subprocess.SubprocessError, FileNotFoundError) as e:
            raise Refused("failed", f"git init failed: {e}") from e
        except OSError as e:
            raise Refused("failed", f"Failed to create directory: {e}") from e
    store.add_repo(name, made.path)
    if switch:
        store.switch_repo(name)
    return made


def _prepare(path: Path, only_new: bool) -> Made:
    created = False
    if only_new:
        path.mkdir()     # says so itself when it is there, a link that leads nowhere too
        created = True
    elif path.exists():
        # rev-parse (not a `.git` stat) so a path registered at a subdirectory
        # of a larger repo is recognised instead of getting a nested `git init`,
        # which would break the parent repo's view of those files.
        if (toplevel := git_toplevel(str(path))) is not None:
            whole = Path(toplevel).resolve() == path.resolve()
            return Made(str(path.resolve()), "repo" if whole else "inside", toplevel)
    else:
        path.mkdir(parents=True)
        created = True
    try:
        subprocess.run(["git", "init", "-b", "main"], cwd=str(path), capture_output=True,
                       check=True, timeout=_GIT_SECS, **config.NOWND)
    except (subprocess.SubprocessError, OSError):
        if created:
            with contextlib.suppress(OSError):
                path.rmdir()     # only the empty one made here
        raise
    return Made(str(path.resolve()), "made")


async def put_on_github(name: str, path: str, visibility: Visibility) -> str | None:
    """An empty repo on GitHub for a project ``create`` just made. Gives what went wrong.
    ``FileNotFoundError``: this machine has no ``gh``."""
    # No --push: there is no commit yet, and with it `gh` refuses and makes nothing at all.
    asked = ["gh", "repo", "create", name, f"--{visibility}", "--source", path]
    try:
        result = await asyncio.to_thread(run_capture, asked, cwd=path, timeout=_GITHUB_SECS)
    except subprocess.TimeoutExpired:
        return "GitHub did not answer in time"
    if result.returncode == 0:
        return None
    # `gh` shells out to git, so this can be git's own stderr. Same picker as
    # everywhere else, which keeps it short and filtered.
    return git_fail_reason(result.stderr.strip()) or "unknown error"


async def settle(store, messenger, name: str, path: str) -> None:
    """What a project gets once it is registered: its description, and its forum in
    Discord. When Discord refuses that, the first session in it makes one."""
    await repo_desc.refresh_repo_description(store, name, path)
    await messenger.on_repo_added(name)


# --- one that is there ---

def is_own(store, name: str) -> bool:
    """Whether it is the project this bot runs from."""
    state = store.get_deploy_state(name)
    return state is not None and state.self_managed


def set_hidden(store, name: str, hidden: bool) -> bool:
    """Out of sight or back. Nothing is deleted. False: there is no such project."""
    return store.set_repo_dormant(name, hidden)


async def move_forum(messenger, name: str, hidden: bool) -> None:
    """The part of ``set_hidden`` that Discord shows."""
    try:
        await messenger.on_repo_visibility_changed(name, hidden)
    except Exception:
        log.warning("on_repo_visibility_changed failed for %s", name, exc_info=True)


async def describe(store, name: str, path: str, text: str | None) -> None:
    """Write its description, or None for the one it says of itself. Raises the
    ``OSError`` of ``write_manual_description``, which can have a path in it."""
    await asyncio.to_thread(repo_desc.write_manual_description, path, text)
    store.clear_repo_description(name)
