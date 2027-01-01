"""A small bot that can be stopped, killed and started again, for test_cut_off*.py,
test_limit_chains.py and test_wave_chains.py.

Real: the store and its file, the runner and its processes, the forum map, the
restart queue and its releaser, the channel locks, the chain loop, git. Stand-ins:
the Claude CLI (a script that does what the test tells it to), Discord (a messenger
that keeps what it was sent), systemd scopes (off) and the news from master in a
prompt (left out, scripts/test_master_news.py has it).

``World.stop`` does what ``bot/app.py`` does at a shutdown and ``World.boot`` what it
does at a start, in the same order. ``World.crash`` is a bot that is gone without
either: what is on disk at that moment is all the next one gets. ``World.retry_pass``
is a minute of the loop that releases what waits for a usage limit.

No process outside this world is ever signalled: the only pids used are those of
the stand-in CLIs the world's own runner started.
"""

from __future__ import annotations

import _bootstrap  # noqa: F401  -- relaunches under .venv if deps are missing

import ast
import asyncio
import atexit
import fcntl
import functools
import json
import logging
import os
import shutil
import signal
import subprocess
import sys
import tempfile
import traceback
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from bot import app, boot_recovery, config, replay_queue  # noqa: E402
from bot.claude import cgroups  # noqa: E402
from bot.claude.runner import ClaudeRunner  # noqa: E402
from bot.claude.runner import core as runner_core  # noqa: E402
from bot.claude.types import Instance  # noqa: E402
from bot.discord.forums import ForumManager, ForumProject, ThreadInfo  # noqa: E402
from bot.discord.startup import StartupMixin  # noqa: E402
from bot.discord.thread_ctx import ThreadContextMixin  # noqa: E402
from bot.discord.usage_gate import UsageGateMixin  # noqa: E402
from bot.engine import cmd_state, commands, cut_off, pending  # noqa: E402
from bot.engine import eval as eval_mod  # noqa: E402
from bot.engine import usage  # noqa: E402
from bot.engine.callbacks import handle_callback  # noqa: E402
from bot.store import history  # noqa: E402
from bot.store.state import StateStore  # noqa: E402

OWNER = "u1"

# The stand-in for the CLI. Each run takes the next line of ``todo``: a list of
# steps, done in order. ``hang`` is a turn at work until something ends it. Like the
# real one it answers SIGTERM with exit code 143 and refuses to resume a
# conversation it cannot find.
FAKE_CLI = '''#!{python} -S
import fcntl, json, os, re, signal, subprocess, sys, time, uuid
from datetime import datetime, timezone
box = {box!r}
signal.signal(signal.SIGTERM, lambda *_: os._exit(143))
argv = sys.argv[1:]
def arg(name):
    return argv[argv.index(name) + 1] if name in argv else None
def git(*a):
    return subprocess.run(["git", *a], capture_output=True, text=True).stdout.strip()
def note(**kw):
    with open(box + "/journal", "a") as f:
        fcntl.flock(f, fcntl.LOCK_EX)
        f.write(json.dumps(dict(kw, pid=os.getpid())) + "\\n")
def out(**kw):
    print(json.dumps(kw), flush=True)
prompt = sys.stdin.read()
with open(box + "/todo", "a+") as f:
    fcntl.flock(f, fcntl.LOCK_EX)
    f.seek(0)
    lines = f.read().splitlines()
    f.seek(0); f.truncate(); f.write("\\n".join(lines[1:]) + ("\\n" if lines[1:] else ""))
todo = json.loads(lines[0]) if lines else [["say", "ok"]]
cwd = os.getcwd()
folder = os.path.join(os.environ["CLAUDE_CONFIG_DIR"], "projects", re.sub(r"[/:.]", "-", cwd))
resume = arg("--resume")
sid = resume if resume and "--fork-session" not in argv else str(uuid.uuid4())
note(event="start", prompt=prompt, cwd=cwd, resume=resume, session=sid, account=os.environ["CLAUDE_CONFIG_DIR"],
     branch=git("branch", "--show-current"), dirty=git("status", "--porcelain"), argv=argv,
     may_restart=os.environ.get("BOT_REBOOT_REQUEST"))
if resume and not os.path.exists(os.path.join(folder, resume + ".jsonl")):
    print("No conversation found with session ID: " + resume, file=sys.stderr)
    sys.exit(1)
if todo and todo[0] == ["mute"]:
    note(event="hang")
    while True:
        time.sleep(60)
os.makedirs(folder, exist_ok=True)
def line(role, text):
    with open(os.path.join(folder, sid + ".jsonl"), "a") as f:
        f.write(json.dumps({{"type": role, "sessionId": sid, "cwd": cwd,
            "timestamp": datetime.now(timezone.utc).isoformat().replace("+00:00", "Z"),
            "message": {{"role": role, "content": [{{"type": "text", "text": text}}]}}}}) + "\\n")
def speak(text):
    line("assistant", text)
    out(type="assistant", session_id=sid, message={{"role": "assistant", "content": [{{"type": "text", "text": text}}]}})
out(type="system", subtype="init", session_id=sid, model="stand-in", tools=[])
line("user", prompt)
said = "ok"
for step, *rest in todo:
    if step == "write":
        with open(rest[0], "w") as f: f.write(rest[1])
    elif step == "commit":
        git("add", "-A"); git("commit", "-m", rest[0])
    elif step == "git":
        git(*rest)
    elif step == "text":
        speak(rest[0])
    elif step == "use":  # a step with what is in the conversation by then, as each real one has it
        out(type="assistant", session_id=sid, message={{"role": "assistant", "model": rest[1],
            "usage": {{"input_tokens": rest[0], "output_tokens": 1}},
            "content": [{{"type": "tool_use", "id": "t1", "name": "Read", "input": {{"file_path": "file.txt"}}}}]}})
    elif step == "say":
        said = rest[0]; speak(said)
    elif step == "restart":  # it asks for a restart of the bot, the way it is told to
        with open(os.environ["BOT_REBOOT_REQUEST"], "w") as f:
            json.dump({{"message": "new code", "resume_prompt": rest[0]}}, f)
    elif step == "exit":
        sys.exit(rest[0])
    elif step == "fail":
        print(rest[0], file=sys.stderr); sys.exit(1)
    elif step == "limit":  # what the real one says and does when the account is full
        full = "You've hit your limit \\u00b7 resets in 2 hours"
        speak(full)
        out(type="result", subtype="success", is_error=True, result=full, session_id=sid, num_turns=1, total_cost_usd=0)
        note(event="limit")
        sys.exit(1)
    elif step == "hang":
        note(event="hang")
        while True: time.sleep(60)
    elif step == "gate":
        note(event="hang")
        while not os.path.exists(box + "/gate"): time.sleep(0.02)
out(type="result", subtype="success", is_error=False, result=said, session_id=sid, num_turns=1, total_cost_usd=0)
note(event="end")
'''


class Messenger:
    """Keeps every message by id, with the text it shows now."""

    platform_name = "discord"

    def __init__(self) -> None:
        self.shown: dict[str, str] = {}
        self.buttons: dict[str, list] = {}
        self.order: list[str] = []
        self.closed: list[str] = []

    def _new(self, text, buttons=None) -> str:
        mid = str(900000000000000000 + len(self.order))
        self.order.append(mid)
        self.shown[mid] = str(text)
        self.buttons[mid] = list(buttons or [])
        return mid

    def _change(self, mid, text, buttons=None) -> bool:
        if text is not None:  # None changes the buttons only
            self.shown[str(mid)] = str(text)
        self.buttons[str(mid)] = list(buttons or [])
        return True

    async def send_thinking(self, channel_id, text, *a, buttons=None, **kw):
        return {"message_id": self._new(text, buttons), "channel_id": channel_id}

    async def edit_thinking(self, handle, text, *a, buttons=None, **kw):
        self._change(handle["message_id"], text, buttons)

    async def send_text(self, channel_id, text, buttons=None, *a, **kw):
        return self._new(text, buttons)

    async def send_result(self, channel_id, text, metadata=None, *a, buttons=None, **kw):
        return [self._new(text, buttons)]

    async def send_card(self, channel_id, card, buttons=None, *a, **kw):
        return self._new(card.as_text(), buttons)

    async def edit_text(self, channel_id, msg_id, text, buttons=None, **kw):
        return self._change(msg_id, text, buttons)

    async def delete_message(self, channel_id, msg_id):
        return self.shown.pop(str(msg_id), None) is not None

    async def send_file(self, *a, **kw):
        return self._new("[file]")

    async def send_files(self, *a, **kw):
        return self._new("[files]")

    async def send_page(self, channel_id, page):
        return self._new("[page]")

    async def close_conversation(self, channel_id, **kw):
        self.closed.append(channel_id)
        return True

    async def is_conversation_closed(self, channel_id):
        return channel_id in self.closed

    async def owner_messages(self, channel_id):
        return None

    async def strip_button_rows(self, *a, **kw):
        return True

    async def set_near_limit(self, *a, **kw):
        return None

    async def on_repo_added(self, *a, **kw):
        return None

    on_repo_visibility_changed = on_deploy_state_changed = on_repo_meta_changed = on_repo_added

    def shows_buttons(self, channel_id):
        return True

    def markdown_to_markup(self, md):
        return md

    def escape(self, text):
        return text

    def chunk_message(self, text):
        return [text]

    def format_mention(self, user_id):
        return f"<@{user_id}>"

    def says(self, text: str) -> bool:
        return any(text in t for t in self.shown.values())


class Bot(UsageGateMixin, ThreadContextMixin, StartupMixin):
    """The queue, the replays and the contexts of the real bot, without Discord."""

    _discord_user_id = None

    def __init__(self, store: StateStore, runner: ClaudeRunner, messenger: Messenger) -> None:
        self._store, self._runner, self.messenger = store, runner, messenger
        self._forums = ForumManager(SimpleNamespace(
            get_channel=self.get_channel, fetch_channel=self.fetch_channel), store, 1)
        self._forums.load_forum_map()
        self._forums.build_prime_briefing = self._no_briefing
        self._usage_queue_lock = asyncio.Lock()
        self._usage_queue_last_release = None
        self._usage_queue_tasks: set[asyncio.Task] = set()
        self._replaying_channels: dict = {}
        self._usage_gate_bypass: dict = {}
        self._ready_event = asyncio.Event()
        self._ready_event.set()
        self.turns: list[str] = []

    def get_channel(self, _cid):
        return None

    async def fetch_channel(self, cid):
        raise RuntimeError(f"no Discord here, channel {cid}")

    def _cancel_sleep(self, _channel_id) -> None:
        return None

    async def _no_briefing(self, *_a, **_kw) -> None:
        return None

    async def _sweep_pending_images(self) -> None:
        return None

    async def _refresh_dashboard(self) -> None:
        return None

    async def _after_turn(self, ctx, channel_id, *, pending_thread=False, dashboard=True) -> None:
        self._forums.persist_ctx_settings(ctx)
        self.turns.append(channel_id)

    def ctx(self, thread: str, *, source: str = "user_message", owner: bool = True, user: str = OWNER):
        """What the Discord layer builds for a message or a tap in a thread."""
        _, info = self._forums.thread_to_project(thread)
        access = None if owner else self._guest_access(user, thread)
        ctx = self._ctx(thread, session_id=info.session_id, repo_name="proj",
                        thread_info=info, access_result=access, source=source)
        ctx.user_id, ctx.user_name = user, "someone"
        self._forums.attach_session_callbacks(ctx, info, thread)
        return ctx

    def info(self, thread: str) -> ThreadInfo:
        return self._forums.thread_to_project(thread)[1]


_PATCHED = (
    (config, "CLAUDE_BINARY"), (config, "USAGE_QUEUE_FILE"), (config, "DRAIN_QUEUE_FILE"),
    (config, "PENDING_PROMPTS_FILE"), (config, "DATA_DIR"), (config, "MEM_ADMISSION_ENABLED"),
    (config, "REBOOT_REQUESTS_DIR"), (config, "REBOOT_REQUEST_FILE"),
    (config, "REBOOT_REQUEST_DEFERRED_FILE"), (config, "REBOOT_MSG_FILE"), (config, "REBOOT_HOLD_MAX_SECS"),
    (cgroups, "ensure_scope_support"), (runner_core, "STOP_SIGNAL_GRACE_SECS"),
    # From DATA_DIR, but only once, at their import. Two harnesses at the same time
    # number their runs alike, so with one folder each reads the other's results.
    (eval_mod, "EVALS_DIR"), (config, "RESULTS_DIR"), (history, "HISTORY_FILE"),
    (usage, "get_current_block"),  # starts ccusage over this machine's own sessions
)


@functools.cache
def _first_repo() -> Path:
    """The repo every world starts with, made once and copied: five processes
    less for each of the hundreds of cases."""
    top = Path(tempfile.mkdtemp(prefix="cut-off-repo-"))
    atexit.register(shutil.rmtree, top, ignore_errors=True)
    repo = top / "proj"
    repo.mkdir()
    git(repo, "init", "-q", "-b", "master")
    git(repo, "config", "user.email", "test@example.com")
    git(repo, "config", "user.name", "Test")
    (repo / "file.txt").write_text("one\n")
    (repo / "CHANGELOG.md").write_text("# Changelog\n\n## [Unreleased]\n")
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", "first")
    return repo


def git(path: Path | str, *args: str) -> str:
    done = subprocess.run(["git", *args], cwd=path, capture_output=True, text=True)
    if done.returncode:
        raise RuntimeError(f"git {' '.join(args)}: {done.stderr}")
    return done.stdout.strip()


class World:
    def __init__(self, *, threads: dict[str, str | None] | None = None,
                 accounts: int = 1, grace: float = 0.3) -> None:
        self.dir = Path(tempfile.mkdtemp(prefix="cut_off_"))
        self._saved = [(mod, name, getattr(mod, name)) for mod, name in _PATCHED]
        self._saved_accounts = list(config.CLAUDE_ACCOUNTS)
        self.accounts = [str(self.dir / f"account{n}") for n in range(accounts)]
        for path in self.accounts:
            os.makedirs(path + "/projects")
            Path(path, ".credentials.json").write_text(json.dumps(
                {"claudeAiOauth": {"accessToken": "stand-in", "refreshToken": "stand-in"}}))
        config.CLAUDE_ACCOUNTS[:] = self.accounts
        self._projects_dir = (config.CLAUDE_PROJECTS_DIR, config._DERIVED_PROJECTS_DIR)
        config.CLAUDE_PROJECTS_DIR = config._DERIVED_PROJECTS_DIR = Path(self.accounts[0]) / "projects"

        cli = self.dir / "claude"
        cli.write_text(FAKE_CLI.format(python=sys.executable, box=str(self.dir)))
        cli.chmod(0o755)
        config.CLAUDE_BINARY = str(cli)
        config.USAGE_QUEUE_FILE = self.dir / "usage_queue.json"
        config.DRAIN_QUEUE_FILE = self.dir / "drain_queue.json"
        config.PENDING_PROMPTS_FILE = self.dir / "pending_prompts.json"
        config.REBOOT_REQUESTS_DIR = self.dir / "reboot_requests"
        config.REBOOT_REQUEST_FILE = self.dir / "reboot_request.json"
        config.REBOOT_REQUEST_DEFERRED_FILE = self.dir / "reboot_request.deferred.json"
        config.REBOOT_MSG_FILE = self.dir / "reboot_message.json"
        config.DATA_DIR = self.dir
        eval_mod.EVALS_DIR = self.dir / "evals"
        config.RESULTS_DIR = self.dir / "results"
        config.RESULTS_DIR.mkdir()
        history.HISTORY_FILE = self.dir / "history.jsonl"
        config.MEM_ADMISSION_ENABLED = False
        runner_core.STOP_SIGNAL_GRACE_SECS = grace

        async def no_scopes() -> bool:
            return False
        cgroups.ensure_scope_support = no_scopes

        async def no_block(**_kw) -> None:
            return None
        usage.get_current_block = no_block

        self.repo = self.dir / "proj"
        shutil.copytree(_first_repo(), self.repo)

        self.messenger = Messenger()
        self.tasks: list[asyncio.Task] = []
        self.store = self._open_store()
        self.store.add_repo("proj", str(self.repo))
        project = ForumProject(repo_name="proj", forum_channel_id="500", threads={
            tid: ThreadInfo(thread_id=tid, session_id=sid)
            for tid, sid in (threads or {"100": None}).items()})
        self.store.set_platform_state("discord", {"forum_projects": {"proj": project.to_dict()}})
        self.store.save()
        self._start()

    # --- the bot's life -----------------------------------------------------

    def _open_store(self) -> StateStore:
        return StateStore(self.dir / "state.json", self.dir / "results")

    def _start(self) -> None:
        pending._by_id.clear()
        pending._by_channel.clear()
        cmd_state._channel_locks.clear()
        self.runner = ClaudeRunner(store=self.store)
        # Almost half of all processes these tests started, and no case looks at it.
        self.runner._build_master_context_block = lambda _instance: ""
        self.bot = Bot(self.store, self.runner, self.messenger)

    async def stop(self, *, wait: float = 0.3) -> None:
        """bot/app.py from the signal to the last save. *wait* stands for its 30 seconds."""
        self.runner.hold_new_work()
        if self.runner.is_busy and not await self.runner.wait_until_idle(timeout=wait):
            await self.runner.kill_all()
            if not await self.runner.wait_until_idle(timeout=10):
                self.runner.force_clear_tasks()
        await self._tasks_end()
        self.store.save()

    def reboot_waits(self, limit: float) -> asyncio.Event:
        """A session asked for a reboot long ago, and new work is held from here on.

        *limit* stands for the 45 minutes. The event is set when the wait is
        over; ``stop`` and ``boot`` are what app.py does after that.
        """
        config.REBOOT_HOLD_MAX_SECS = limit
        over = asyncio.Event()

        async def execute() -> None:
            self.runner.hold_new_work(planned=True)
            self.runner.clear_reboots()
            over.set()
        self.runner.set_on_idle_reboot(execute)
        asked = datetime.now(timezone.utc) - timedelta(hours=1)
        self.runner.request_reboot({"message": "new code", "first_deferred_at": asked.isoformat()})
        return over

    @staticmethod
    def _at_work() -> list[asyncio.Task]:
        """Every task but the test's own: turns, and the chains that go on after one."""
        return [t for t in asyncio.all_tasks() if t is not asyncio.current_task()]

    async def _tasks_end(self, timeout: float = 20) -> None:
        while at_work := self._at_work():
            done, _ = await asyncio.wait(at_work, timeout=timeout)
            if not done:
                raise AssertionError(f"still at work: {[t.get_name() for t in at_work]}")
        for task in self.tasks:
            task.result()
        self.tasks.clear()

    idle = _tasks_end

    async def crash(self) -> None:
        """The bot is gone at once. Only what was already on disk is left."""
        kept = {p: p.read_bytes() for p in (self.dir / "state.json", config.USAGE_QUEUE_FILE)
                if p.exists()}
        await self._kill_everything()
        for path in (self.dir / "state.json", config.USAGE_QUEUE_FILE):
            path.unlink(missing_ok=True)
        for path, data in kept.items():
            path.write_bytes(data)

    async def _kill_everything(self) -> None:
        for proc in list(self.runner._processes.values()):
            if proc.returncode is None:
                proc.kill()
        while at_work := self._at_work():
            for task in at_work:
                task.cancel()
            await asyncio.wait(at_work, timeout=5)
        self.tasks.clear()

    def boot(self) -> list[Instance]:
        """bot/app.py up to the moment Discord starts. Returns the orphans it found."""
        self.store = self._open_store()
        orphans = self.store.mark_orphans()
        replay_queue.import_restart_entries()
        self.ended = cut_off.plan(self.store)
        self.button_threads = replay_queue.waiting_button_channels()
        self._start()
        return orphans

    async def restart(self, **kw) -> list[Instance]:
        await self.stop(**kw)
        return self.boot()

    async def release_all(self) -> None:
        """The releaser, until its queue is empty and every turn it started is over."""
        for _ in range(20):
            self.bot._usage_queue_last_release = None
            await self.bot._fire_due_entries(datetime.now(timezone.utc))
            await self._tasks_end()
            if not self.queue():
                return
        raise AssertionError("the queue does not get empty")

    async def release_one(self) -> None:
        """Start the next entry and leave its turn running."""
        self.bot._usage_queue_last_release = None
        await self.bot._fire_due_entries(datetime.now(timezone.utc))
        await asyncio.sleep(0)

    async def clean_up(self) -> None:
        """What the Discord side does with worktrees and half releases at a start."""
        await self.bot._startup_worktree_cleanup()

    async def resume_chains(self) -> None:
        """What app.py starts for the chains, without its five seconds."""
        real = asyncio.sleep

        async def quick(secs, *a):
            await real(0 if secs == 5 else secs, *a)
        boot_recovery.asyncio = SimpleNamespace(
            **{k: getattr(asyncio, k) for k in dir(asyncio) if not k.startswith("__")})
        boot_recovery.asyncio.sleep = quick
        try:
            await boot_recovery.resume_interrupted_chains(
                self.store, self.bot, self.button_threads)
        finally:
            boot_recovery.asyncio = asyncio

    def limit_over(self) -> None:
        """The accounts have room again."""
        for account in list(self.runner._account_cooldowns):
            del self.runner._account_cooldowns[account]
            self.store.set_account_cooldown(account, None)

    async def retry_pass(self, *, wait: bool = True) -> None:
        """One minute of the retry loop in bot/app.py, and all it started to its end.
        Without *wait* what it started is left to go on, as for a run that hangs.

        The loop is a closure inside ``run()``. This is its own code with this bot
        around it, on a clock that lets one pass through. Every pass is a first
        one, so it does not wait out the time between two releases.
        """
        class OnePass(BaseException):
            pass
        beats = iter((None,))

        async def sleep(_secs) -> None:
            for _ in beats:
                return
            raise OnePass
        source = Path(app.__file__).read_text(encoding="utf-8")
        loop = next(n for n in ast.walk(ast.parse(source))
                    if isinstance(n, ast.AsyncFunctionDef) and n.name == "cooldown_loop")
        scope = dict(
            vars(app), store=self.store, runner=self.runner, discord_bot=self.bot,
            asyncio=SimpleNamespace(sleep=sleep, create_task=asyncio.create_task),
            _cooldown_retrying=set(), _cooldown_last_release=[float("-inf")],
            _cooldown_pull_logged=set())
        exec(compile(ast.Module([loop], []), app.__file__, "exec"), scope)
        try:
            await scope["cooldown_loop"]()
        except OnePass:
            pass
        if wait:
            await self._tasks_end()

    def close(self) -> None:
        for mod, name, value in self._saved:
            setattr(mod, name, value)
        config.CLAUDE_ACCOUNTS[:] = self._saved_accounts
        config.CLAUDE_PROJECTS_DIR, config._DERIVED_PROJECTS_DIR = self._projects_dir
        shutil.rmtree(self.dir, ignore_errors=True)

    # --- what a person does -------------------------------------------------

    def go(self, coro, name: str = "turn") -> asyncio.Task:
        task = asyncio.create_task(coro, name=name)
        self.tasks.append(task)
        return task

    def say(self, thread: str, text: str, **kw) -> asyncio.Task:
        ctx = self.bot.ctx(thread, **kw)

        async def turn() -> None:
            try:
                await commands.on_text(ctx, text)
            finally:
                await self.bot._after_turn(ctx, thread)
        return self.go(turn(), f"say {text}")

    def tap(self, thread: str, action: str, instance_id: str) -> asyncio.Task:
        ctx = self.bot.ctx(thread, source="callback")

        async def turn() -> None:
            async with cmd_state._get_channel_lock(thread):
                await handle_callback(ctx, action, instance_id)
        return self.go(turn(), f"tap {action}")

    # --- the CLI ------------------------------------------------------------

    def cli(self, *runs: list) -> None:
        """What the next CLI runs do, in order."""
        with open(self.dir / "todo", "a") as f:
            fcntl.flock(f, fcntl.LOCK_EX)
            for run in runs:
                f.write(json.dumps(run) + "\n")

    def journal(self, event: str = "start") -> list[dict]:
        path = self.dir / "journal"
        if not path.exists():
            return []
        with path.open() as f:
            fcntl.flock(f, fcntl.LOCK_SH)  # a long line is written in pieces
            rows = [json.loads(line) for line in f]
        return [r for r in rows if r["event"] == event]

    async def hanging(self, count: int = 1) -> None:
        """Wait until *count* CLI runs in all have come to their ``hang``."""
        for _ in range(1500):
            if len(self.journal("hang")) >= count:
                await asyncio.sleep(0.05)  # what it printed before that is read
                return
            await asyncio.sleep(0.01)
        shown = "\n".join(self.messenger.shown.values())
        raise AssertionError(f"no CLI run is at work. Shown:\n{shown[-1500:]}")

    def open_gate(self) -> None:
        """Let the CLI runs that wait at a ``gate`` go on."""
        (self.dir / "gate").touch()

    def cli_dies(self, how: signal.Signals = signal.SIGTERM) -> None:
        """systemd ends the sessions before it tells the bot."""
        for proc in self.runner._processes.values():
            os.kill(proc.pid, how)

    # --- what is left -------------------------------------------------------

    def queue(self) -> list[dict]:
        return replay_queue.read_queue()

    def runs(self, origin=None) -> list[Instance]:
        """Oldest first."""
        rows = sorted(self.store.list_instances(all_=True), key=lambda i: (i.created_at, i.id))
        return [i for i in rows if origin is None or i.origin == origin]


# --- The cases of a harness ---------------------------------------------------

_failures: list[str] = []
_checks = 0


def check(name: str, ok: bool, detail: object = "") -> None:
    global _checks
    _checks += 1
    if not ok:
        _failures.append(name)
        print(f"  FAIL  {name}  {detail}")


async def _one(fn) -> None:
    w = World(threads=getattr(fn, "threads", None), accounts=getattr(fn, "accounts", 1))
    try:
        await asyncio.wait_for(fn(w), timeout=60)
    finally:
        await w._kill_everything()
        w.close()


def run_cases(cases: list, argv: list[str]) -> int:
    logging.basicConfig(level=logging.CRITICAL)
    for fn in cases:
        if argv and not any(word in fn.__name__ for word in argv):
            continue
        before = len(_failures)
        try:
            asyncio.run(_one(fn))
        except Exception:
            check(fn.__name__, False, "\n" + traceback.format_exc()[-2500:])
        print(f"{'ok  ' if len(_failures) == before else 'FAIL'}  {fn.__name__}")
    print(f"\n{_checks - len(_failures)} of {_checks} checks passed")
    if _failures:
        print("Failed: " + ", ".join(_failures))
        return 1
    print("All checks passed.")
    return 0
