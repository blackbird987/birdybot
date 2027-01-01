#!/usr/bin/env python3
"""Everything Discord can do is in the own app, or on a written list with the reason.

Leaving Discord goes wrong at the one button nobody thought of. So this does not
trust a list somebody made once: it reads from the code what there is, and every
thing it finds needs a line below.

  * buttons, menus and forms: every ``ButtonSpec(``, ``custom_id=`` and form class
    in ``bot/``, and every action the handlers of a tap know;
  * slash commands;
  * directives: what a session can write in an answer to have the bot do something.

A line is on one of four lists:

  * ``IN_THE_APP``: where the app does the same. That place is looked up too;
  * ``PLANNED``: not yet, and which build of ``docs/design/leave-discord.md`` takes it;
  * ``NO_PLAN``: the app cannot do it and no build has it. What is lost, and what the
    owner can do meanwhile. This is the list to read before Discord goes;
  * ``NOT_NEEDED``: the app has no use for it, and why.

A thing without a line fails, and so does a line whose thing is gone.

A new button: add it to one of the four. In the app means the owner can do it there,
not that there is a text about it.

Run:  python scripts/test_app_parity.py [--list]
"""

from __future__ import annotations

import _bootstrap  # noqa: F401  -- relaunches under .venv if deps are missing

import ast
import importlib
import re
import sys
from collections.abc import Iterable, Iterator, Mapping
from dataclasses import dataclass, field
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

FAILS: list[str] = []


def check(ok: bool, label: str, detail: object = "") -> None:
    print(f"  {'PASS' if ok else 'FAIL'}  {label}")
    if not ok:
        FAILS.append(label)
        if detail:
            print(f"        {detail}")


# --- Reading the code ---

HOLE = "\0"          # a part of an id that is only known when the button is made
_FUNCTIONS = (ast.FunctionDef, ast.AsyncFunctionDef)


@dataclass
class Source:
    """One module, as it is written."""

    name: str                      # "bot.discord.wizard"
    tree: ast.Module
    around: dict[ast.AST, ast.AST] = field(default_factory=dict)

    def __post_init__(self) -> None:
        for node in ast.walk(self.tree):
            for child in ast.iter_child_nodes(node):
                self.around[child] = node

    def function_of(self, node: ast.AST) -> ast.FunctionDef | ast.AsyncFunctionDef | None:
        while (node := self.around.get(node)) is not None:  # type: ignore[assignment]
            if isinstance(node, _FUNCTIONS):
                return node
        return None

    def calls(self) -> Iterator[ast.Call]:
        return (n for n in ast.walk(self.tree) if isinstance(n, ast.Call))


def sources(folder: Path = ROOT / "bot") -> list[Source]:
    return [
        Source(".".join(file.relative_to(ROOT).with_suffix("").parts), ast.parse(file.read_text(encoding="utf-8")))
        for file in sorted(folder.rglob("*.py"))
    ]


def called(call: ast.Call) -> str:
    """The last part of what is called: ``ui.Button(`` is "Button"."""
    f = call.func
    return f.attr if isinstance(f, ast.Attribute) else f.id if isinstance(f, ast.Name) else ""


def given(call: ast.Call, name: str, place: int | None) -> ast.expr | None:
    for word in call.keywords:
        if word.arg == name:
            return word.value
    return call.args[place] if place is not None and place < len(call.args) else None


class Reader:
    """Works out which texts an expression can be, with a HOLE for what only a
    run knows. Nothing at all when it cannot tell, which is a failure and not a
    thing to skip."""

    def __init__(self, code: list[Source]) -> None:
        self.calls: dict[str, list[tuple[Source, ast.Call]]] = {}
        for at in code:
            for call in at.calls():
                self.calls.setdefault(called(call), []).append((at, call))
        self.names: dict[tuple[str, int, str], set[str]] = {}

    def texts(self, expr: ast.AST | None, at: Source) -> set[str]:
        if expr is None:
            return set()
        if isinstance(expr, ast.Constant):
            return {expr.value} if isinstance(expr.value, str) else set()
        if isinstance(expr, ast.JoinedStr):
            found = {""}
            for part in expr.values:
                if isinstance(part, ast.Constant):
                    more = {str(part.value)}
                else:
                    assert isinstance(part, ast.FormattedValue)
                    more = (self.constant(part.value, at)
                            or (isinstance(part.value, ast.Name) and self._named(part.value, at)) or {HOLE})
                found = {a + b for a in found for b in more}
            return found
        if constant := self.constant(expr, at):
            return constant
        if isinstance(expr, ast.Name):
            return self._named(expr, at)
        if isinstance(expr, ast.Call):
            return self._made(expr, at)
        return set()

    def constant(self, expr: ast.AST, at: Source) -> set[str]:
        """``CLOSE_ACTION`` or ``auto_update.APPLY_ACTION``."""
        if isinstance(expr, ast.Name) and self._local(expr, at):
            return set()
        path = ast.unparse(expr)
        if not re.fullmatch(r"\w+(\.\w+)?", path):
            return set()
        value: object = importlib.import_module(at.name)
        for part in path.split("."):
            value = getattr(value, part, None)
        return {value} if isinstance(value, str) else set()

    @staticmethod
    def _local(name: ast.Name, at: Source) -> bool:
        inside = at.function_of(name)
        return inside is not None and any(
            (isinstance(n, ast.Name) and isinstance(n.ctx, ast.Store) and n.id == name.id)
            or (isinstance(n, ast.arg) and n.arg == name.id)
            for n in ast.walk(inside)
        )

    def _named(self, name: ast.Name, at: Source) -> set[str]:
        """What a name inside a function was set to, or what its callers hand over."""
        inside = at.function_of(name)
        if inside is None:
            return set()
        key = (at.name, inside.lineno, name.id)
        if key in self.names:
            return self.names[key]
        found = self.names[key] = set()   # also ends one that leads back to itself
        for node in ast.walk(inside):
            if isinstance(node, ast.Assign) and any(isinstance(t, ast.Name) and t.id == name.id for t in node.targets):
                found |= self.texts(node.value, at)
        args = [a.arg for a in (*inside.args.posonlyargs, *inside.args.args)]
        if not found and name.id in args + [a.arg for a in inside.args.kwonlyargs]:
            place = args.index(name.id) if name.id in args else None
            for other, call in self.calls.get(inside.name, ()):
                found |= self.texts(given(call, name.id, place), other)
        return found

    def _made(self, call: ast.Call, at: Source) -> set[str]:
        """``button_id("retry", ...)``: what the function makes of its words."""
        for made in at.tree.body:
            if isinstance(made, _FUNCTIONS) and made.name == called(call):
                back = [n.value for n in ast.walk(made) if isinstance(n, ast.Return)]
                if len(back) == 1 and isinstance(back[0], ast.JoinedStr):
                    names = [a.arg for a in made.args.args]
                    text = ""
                    for part in back[0].values:
                        if isinstance(part, ast.Constant):
                            text += str(part.value)
                            continue
                        word = ast.unparse(part.value)  # type: ignore[attr-defined]
                        arg = given(call, word, names.index(word)) if word in names else None
                        got = self.texts(arg, at)
                        text += next(iter(got)) if len(got) == 1 else HOLE
                    return {text}
        return set()


# How many parts of an id say what the button is. The rest says what it is about.
_DEEPER = {"ark": 2, "auth": 2, "wizard": 3}


def button_name(id_: str) -> str:
    parts = id_.split(":")
    deep = 3 if parts[:2] == ["ark", "promptreview"] else _DEEPER.get(parts[0], 1)
    return ":".join(parts[:deep])


# Not a button of their own: they pass on or try out one that is made elsewhere.
PASSED_ON = {
    ("bot.discord.adapter", "btn_spec.callback_data"): "draws the ButtonSpec it was given",
    ("bot.discord.adapter", "'x'"): "asks a sandbox check about any button at all, never sent",
    ("bot.discord.older_form", "item.get('id')"): "reads an old button back from the copy, never sent",
}


def buttons_made(code: list[Source]) -> tuple[set[str], list[str]]:
    """Every button and menu, and the ones nobody can tell anything about."""
    read, found, dark = Reader(code), set(), []
    for at in code:
        for call in at.calls():
            if called(call) == "ButtonSpec":
                expr = given(call, "callback_data", 1)
            elif any(word.arg == "custom_id" for word in call.keywords):
                expr = given(call, "custom_id", None)
            else:
                continue
            if expr is not None and (at.name, ast.unparse(expr)) in PASSED_ON:
                continue
            ids = read.texts(expr, at)
            if not ids or any(button_name(i).startswith(HOLE) for i in ids):
                dark.append(f"{at.name}:{call.lineno}")
            found |= {button_name(i) for i in ids}
    return found, dark


def _asked_about(function: ast.AST, names: Iterable[str], at: Source, read: Reader) -> set[str]:
    """What a handler compares the action with, one branch after the other."""
    found: set[str] = set()
    for node in ast.walk(function):
        if isinstance(node, ast.Compare) and ast.unparse(node.left) in names and isinstance(node.ops[0], ast.Eq):
            found |= read.texts(node.comparators[0], at)
        elif isinstance(node, ast.Call) and called(node) == "startswith" and isinstance(node.func, ast.Attribute):
            if ast.unparse(node.func.value) in names:
                found |= read.texts(node.args[0], at)
    return found


def actions_known(code: list[Source]) -> set[str]:
    """Every action somebody answers to, also when no new card has the button any more."""
    from bot.discord import interactions
    from bot.engine import callbacks

    found = {*interactions._ACTIONS, *interactions._QUERY_ACTIONS, *callbacks._INSTANCE_ACTIONS,
             *callbacks._WORKFLOW_ACTIONS, *callbacks._MODE_ACTIONS}
    read, by_name = Reader(code), {s.name: s for s in code}
    for module, function, inside in (
        ("bot.discord.interactions", "handle", ""),
        ("bot.engine.callbacks", "handle_callback", ""),
        ("bot.discord.wizard", "handle_ark_button", "ark:"),
        ("bot.discord.wizard", "handle_auth_button", "auth:"),
        ("bot.discord.prompt_review", "handle_button", "ark:promptreview:"),
    ):
        at = by_name[module]
        body = next((n for n in at.tree.body if isinstance(n, _FUNCTIONS) and n.name == function), None)
        assert body is not None, f"{module}.{function} is gone, so nobody looks at what it answers to"
        for word in _asked_about(body, ("action", "custom_id"), at, read):
            # A whole family, such as "ark:". Its own handler is on this list.
            if word.rstrip(":") not in ("ark", "auth", "wizard", "choice", "promptreview"):
                found.add(button_name(inside + word))
    return found


def forms(code: list[Source]) -> set[str]:
    return {
        f"form {node.name}" for at in code for node in ast.walk(at.tree)
        if isinstance(node, ast.ClassDef) and any(ast.unparse(b).endswith("Modal") for b in node.bases)
    }


def slash_commands(code: list[Source]) -> set[str]:
    found: set[str] = set()
    for at in code:
        groups = {
            ast.unparse(node.targets[0]): given(node.value, "name", 0) for node in ast.walk(at.tree)
            if isinstance(node, ast.Assign) and isinstance(node.value, ast.Call) and called(node.value) == "Group"
        }
        for call in at.calls():
            name = given(call, "name", None)
            if called(call) not in ("command", "context_menu") or not isinstance(name, ast.Constant):
                continue
            assert isinstance(call.func, ast.Attribute)
            group = groups.get(ast.unparse(call.func.value))
            first = f"{group.value} " if isinstance(group, ast.Constant) else ""
            found.add(f"/{first}{name.value}")
    return found


# "[BOT_CMD:\s*/choices\b" and "[BOT_CMD:\s*/(?:chain|spawn)\b" in a pattern.
_IN_PATTERN = re.compile(r"BOT_CMD:\\s\*/(?:\(\?:)?([a-z_]+(?:\|[a-z_]+)*)")


def directives(code: list[Source]) -> set[str]:
    found: set[str] = set()
    for at in code:
        for call in at.calls():
            # A pattern is one text, or one with a piece filled in (``rf"..."``).
            text = "".join(str(n.value) for n in ast.walk(call.args[0]) if isinstance(n, ast.Constant)) \
                if call.args and isinstance(call.args[0], ast.Constant | ast.JoinedStr) else ""
            if called(call) == "directive_re":
                found.add(f"[{text}]")
            elif called(call) == "compile" and (named := _IN_PATTERN.search(text)):
                found |= {f"[{verb}]" for verb in named[1].split("|")}
    return found


def everything(code: list[Source]) -> tuple[set[str], list[str]]:
    made, dark = buttons_made(code)
    return made | actions_known(code) | forms(code) | slash_commands(code) | directives(code), dark


# --- The lists ---

# Where the app does it. ``action:`` what a tap on a session asks for (inbox.ACTIONS),
# ``item:`` on something that waits without being a session (offers.ITEM_ACTIONS),
# ``hold:`` the answer when the door stopped a message (inbox.HOLD_CHOICES), ``route:``
# an address the app calls, ``shown:`` a file of the app and what in it shows it.
IN_THE_APP: dict[str, str] = {
    # a session that is at work or waits
    "steer": "action:send_now",
    "cancel_pending": "action:cancel_waiting",
    "kill": "action:stop",
    "/kill": "action:stop",
    "watch_stop": "action:stop_waiting",
    "cancel_cooldown": "action:stop_waiting",
    "usage_run": "action:start_now",
    "usage_queue": "action:queue",
    "usage_cancel": "action:stop_waiting",
    "orch_resume": "action:resume",
    # an answer
    "choice": "route:threads/{id}/choice",
    "retry": "action:retry",
    "/retry": "action:retry",
    "branch": "action:branch",
    "build_and_ship": "action:build_and_ship",
    "tldr": "action:tldr",
    "/tldr": "action:tldr",
    "where": "action:where",
    "/where": "action:where",
    "fresh_start": "action:fresh_start",
    "/reset": "action:fresh_start",  # and with a summary, where this one starts with nothing
    "continue_autopilot": "action:continue",
    "continue_anyway": "action:continue_anyway",
    "missed": "action:missed",
    "/missed": "action:missed",
    "missed_kind": "action:missed_meaning",
    "expand": "shown:components/markdown.tsx:Markdown",
    "collapse": "shown:components/markdown.tsx:Markdown",
    # its branch and its end
    "merge": "action:merge",
    "/merge": "action:merge",
    "discard": "action:discard",
    "/discard": "action:discard",
    "resolve_merge": "action:resolve",
    "recap_close": "action:close",
    # what waits without being a session
    "secret_allow": "item:allow",
    "secret_deny": "item:deny",
    "approve_deploy": "item:approve",
    "reboot_repo": "item:deploy",
    "auto_update_apply": "item:apply",
    "auto_update_later": "item:later",
    "peer_run": "item:run",
    "peer_decline": "item:decline",
    # the door
    "secret_hold_yes": "hold:secret",
    "secret_hold_no": "hold:not_secret",
    "secret_hold_pk": "hold:private_key",
    # a new session, and how it works
    "new": "route:repos/{name}/sessions",
    "/new": "route:repos/{name}/sessions",
    "/bg": "route:repos/{name}/sessions",
    "new_repo": "route:repos/{name}/sessions",
    "new_repo_select": "route:repos/{name}/sessions",
    "repo_switch_select": "route:repos/{name}/sessions",
    "quick_task": "route:repos/{name}/sessions",
    "form QuickTaskModal": "route:repos/{name}/sessions",
    "mode_set": "route:threads/{id}/settings",
    "mode_explore": "route:threads/{id}/settings",
    "mode_plan": "route:threads/{id}/settings",
    "mode_build": "route:threads/{id}/settings",
    "/mode": "route:threads/{id}/settings",
    "effort_set": "route:threads/{id}/settings",
    "/effort": "route:threads/{id}/settings",
    "/model": "route:threads/{id}/settings",
    # finding a session back
    "resume_latest": "route:repos/{name}/latest",
    "/list": "route:home",
    "/history": "route:repos/{name}/archive",
    "/usage": "route:settings",
    "/status": "route:settings",
    "/reboot": "route:settings/restart",
    "/quiet": "route:settings/quiet",
    "/brake": "route:settings/brake",
    "/schedule": "route:settings/schedules",
    # projects; `/repo remove` stays in Discord (app-server.md, "Projects")
    "/repo": "route:repos/{name}/settings",
    "ark:new_repo": "route:projects",
    "form RepoNameModal": "route:projects",
    "wizard:*:browse": "route:projects/folders",
    "wizard:add:pick": "route:projects/folders",
    "wizard:add:name_step": "route:projects",
    "wizard:create:name_step": "route:projects",
    "wizard:create:confirm": "route:projects",
    # the devices
    "/app pair": "route:devices",
    "/app devices": "route:devices",
    "/app forget": "route:devices/{id}/forget",
    # the Claude accounts
    "/auth": "route:accounts",
    "ark:claude_login": "route:accounts/{id}/action",
    "auth:login": "route:accounts/{id}/action",
    "auth:refresh": "route:accounts/{id}/action",
    "auth:retry": "route:accounts/{id}/action",
    "auth:snooze": "route:accounts/{id}/action",
    # what a session asks the bot for: where the owner sees it or answers it
    "[choices]": "route:threads/{id}/choice",
    "[suggest]": "shown:components/suggestion.tsx:Suggestion",
    "[image]": "shown:components/gallery.tsx:Gallery",
    "[chain]": "action:continue",
    "[spawn]": "route:threads/{id}/family",
    "[reply]": "route:threads/{id}/family",
    "[wake]": "action:stop_waiting",
    "[watch]": "action:stop_waiting",
    "[secret]": "item:allow",
    "[ask_machine]": "item:run",
    "[repo]": "route:home",
}

# Which build of leave-discord.md, and what of it.
PLANNED: dict[str, tuple[int, str]] = {
    "[page]": (10, "the card of a page a session made, and the page itself"),
}

NO_PLAN: dict[str, str] = {
    "auth:sync": "a login from the other machine; its message does not say which account it is of, so nothing can "
                 "check that it is the right one. Sign in again in the app instead",
    # a session
    "done": "commit, release and close in one tap; Build & ship does it for new work, or ask for it in a message",
    "/done": "as the Done button",
    "/release": "cut a release apart from a build; ask for it in a message",
    "amend": "do the last step again with what the check said; Continue anyway is there, or write it",
    "apply_revisions": "have a plan changed as its check said; write it in a message",
    "plan": "ask for a plan in one tap; set the mode to Plan and ask",
    "continue_ppu": "go on at a limit by paying per use, which is off unless set up",
    "hold_merge": "stop a merge that a project set to merge by itself has announced",
    "log": "the whole output of a run; the app has the answer and the steps",
    "/log": "as the Log button",
    "/export": "a session as one page to keep; the app can save files a session sent",
    "diff": "what a branch changes, line by line; on the approved list, not in this run",
    "/diff": "as the Diff button",
    "share": "an answer as a message to pass on; the app can copy it",
    "/context": "a text that goes with every message of a session",
    "/alias": "short names for messages",
    "/ref": "take another session's conversation along; name the session in a message",
    # everything at once
    "stop_all": "stop all of a project at once; stop them one by one",
    "ark:stop_all": "stop everything at once; stop them one by one",
    "/fleet": "ship what is ready in all projects at once; merge them one by one",
    "fleet_confirm": "as /fleet",
    "fleet_cancel": "as /fleet",
    "/branches": "branches nobody looks after any more",
    # sessions of the desktop, and git
    "/session": "go on with a session that was started on the PC itself",
    "sess_resume": "as /session",
    "/sync": "bring sessions from the PC in as threads",
    "sync_repo": "as /sync",
    "load_history": "put what was said in a session from the PC in its thread",
    "/sync-channel": "as load_history",
    "sync_git": "fetch and push a project",
    # keys
    "/secret list": "the names of the stored keys",
    "/secret add": "store a key through a form; typed in a message the door keeps it too",
    "/secret forget": "take a stored key away",
    "/secret rename": "give a stored key another name",
    "/secret grant": "let a project use a key without being asked; the app can allow it when a session asks",
    "secret_forget": "take a key away right after it was stored",
    "secret_rename": "name a key right after it was stored",
    "secret_replace": "replace the key that had that name",
    "secret_keep": "keep both keys",
    "form SecretAddModal": "as /secret add",
    "form SecretRenameModal": "as /secret rename",
    # the bot itself
    "/provider": "use another program than Claude Code",
    "ark:switch_provider": "as /provider",
    "/logs": "the bot's own log",
    "/sandbox on": "shut a project's sessions in",
    "/sandbox off": "as /sandbox on",
    "/sandbox hosts": "what such a project can reach",
    "/sandbox status": "which projects are shut in",
    "/monitor setup": "pages with figures of running programs; the Live page of a project took their place",
    "/monitor remove": "as /monitor setup",
    "/monitor refresh": "as /monitor setup",
    "/monitor list": "as /monitor setup",
    # looking at how the bot works
    "/evals": "what keeps going wrong in sessions",
    "/report": "as /evals, as a report",
    "/promptreview": "changes the bot proposes to its own instructions",
    "ark:promptreview:approve": "as /promptreview",
    "ark:promptreview:reject": "as /promptreview",
    "/stepback": "a look at where a project's recent work is heading",
    "/deferred": "what checks put off for later",
    "/diagnostics": "have builds add ways to check themselves",
}

_OLD_CARD = "only on cards from before Build & Ship did all of it"
_GUEST = "guests are only in Discord, and what happens with them is decided when it goes"
_DOLLARS = "dollars are made up on a subscription; what runs out is the week, and Settings has that per account"
NOT_NEEDED: dict[str, str] = {
    "/cost": _DOLLARS,
    "/budget": _DOLLARS,
    "autopilot": _OLD_CARD,
    "autopilot_hold": _OLD_CARD,
    "build": _OLD_CARD,
    "commit": _OLD_CARD,
    "review_code": _OLD_CARD,
    "review_plan": _OLD_CARD,
    "resolve_cancel": "takes a question back; in the app a question closes",
    "wait": "takes a warning about a quiet run away; the app shows what a run does and asks nothing",
    "ark:refresh": "the app shows things as they are now",
    "refresh_control": "the app shows things as they are now",
    "refresh_user_control": _GUEST,
    "/verbose": "how much a card in Discord shows; the app folds the steps",
    "/help": "a list of commands, and the app has none",
    "/clear": "tidies the bot's own list; the archive of a project has what is done",
    "/shutdown": "the app is gone with the bot, so nobody could start it again from there",
    "/access grant": _GUEST,
    "/access revoke": _GUEST,
    "/access list": _GUEST,
    "/access set": _GUEST,
    "/access buttons": _GUEST,
    "/access control_room": _GUEST,
}

LISTS: dict[str, Mapping[str, object]] = {
    "IN_THE_APP": IN_THE_APP, "PLANNED": PLANNED, "NO_PLAN": NO_PLAN, "NOT_NEEDED": NOT_NEEDED,
}

def _fits(made: str, line: str) -> bool:
    """A button whose name is only half known counts for each line it can be."""
    return re.fullmatch(".+".join(map(re.escape, made.split(HOLE))), line) is not None


def missing(found: Iterable[str], lines: Iterable[str]) -> list[str]:
    """What the code has and no list."""
    lines = set(lines)
    return sorted(thing.replace(HOLE, "*") for thing in found if not any(_fits(thing, line) for line in lines))


def gone(found: Iterable[str], lines: Iterable[str]) -> list[str]:
    """Lines about something the code no longer has."""
    # Half a name does not keep a line alive, unless the line says so itself.
    whole = {thing.replace(HOLE, "*") for thing in found}
    return sorted(set(lines) - whole)


# --- Whether the app really has it ---

APP = ROOT / "app" / "src"


def app_code() -> str:
    """All of the app that is not a test."""
    return "\n".join(p.read_text() for p in sorted(APP.rglob("*.ts*"))
                     if ".test." not in p.name and not p.name.startswith("test-"))


def _asks_for(client: str, address: str) -> bool:
    """Whether the app's client has this address, whatever it fills in for the names."""
    client = re.sub(r"\$\{repoPath\([^)]*\)\}", "repos/${name}", client)
    pieces = [re.escape(piece) for piece in re.split(r"\{[a-z]+\}", address)]
    return re.search(r"[`\"]" + r"\$\{[^`/]*\}".join(pieces) + r"(?:[`\"]|\$\{query)", client) is not None


def served() -> set[str]:
    """Every address of the app's server."""
    return set(re.findall(r'"/api/v1/([^"]+)"', (ROOT / "bot/app_server/web.py").read_text()))


def nowhere(place: str, code: str, addresses: set[str]) -> str:
    """Why this place does not do it. Empty when it does."""
    from bot.app_server import inbox, offers

    kind, _, rest = place.partition(":")
    known = {"action": inbox.ACTIONS, "item": offers.ITEM_ACTIONS, "hold": inbox.HOLD_CHOICES}
    if kind in known:
        if rest not in known[kind]:
            return f"the server knows no {kind} {rest!r}"
        return "" if re.search(rf"\b{rest}\b", code) else f"the app never asks for {rest!r}"
    if kind == "route":
        if rest not in addresses:
            return f"the server has no address {rest!r}"
        return "" if _asks_for(code, rest) else f"the app never asks for {rest!r}"
    if kind == "shown":
        name, _, symbol = rest.partition(":")
        path = APP / name
        return "" if path.is_file() and re.search(rf"\b{symbol}\b", path.read_text()) else f"no {symbol} in {name}"
    return f"no such kind of place: {kind!r}"


# --- The checks ---

def test_everything_has_a_line(found: set[str], dark: list[str]) -> None:
    print("\neverything there is has a line")
    check(not dark, "every button says what it is", dark)
    # Were the reading to break, an empty heap would pass every other check.
    for kind, thing in (("a button", "merge"), ("a menu", "wizard:add:pick"), ("a form", "form QuickTaskModal"),
                        ("a command", "/merge"), ("a subcommand", "/secret add"), ("a directive", "[spawn]"),
                        ("a directive with a pattern of its own", "[image]"), ("an old button", "autopilot")):
        check(thing in found, f"the code is read: {kind}", thing)
    lines = [line for lines in LISTS.values() for line in lines]
    left = missing(found, lines)
    check(not left, f"each of the {len(found)} things is on a list", f"no line for: {', '.join(left)}")
    old = gone(found, lines)
    check(not old, "each line is about something that is there", f"gone from the code: {', '.join(old)}")
    twice = sorted({line for line in lines if lines.count(line) > 1})
    check(not twice, "nothing is on two lists", twice)


def test_the_app_has_it() -> None:
    print("\nwhat is said to be in the app is there")
    code, addresses = app_code(), served()
    wrong = [f"{thing}: {why}" for thing, place in IN_THE_APP.items() if (why := nowhere(place, code, addresses))]
    check(not wrong, f"{len(IN_THE_APP)} things are where their line says", "; ".join(wrong))
    for place in ("action:made_up", "item:made_up", "hold:made_up", "route:threads/{id}/made_up",
                  "shown:components/usage.tsx:MadeUp", "shown:components/made-up.tsx:Usage", "made_up:x"):
        check(bool(nowhere(place, code, addresses)), f"a place that is not there is noticed: {place}")
    check(bool(nowhere("action:stop", "", addresses)), "and an action the app never asks for")
    check(bool(nowhere("route:home", "", addresses)), "and an address the app never asks for")


def test_reasons() -> None:
    print("\nwhat is not in the app says why")
    text = (ROOT / "docs/design/leave-discord.md").read_text()
    builds = {int(n) for n in re.findall(r"^## Build (\d+)\.", text, re.M)}
    # The first line under the heading. "points 2 and 3 built" is not built.
    built = {int(n) for n in re.findall(r"^## Build (\d+)\..*\n+Status: built", text, re.M)}
    wrong = {thing: n for thing, (n, _) in PLANNED.items() if n not in builds or n in built}
    check({1, 2} <= built, "the plan says what is built", built)
    check(not wrong, "each planned thing names a build that is still to come", wrong)
    check(all(why.strip() for _, why in PLANNED.values()), "and says what of it")
    check(all(why.strip() for why in (*NO_PLAN.values(), *NOT_NEEDED.values())), "everything else has a reason")


def _parsed(text: str) -> list[Source]:
    return [Source("bot.made_up", ast.parse(text))]


def test_it_notices(found: set[str]) -> None:
    """The point of all this: what somebody adds next year does not slip by."""
    print("\nsomething new does not slip by")
    lines = [line for lines in LISTS.values() for line in lines]
    for what, text, name in (
        ("a button", 'ButtonSpec("New", "made_up:1")', "made_up"),
        ("a button with an id filled in", 'def f(i):\n    return ButtonSpec("New", f"made_up:{i}")', "made_up"),
        ("a button of a View", 'Button(label="New", custom_id="made_up:1")', "made_up"),
    ):
        made, dark = buttons_made(_parsed(text))
        check(missing(made, lines) == [name] and not dark, what, (made, dark))
    _, dark = buttons_made(_parsed('ButtonSpec("New", somewhere_else())'))
    check(len(dark) == 1, "a button whose id cannot be read", dark)
    check(missing(directives(_parsed('directive_re("made_up")')), lines) == ["[made_up]"], "a directive")
    own = _parsed(r're.compile(rf"\[BOT_CMD:\s*/made_up({ARGS}*)\]")')
    check(missing(directives(own), lines) == ["[made_up]"], "a directive with a pattern of its own")
    command = _parsed('@bot.tree.command(name="made-up", description="x")\nasync def slash_x(i): ...')
    check(missing(slash_commands(command), lines) == ["/made-up"], "a command", slash_commands(command))
    check(missing(forms(_parsed("class MadeUp(discord.ui.Modal): ...")), lines) == ["form MadeUp"], "a form")
    check(missing({f"mode_{HOLE}"}, lines) == [] and missing({f"made_{HOLE}"}, lines) == ["made_*"],
          "half a name counts for the lines it can be, and for nothing else")
    check(gone(found, [*lines, "made_up"]) == ["made_up"], "a line whose thing is gone")
    check("merge" in gone(found - {"merge"}, lines), "also when it was there before")


def print_lists() -> None:
    """For a report: what the app does not have."""
    print("Planned")
    for thing, (build, why) in sorted(PLANNED.items(), key=lambda line: line[1][0]):
        print(f"  build {build}  {thing}: {why}")
    for title, lines in (("In no build", NO_PLAN), ("Not needed", NOT_NEEDED)):
        print(f"\n{title}")
        for thing, why in lines.items():
            print(f"  {thing}: {why}")


def main() -> int:
    if "--list" in sys.argv[1:]:
        print_lists()
        return 0
    found, dark = everything(sources())
    test_everything_has_a_line(found, dark)
    test_the_app_has_it()
    test_reasons()
    test_it_notices(found)
    print(f"\n{'FAILED: ' + ', '.join(FAILS) if FAILS else 'All good.'}")
    return 1 if FAILS else 0


if __name__ == "__main__":
    sys.exit(main())
