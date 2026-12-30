"""Can this version start? Asked before a restart, beside the bot that runs.

    python -B -P -m bot.start_check               everything up to connecting
    python -B -P -m bot.start_check --read-state  only: does the saved state read

It imports every module, loads a copy of the state and builds the runner and the
Discord bot, and stops there: no Discord, no port, no pid file. The caller
(`bot/restart_check.py`, `scripts/way_back.py`) names a scratch folder with the
copy in `BOT_SCRATCH_DATA_DIR` and sets the time limit.

Nothing outside that folder may be written. A hook sees to it before the first
import of the bot, and the resolved data folder is looked at once more before the
state is opened. When either gets in the way, the check says that it could not
run, never that the version is bad. docs/design/way-back.md
"""

import ast
import asyncio
import importlib
import importlib.util
import json
import os
import pkgutil
import sys
import traceback

PASSES, FAILS, STATE_UNREADABLE, COULD_NOT_RUN = 0, 1, 4, 75
SCRATCH_VAR = "BOT_SCRATCH_DATA_DIR"
_MEMORY = 3 * 1024 ** 3

_WRITES = os.O_WRONLY | os.O_RDWR | os.O_CREAT | os.O_TRUNC | os.O_APPEND
# Audit events that change what is on the disk, with how many paths come first.
_CHANGES = {
    "os.mkdir": 1, "os.rmdir": 1, "os.remove": 1, "os.rename": 2, "os.link": 2,
    "os.symlink": 2, "os.truncate": 1, "os.chmod": 1, "os.chown": 1, "os.utime": 1,
    "os.setxattr": 1, "os.removexattr": 1, "sqlite3.connect": 1,
}
_NEVER = {
    "socket.connect", "socket.bind", "socket.sendto", "socket.sendmsg",
    "socket.getaddrinfo", "socket.gethostbyname", "subprocess.Popen", "os.exec",
    "os.posix_spawn", "os.fork", "os.forkpty", "os.system", "os.kill", "os.killpg",
}


class Refused(PermissionError):
    """The check held something back. Says nothing about the version."""


class _NotInForce(Exception):
    """The check itself is not set up as it should be."""


def _guard(scratch: str) -> None:
    def inside(path) -> bool:
        if isinstance(path, int):           # an open file, judged when it was opened
            return True
        path = os.path.abspath(os.fsdecode(path))
        real = os.path.join(os.path.realpath(os.path.dirname(path)), os.path.basename(path))
        return real == os.devnull or os.path.commonpath([real, scratch]) == scratch

    def hook(event, args):
        if event == "open":
            paths = args[:1] if (args[2] or 0) & _WRITES else ()
        elif event in _CHANGES:
            paths = args[:_CHANGES[event]]
            if event == "os.symlink":       # what a link points at is not written
                paths = paths[1:]
        elif event in _NEVER:
            raise Refused(f"the start check does not allow {event}")
        else:
            return
        for path in paths:
            if path is not None and not inside(path):
                raise Refused(f"the start check does not allow {event} on {path!r}")

    sys.addaudithook(hook)


def _limit() -> None:
    try:
        os.nice(10)
        import resource
        resource.setrlimit(resource.RLIMIT_AS, (_MEMORY, _MEMORY))
    except (AttributeError, ImportError, OSError, ValueError):
        pass


def _import_everything() -> int:
    import bot

    def failed(name):
        raise                               # the error of that import

    names = [m.name for m in pkgutil.walk_packages(bot.__path__, "bot.", onerror=failed)
             if m.name != "bot.__main__"]
    for name in names:
        importlib.import_module(name)
    # An import inside a function runs when somebody needs it. What it takes from
    # the bot's own modules can be looked up now.
    for name in names:
        module = sys.modules[name]
        with open(module.__file__, encoding="utf-8") as source:
            tree = ast.parse(source.read(), module.__file__)
        package = name if hasattr(module, "__path__") else name.rpartition(".")[0]
        for node in ast.walk(tree):
            if isinstance(node, ast.ImportFrom):
                target = importlib.util.resolve_name(
                    "." * node.level + (node.module or ""), package)
                if target.split(".")[0] == "bot":
                    _look_up(target, [a.name for a in node.names], f"{name}:{node.lineno}")
            elif isinstance(node, ast.Import):
                for alias in node.names:
                    if alias.name.split(".")[0] == "bot" and alias.name not in sys.modules:
                        raise ImportError(f"{name}:{node.lineno} imports {alias.name}, "
                                          "which does not exist")
    return len(names)


def _look_up(target: str, wanted: list[str], where: str) -> None:
    module = sys.modules.get(target)
    if module is None:
        raise ImportError(f"{where} imports from {target}, which does not exist")
    for name in wanted:
        if name != "*" and not hasattr(module, name) and f"{target}.{name}" not in sys.modules:
            raise ImportError(f"{where} imports {name} from {target}, which has no such name")


def _store():
    from bot import config
    from bot.store.state import StateStore

    return StateStore(
        state_file=config.STATE_FILE, results_dir=config.RESULTS_DIR,
        retention_days=config.INSTANCE_RETENTION_DAYS,
        max_retained=config.INSTANCE_MAX_RETAINED)


async def _build() -> dict:
    """Everything up to connecting. What was found, for the caller to compare."""
    from bot import app, config           # noqa: F401  (what `python -m bot` runs)
    from bot.claude.runner import ClaudeRunner
    from bot.discord.bot import ClaudeBot

    store = _store()
    runner = ClaudeRunner(store=store)
    bot = ClaudeBot(
        store=store, runner=runner, guild_id=config.DISCORD_GUILD_ID,
        lobby_channel_id=config.DISCORD_LOBBY_CHANNEL_ID,
        category_id=config.DISCORD_CATEGORY_ID, category_name=config.DISCORD_CATEGORY_NAME,
        discord_user_id=config.DISCORD_USER_ID)
    bot._forums.load_forum_map()
    return counts(store, bot)


def counts(store, bot) -> dict[str, int]:
    """What a bot holds. The live one counts itself with this too."""
    projects = bot._forums.forum_projects.values()
    return {"projects": len(store.list_repos()),
            "sessions": len(store.list_instances(all_=True)),
            "threads": sum(len(p.threads) for p in projects)}


def _run(argv: list[str]) -> int:
    scratch = os.environ.get(SCRATCH_VAR, "").strip()
    if not scratch or not os.path.isdir(scratch):
        raise _NotInForce(f"{SCRATCH_VAR} names no folder")
    scratch = os.path.realpath(scratch)
    os.environ["TMPDIR"] = scratch
    _limit()
    _guard(scratch)

    from pathlib import Path
    from bot import config
    data = config.DATA_DIR.resolve()
    if not data.is_relative_to(Path(scratch)):
        raise _NotInForce(f"the data folder is {data}, not the scratch folder")

    if "--read-state" in argv:
        from bot.store.state import StateUnreadable
        try:
            _store()
        except StateUnreadable as exc:
            print(exc, file=sys.stderr)
            return STATE_UNREADABLE
        return PASSES
    modules = _import_everything()
    print(json.dumps({"modules": modules, **asyncio.run(_build())}), flush=True)
    return PASSES


def _is_own_fault(exc: BaseException | None) -> bool:
    """Whether the check itself, not the version, is behind *exc*."""
    seen = set()
    while exc is not None and id(exc) not in seen:
        if isinstance(exc, (_NotInForce, Refused, MemoryError)):
            return True
        seen.add(id(exc))
        exc = exc.__cause__ or exc.__context__
    return False


def main(argv: list[str]) -> int:
    try:
        return _run(argv)
    except BaseException as exc:
        traceback.print_exc()
        return COULD_NOT_RUN if _is_own_fault(exc) else FAILS


if __name__ == "__main__":
    code = main(sys.argv[1:])
    sys.stdout.flush()
    sys.stderr.flush()
    # Not sys.exit: a thread some module started must not keep the caller waiting.
    os._exit(code)
