"""An invented bot for the harness of the own app's server.

``Stage`` holds everything the server reads: projects with real git folders,
threads, runs, a history file, a queue file and an event log, all in one scratch
folder. ``invented`` fills it with one of every case that has a rule. Nothing in
here is anybody's: the projects, the people and the words are made up.

Times are given as "seconds ago", so the same stage works on a frozen clock (the
harness) and on the real one (``test_app_server.py --serve``).
"""

from __future__ import annotations

import _bootstrap  # noqa: F401
import _older_world as older_world

import asyncio
import json
import os
import sqlite3
import struct
import subprocess
import time
import zlib
from collections.abc import Awaitable, Callable, Collection, Mapping, Sequence
from dataclasses import dataclass, field, replace
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace
from typing import Literal
from unittest import mock

from bot import auto_update, config, secret_detect, vault
from bot.app_server import capture, offers
from bot.app_server.bot_settings import (
    AtTime, BotSelf, BotSettings, Brake, Every, Newer, NewSchedule, Nudge, Once, OwnSchedule, QuietHours, Restart, ScheduleRun,
    ScheduleAction, Times,
)
from bot.app_server.events import Page, FileRef
from bot.app_server.inbox import (
    AccountAction, Accounts, ClaudeAccount, SignIn,
    ACTIONS, HELD, SENT, Action, Clip, Closed, File, FileKind, Folders, HoldChoice, NewProject, NotSent, PickFolder, PickRoot, OldMessage, OldPage, OldPicture, OldPlace, Picture, PutOff, Question,
    Remarks, Settings, Start, State, Stayed, ToClose, Who,
)
from bot.app_server.model import DISCORD_EPOCH_MS, public_usage
from bot.app_server.source import Source
from bot.app_server.text import plain_line
from bot.claude.auth_health import REASON_RUNTIME_401, account_id, describe_reason
from bot.claude.types import Instance, InstanceOrigin, InstanceStatus, InstanceType, Watch
from bot.discord import older as discord_older, older_form, orchestrator
from bot.discord.app_inbox import AppInbox
from bot.discord.forums import ForumProject, ThreadInfo
from bot.engine import (
    fresh_start, live_state, missed, notices, owner_marks, peer_questions, pending, snooze, steering, waiting,
)
from bot.engine.branch_actions import announce_branch_action
from bot.engine.cmd_state import _channel_locks, _get_channel_lock
from bot.engine.deploy import LastRun
from bot.engine.directives import choices, suggest
from bot.engine.plan_usage import AccountUsage
from bot.engine.turn_lock import Holder
from bot.platform.buttons import merge_failed_button_specs
from bot.store import event_log, older_store
from bot.store.file_store import FileStore, MadePage
from bot.store.picture_store import PictureStore
from bot.store.records import DeployState
from bot.store.state import StateStore

MIN, HOUR, DAY = 60.0, 3600.0, 86400.0


def iso(at: float) -> str:
    return datetime.fromtimestamp(at, tz=timezone.utc).isoformat()


class Stage:
    """One at a time: the live state, the log and the queue file are the bot's own."""

    def __init__(self, folder: Path, now: float) -> None:
        self.folder, self.now = folder, now
        self.store = StateStore(folder / "state.json", folder / "results")
        self.projects: dict[str, ForumProject] = {}
        self.runner = SimpleNamespace(
            tracked_ids=frozenset(), is_draining=False, pending_reboots=list, provider=SimpleNamespace(supports_steer=True),
            active_instance_for_channel=lambda _tid: None, active_instance_for_session=lambda _sid: None)
        self.history_file = folder / "history.jsonl"
        self.log_file = folder / "events.db"
        self.pictures = PictureStore(folder / "pictures")
        self.files = FileStore(folder / "files")
        self.usage: list[AccountUsage] = []
        self.desk = capture.Desk()   # what the Discord layer would say of itself
        self._ids = 0
        self._runs = 0
        # How long ago something is that happens now. A served stage has a real clock.
        self.ago = lambda: 0.0
        self._announced: list[Callable[[], None]] = []
        self._old_queue = config.USAGE_QUEUE_FILE
        config.USAGE_QUEUE_FILE = folder / "queue.json"
        self._old_waiting = config.PENDING_PROMPTS_FILE
        config.PENDING_PROMPTS_FILE = folder / "waiting.json"
        self._nobody_waits()
        self._old_data = config.DATA_DIR   # the list of what got past everything
        config.DATA_DIR = folder
        self._old_vault = config.VAULT_DIR
        config.VAULT_DIR = folder / "vault"
        # Else the list has what this machine runs. Two of these are one model.
        self._old_root = config.CHECKOUT_ROOT
        self._old_models = config.MODEL_CHOICES
        config.MODEL_CHOICES = ["opus", "sonnet", "claude-haiku-4-5", "claude-haiku-4-5-20251001"]
        self.store.mode, self.store.effort = "plan", "high"
        live_state._entries.clear()
        event_log.stop()
        event_log.start(self.log_file)

    def close(self) -> None:
        for over in self._announced:
            over()
        event_log.stop()
        self.pictures.stop()
        self.files.stop()
        live_state._entries.clear()
        self._nobody_waits()
        config.USAGE_QUEUE_FILE, config.VAULT_DIR = self._old_queue, self._old_vault
        config.PENDING_PROMPTS_FILE, config.DATA_DIR = self._old_waiting, self._old_data
        config.MODEL_CHOICES, config.CHECKOUT_ROOT = self._old_models, self._old_root

    @staticmethod
    def _nobody_waits() -> None:
        pending._by_id.clear()
        pending._by_channel.clear()
        _channel_locks.clear()

    # --- Building blocks ---

    def project(self, name: str, about: str = "", *, hidden: bool = False) -> Path:
        path = self.folder / name
        path.mkdir()
        self.store.add_repo(name, str(path))
        self.store.set_repo_description(name, about, "test", "", 0.0, "")
        if hidden:
            self.store.set_repo_dormant(name, True)
        self.projects[name] = ForumProject(name, str(1000 + len(self.projects)))
        return path

    def git(self, name: str, *args: str, ago: float = 0.0) -> str:
        """Git in the project's folder, with nothing of this machine's settings."""
        at = f"{int(self.now - ago)} +0000"
        env = {
            **{k: v for k, v in os.environ.items() if not k.startswith("GIT_")},
            "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1",
            "GIT_AUTHOR_DATE": at, "GIT_COMMITTER_DATE": at,
            "GIT_AUTHOR_NAME": "Test", "GIT_AUTHOR_EMAIL": "test@example.invalid",
            "GIT_COMMITTER_NAME": "Test", "GIT_COMMITTER_EMAIL": "test@example.invalid",
        }
        return subprocess.run(["git", *args], cwd=self.folder / name, env=env, check=True,
                              capture_output=True, text=True).stdout

    def id_at(self, ago: float) -> str:
        """A Discord id made that long ago. The later one is always the higher."""
        self._ids += 1
        return str((int((self.now - ago) * 1000 - DISCORD_EPOCH_MS) << 22) + self._ids)

    def thread(self, project: str, topic: str, ago: float, **fields: object) -> str:
        """``turn`` and ``human`` are the last turn and the last word of a person, in
        seconds ago."""
        tid = self.id_at(ago)
        for field, name in (("turn", "last_turn_at"), ("human", "last_human_at")):
            if field in fields:
                fields[name] = self.now - float(fields.pop(field))  # type: ignore[arg-type]
        self.projects[project].threads[tid] = ThreadInfo(tid, session_id=f"s-{tid}", topic=topic, **fields)
        return tid

    def info(self, tid: str) -> tuple[str, ThreadInfo]:
        return next((name, p.threads[tid]) for name, p in self.projects.items() if tid in p.threads)

    def run(self, tid: str, status: str = "completed", ago: float = HOUR, *, id: str | None = None,  # noqa: A002
            origin: InstanceOrigin = InstanceOrigin.DIRECT, prompt: str = "", **fields: object) -> Instance:
        """An instance that is still on record. ``ago`` is its end."""
        project, info = self.info(tid)
        over = status not in ("running", "queued")
        if id is not None and self.store.get_instance(id):
            raise ValueError(f"There is a run {id} already")
        while id is None:
            self._runs += 1
            if not self.store.get_instance(f"q-{self._runs}"):
                id = f"q-{self._runs}"  # noqa: A001
        inst = Instance(
            id=id, name=None, instance_type=InstanceType.QUERY,
            prompt=prompt or info.topic, repo_name=project, repo_path=str(self.folder / project),
            status=InstanceStatus(status))
        inst.session_id, inst.origin = info.session_id, origin
        inst.created_at = iso(self.now - ago - (5 * MIN if over else 0))
        inst.finished_at = iso(self.now - ago) if over else None
        for name, value in fields.items():
            setattr(inst, name, value)
        self.store.update_instance(inst)
        return inst

    def suggest(self, tid: str, run: str, text: str, ago: float) -> str:
        """The reply an answer suggests, as the end of a real turn leaves it."""
        self.store.put_suggestion(tid, {"id": f"sug-{run}", "text": text, "run": run, "at": self.now - ago})
        self.say(tid, "suggested", text, ago, instance_id=run, id=f"sug-{run}")
        return f"sug-{run}"

    def check(self, tid: str, id: str, ago: float, said: str) -> None:  # noqa: A002
        """A wake that looked and found nothing new: its run, and what it leaves in the log."""
        self.run(tid, ago=ago, id=id, summary=said, woken=True, nothing_new=True)
        self.say(tid, "inbound", "Look whether there is an answer.", ago + MIN, source="wake", prompt=True)
        self.say(tid, "message", "Waking up: look whether there is an answer", ago + MIN, instance_id=id)
        self.say(tid, "result", said, ago, instance_id=id, status="completed", origin="direct", shape="quiet")
        self.say(tid, "nothing_new", "", ago, instance_id=id, runs=[id])

    def past(self, tid: str, ago: float, status: str = "completed", summary: str = "", **fields: object) -> str:
        """A line in the history, of a run that is not on record any more."""
        self._runs += 1
        id_ = str(fields.pop("id", f"q-{self._runs}"))
        entry = {"id": id_, "status": status, "origin": "direct", "repo": self.info(tid)[0],
                 "thread_id": tid, "summary": summary, "started": iso(self.now - ago - 5 * MIN),
                 "finished": iso(self.now - ago), **fields}
        with self.history_file.open("a", encoding="utf-8", newline="\n") as file:
            file.write(json.dumps(entry) + "\n")
        return id_

    def say(self, tid: str, kind: str, body: str, ago: float, *, actor: str = "bot", source: str = "",
            message_id: str | None = None, instance_id: str | None = None, **data: object) -> int:
        """Straight into the log, because ``record`` puts the real time on it."""
        conn = sqlite3.connect(self.log_file, timeout=5)
        try:
            with conn:
                return conn.execute(
                    "INSERT INTO events (ts, thread_id, kind, actor, source, message_id, instance_id, body, data)"
                    " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    (self.now - ago, tid, kind, actor, source, message_id, instance_id, body, json.dumps(data)),
                ).lastrowid or 0
        finally:
            conn.close()

    def keep(self, *pictures: tuple[int, bytes]) -> list[dict]:
        """``data.pictures`` of an event: a copy of each, with its place in the event."""
        return [kept.data(at) for at, data in pictures if (kept := self.pictures.keep(data))]

    def keep_files(self, *files: tuple[int, bytes]) -> list[dict]:
        """``data.copies``, the same for files that are no picture."""
        return [kept.data(at) for at, data in files if (kept := self.files.keep(data))]

    def a_page(self, tid: str, name: str, html: str, ago: float, *, title: str = "", scripts: bool = True,
               picture: bytes | None = None) -> int:
        """The event of a page a session made, with the copy the bot keeps of it."""
        kept = self.files._make(MadePage(html.encode()))
        assert kept is not None
        told = {"name": name, "size": len(html.encode()), "title": title or name} | ({"scripts": True} if scripts else {})
        shot: list[dict] = [] if picture is None else [{"name": f"{Path(name).stem}.png", "size": len(picture)}]
        return self.say(tid, "file", "", ago, message_id=self.id_at(ago), message_ids=[self.id_at(ago)],
                        files=[*shot, told], copies=[kept.data(len(shot))],
                        **({"pictures": self.keep((0, picture))} if picture is not None else {}))

    def track(self, *ids: str) -> None:
        self.runner.tracked_ids |= frozenset(ids)

    def live(self, inst: Instance, tid: str, ago: float, activity: str = "", context: int | None = None,
             stalled: bool = False) -> None:
        self.track(inst.id)
        live_state.begin(self.runner, inst, tid)
        live_state.progress(inst.id, activity, context)
        if stalled:
            live_state.stalled(inst.id)
        live_state._entries[inst.id].started_at = self.now - ago

    def takes(self, tid: str, source: str = "user_message") -> None:
        """A turn has the thread, so a message to it waits."""
        _get_channel_lock(tid).holder = Holder(source=source)

    def waits(self, tid: str, words: str, ago: float, **fields: object) -> pending.PendingPrompt:
        """A message behind that turn. ``own`` for more of what is known about it."""
        own = pending.Own(words, **fields.pop("own", {}))
        entry = pending.register(tid, self.info(tid)[1].session_id, own.prompt, own=own, repo_name=self.info(tid)[0],
                                 **{"user_name": "owner", "source": "user_message"} | fields)
        entry.created_at = self.now - ago
        return entry

    def in_flight(self, inst: Instance) -> None:
        """A merge or discard of its branch that goes on for as long as the stage does."""
        self._announced.append(announce_branch_action(inst))

    def branch(self, project: str, name: str, ago: float) -> dict[str, str]:
        """A branch with one commit in a worktree of its own: the fields of a run that has it."""
        tree = self.folder / project / ".worktrees" / name
        self.git(project, "worktree", "add", "-q", "-b", f"claude-bot/{name}", str(tree))
        self.git(project, "-C", str(tree), "commit", "-q", "--allow-empty", "-m", f"Work of {name}", ago=ago)
        return {"branch": f"claude-bot/{name}", "original_branch": "master", "worktree_path": str(tree)}

    def merge_failed(self, tid: str, instance_id: str, ago: float) -> None:
        """What the bot posts then. A second time it is the same buttons on a new message."""
        self.say(tid, "message", "The merge did not go through: a check in the project said no.", ago,
                 message_id=self.id_at(ago), buttons=[
                     [{"label": b.label, "data": b.callback_data} for b in row] for row in merge_failed_button_specs(instance_id)])

    def queue(self, *entries: dict) -> None:
        """These too, after what is held already."""
        file = config.USAGE_QUEUE_FILE
        before = json.loads(file.read_text(encoding="utf-8")) if file.exists() else []
        file.write_text(json.dumps([*before, *entries]), encoding="utf-8")

    def held(self, tid: str, qid: str, ago: float, prompt: str, *, until: float = 0.0, **fields: object) -> None:
        """A start that is held, as the usage gate and the brake write it down."""
        self.queue({"qid": qid, "channel_id": tid, "message_id": f"7{qid}", "lane": "", "status": "queued", "type": "text",
                    "source": "user_message", "repo_name": self.info(tid)[0], "user_id": "", "user_name": "owner", "is_owner": True,
                    "image_paths": [], "prompt": prompt, "created_at": iso(self.now - ago), "run_at": iso(self.now + until)} | fields)

    def wake(self, tid: str, until: float, reason: str = "", **fields: object) -> None:
        """A wake that the session set for itself. ``until`` is in seconds from now."""
        self.store.add_wake("Look again.", tid, iso(self.now + until), self.info(tid)[0], reason=reason, **fields)

    def nudge(self, tid: str, until: float) -> None:
        self.store.upsert_nudge(f"nudge-{tid}", "Is there anything new?", tid, int(DAY), iso(self.now + until), self.info(tid)[0])

    def watch(self, tid: str, ago: float, label: str, until: float = 4 * HOUR, **fields: object) -> None:
        self.store.add_watch(Watch(id="", channel_id=tid, prompt="Read the result.", label=label, pid=1, repo_name=self.info(tid)[0],
                                   armed_at=iso(self.now - ago), timeout_at=iso(self.now + until), **fields))

    def notice(self, kind: str, subject: str, text: str, ago: float = 0.0, **more: object) -> str:
        """What the bot has to say itself. Returns its key."""
        with mock.patch.object(notices, "time", SimpleNamespace(time=lambda: self.now - ago)):
            notices.keep(self.store, kind, subject, text, **more)
        return f"notice:{kind}:{subject}"

    def result(self, project: str, card: str, ago: float, every: float | None = None, **fields: object) -> Path:
        """A section of the project's Live page. ``ago`` is the age of what is in it."""
        folder = self.folder / project / ".live"
        folder.mkdir(exist_ok=True)
        file = folder / f"{card}.json"
        file.write_text(json.dumps({"v": 1, "updated_at": int(self.now - ago), "every": every} | fields), encoding="utf-8")
        return file

    # --- What the server gets ---

    def look(self) -> capture.Capture:
        return capture.take(store=self.store, runner=self.runner, forum_projects=self.projects,
                            now=self.now, desk=self.desk)

    async def read_usage(self) -> list[AccountUsage]:
        return self.usage

    def source(self, world_secs: float = 0.0) -> Source:
        return Source(capture=self.look, store=self.store, history_file=self.history_file,
                      events_file=self.log_file, usage=self.read_usage, pictures=self.pictures, files=self.files,
                      world_secs=world_secs)


def png(width: int, height: int, colour: tuple[int, int, int] = (90, 120, 200)) -> bytes:
    """A real picture of one colour that gets lighter towards the bottom."""
    def chunk(name: bytes, data: bytes) -> bytes:
        return struct.pack(">I", len(data)) + name + data + struct.pack(">I", zlib.crc32(name + data))

    rows = b"".join(b"\0" + bytes(c + (255 - c) * y // (2 * height) for c in colour) * width for y in range(height))
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(rows)) + chunk(b"IEND", b""))


@dataclass
class _OnHold:
    """A message that waits for the owner, one question for each likely key."""
    tid: str
    text: str
    heard: list[str]
    pictures: Sequence[Picture]
    files: Sequence[File]
    asked: list[str] = field(default_factory=list)   # what the owner said so far


MAIN_ACCOUNT, SPARE_ACCOUNT = "/invented/.claude-main", "/invented/.claude-spare"


def claude_accounts(now: float) -> list[ClaudeAccount]:
    """One that works and one that has to be signed in again."""
    return [
        ClaudeAccount(account_id(MAIN_ACCOUNT), "main", "works", None, None, None, now + 19 * DAY, None, ("sign_in",)),
        ClaudeAccount(account_id(SPARE_ACCOUNT), "spare", "out", describe_reason(REASON_RUNTIME_401), now - 5 * HOUR,
                      None, None, None, ("sign_in", "check", "retry", "wait"))]


class Postbox:
    """Takes in what the app sends, where the bot has bot/discord/app_inbox.py.
    It writes the same events. A session that is started shows as running, and no
    turn starts."""

    # A message with this in it waits for the owner, like one with a likely key.
    LIKELY_KEY = "a likely key"
    PRIVATE_KEY = "a likely key of a wallet"
    # What is heard in the clips of a message, in turn. The audio goes nowhere.
    HEARD = (
        "Make the week view start on Monday, and keep the colours as they are.",
        "And when there is time left, look at the empty days too.",
        "That is all for now.",
    )
    # Fewer than the bot takes. What is in a file is not looked at here.
    FILE_KINDS = (FileKind("document", (".docx", ".pdf"), 20 * 1024 * 1024),
                  FileKind("picture", (".jpeg", ".jpg", ".png"), 8 * 1024 * 1024),
                  FileKind("text file", (".csv", ".diff", ".log", ".md", ".py", ".txt"), 200 * 1024))
    # What the actions are called on a button in Discord, and what is said after one.
    ACTS: dict[Action, tuple[str, str]] = {
        "merge": ("merge", "Merged `{}` into `master`."),
        "discard": ("discard", "Discarded `{}`. The branch and its work are gone."),
        "stop": ("kill", "Killed `{}`."),
    }

    def __init__(self, stage: Stage) -> None:
        self._stage = stage
        self.taken: dict[str, str] = {}        # client id -> thread
        self.at: dict[str, float] = {}         # client id -> when
        self.got: list[tuple[str, str]] = []   # (thread, words or button), each once
        self.starts: list[Start] = []
        self._held: dict[str, _OnHold] = {}    # client id -> what is on hold
        self._starting: dict[str, asyncio.Task] = {}
        self._one_act = asyncio.Lock()
        self.stopped = False
        self.starting = False                  # not connected to Discord yet
        self.act_secs = 0.0                    # how long a merge or discard takes
        self.hears = True
        self.hear_secs = 0.0                   # how long writing out the clips takes
        self.unheard = ""                      # why that fails, when it does
        self.clips: list[list[Clip]] = []      # of each message with voice
        self.pictures: list[list[Picture]] = []  # and of each one with pictures
        self.files: list[list[File]] = []      # or files
        self.file_kinds = self.FILE_KINDS
        self._hearing: dict[str, asyncio.Task] = {}
        self._acts: set[asyncio.Task] = set()
        self.works: tuple[str, ...] = ()       # what a restart would wait for
        self.restart_waits: Restart | None = None
        self.quiet_hours = QuietHours(True, Times("23:00", "07:30"), "Europe/Amsterdam", None, None, False, 20)
        self.brake = Brake(10, (0, 5, 10, 15, 20), "open", None, (), None, False)
        now = self._stage.now
        self.schedules: dict[str, OwnSchedule] = {row.id: row for row in (
            OwnSchedule("sched-1", "Check the tides of the week", "Check the tides of the week", "harbor", False,
                        AtTime("08:00", ()), False, False, False, False, now + 5 * HOUR,
                        ScheduleRun(now - 19 * HOUR, "failed", "The page of the tides did not answer within 30 seconds.", False)),
            OwnSchedule("sched-3", "Count the crates", "Count the crates\nand say which are empty.", "orchard", True,
                        Every(6 * HOUR), False, True, False, False, now - 2 * MIN, ScheduleRun(now - 6 * HOUR, None, "", False)),
            OwnSchedule("sched-4", "Look at the frost of last night", "Look at the frost of last night", "orchard", False,
                        Once("2026-01-05T07:00"), True, False, False, True, None, ScheduleRun(now - DAY, "cut", "", True)),
        )}
        self.made_by: dict[str, str] = {}
        self.new: list[NewProject] = []        # the projects that were added
        # What Discord still has of the pictures from before there were copies.
        self.in_discord: dict[tuple[str, int], bytes] = {}   # (message id, place)
        self.asked: list[tuple[str, FileRef | str]] = []        # each time it was asked
        self.discord_down = False
        # What was said in a thread before the log, oldest first.
        self.old: dict[str, list[OldMessage]] = {}
        self.asked_older: list[tuple[str, int]] = []         # each time it was asked
        self.copied: set[str] = set()                        # threads that are in the bot's copy
        self.copy_broken = False
        self.in_file: set[str] = set()                       # and really, see ``into_copy``
        self.asked_copy: list[tuple[str, int, int | None]] = []
        self.old_secs = 0.0                                  # how long one page takes
        self.interrupting: set[str] = set()                  # client ids that asked to go first
        self.remarks: dict[str, Remarks] = {}                # client id -> what came with it
        self.closings: dict[str, tuple[Closed, dict[str, float | None]]] = {}   # and closed_at before
        self.claude = claude_accounts(stage.now)
        self.sign_in: SignIn | None = None
        self.sign_in_secs = 0.0                              # how long each step of one takes
        self.codes = 0                                       # how many were given, never which

    def _check(self, tid: str, client_id: str) -> None:
        if self.stopped:
            raise NotSent("unavailable")
        if not any(tid in p.threads for p in self._stage.projects.values()):
            raise NotSent("not_found")
        if self.taken.get(client_id, tid) != tid:
            raise NotSent("bad_request")

    def _take(self, tid: str, client_id: str, what: str) -> str:
        self.taken[client_id] = tid
        self.at[client_id] = self._stage.now - self._stage.ago()
        self.got.append((tid, what))
        return str(7000 + len(self.got))

    async def earlier(self, tid: str, client_id: str) -> State | None:
        self._check(tid, client_id)
        if client_id in self._hearing:
            return await asyncio.shield(self._hearing[client_id])
        return SENT if client_id in self.taken else HELD if client_id in self._held else None

    async def say(self, tid: str, client_id: str, text: str, clips: Sequence[Clip] = (),
                  pictures: Sequence[Picture] = (), files: Sequence[File] = (), *,
                  interrupt: bool = False, suggested: str | None = None,
                  remarks: Remarks | None = None) -> State:
        if (earlier := await self.earlier(tid, client_id)) is not None:
            return earlier
        now = suggest.offered(self._stage.store, now=self._stage.now).get(tid)
        if suggested and (now is None or now["id"] != suggested):
            raise NotSent("stale", "The conversation moved on since you wrote this. Send it now?")
        suggest.retire(self._stage.store, tid)
        if interrupt:
            self.interrupting.add(client_id)
        if remarks:
            self.remarks[client_id] = remarks
        task = self._hearing[client_id] = asyncio.create_task(self._say(tid, client_id, text, clips, pictures, files))
        task.add_done_callback(lambda _: self._hearing.pop(client_id, None))
        return await asyncio.shield(task)

    async def _say(self, tid: str, client_id: str, text: str, clips: Sequence[Clip],
                   pictures: Sequence[Picture], files: Sequence[File]) -> State:
        return self._screen(tid, client_id, text, await self._hear(clips), pictures, files)

    async def _hear(self, clips: Sequence[Clip]) -> list[str]:
        if clips:
            await asyncio.sleep(self.hear_secs)
            if self.unheard:
                raise NotSent("unavailable", self.unheard)
            self.clips.append(list(clips))
        return [self.HEARD[k % len(self.HEARD)] for k in range(len(clips))]

    def _screen(self, tid: str, client_id: str, text: str, heard: list[str],
                pictures: Sequence[Picture], files: Sequence[File]) -> State:
        if self.LIKELY_KEY in text:
            self._held[client_id] = _OnHold(tid, text, heard, pictures, files)
            return HELD
        return self._sent(tid, client_id, text, heard, pictures, files)

    def question(self, client_id: str) -> Question | None:
        if (hold := self._held.get(client_id)) is None:
            return None
        left = hold.text.split(self.LIKELY_KEY, len(hold.asked) + 1)[-1]
        private = (self.LIKELY_KEY + left).startswith(self.PRIVATE_KEY)
        return Question(f"{client_id[:6]}-{len(hold.asked)}",
                        "This holds a value that may be a secret. Nothing has gone to the session yet.",
                        ("secret", "not_secret", "private_key") if private else ("secret", "not_secret"))

    async def answer(self, client_id: str, answer_id: str, hold: str, choice: HoldChoice) -> State:
        if self.stopped:
            raise NotSent("unavailable")
        if answer_id not in self.taken:
            if (asked := self.question(client_id)) is None or asked.hold != hold:
                raise NotSent("stale", "That was answered already.")
            if choice not in asked.choices:
                raise NotSent("bad_request")
            held = self._held[client_id]
            held.asked.append(choice)
            self.taken[answer_id] = held.tid
            if len(held.asked) == held.text.count(self.LIKELY_KEY):
                del self._held[client_id]
                start, *rest = held.text.split(self.LIKELY_KEY)
                text = start + "".join((self.LIKELY_KEY if said == "not_secret" else "[removed]") + part
                                       for said, part in zip(held.asked, rest))
                self._sent(held.tid, client_id, text, held.heard, held.pictures, held.files)
        return HELD if client_id in self._held else SENT

    def _sent(self, tid: str, client_id: str, text: str, heard: list[str],
              pictures: Sequence[Picture], files: Sequence[File]) -> State:
        more: dict = {}
        about = self.remarks.get(client_id)
        if about:
            items = [{"piece": r.piece, "text": r.text} if r.clip is None else
                     {"piece": r.piece, "text": heard[r.clip], "voice": True} for r in about.items]
            heard = [words for at, words in enumerate(heard) if at not in {r.clip for r in about.items}]
        said = "\n\n".join(filter(None, (text, *heard)))
        if about:
            more["remarks"] = {"answer": about.answer, "text": said, "items": items}
            said = "\n\n".join(filter(None, (said, *(i["text"] for i in items))))
        mid = self._take(tid, client_id, said)
        more |= {"voice": True} if heard else {}
        added = [{"name": f"picture-{n}.{p.kind}", "size": len(p.data), "kind": "picture"}
                 for n, p in enumerate(pictures, 1)]
        added += [{"name": f.name, "size": len(f.data), "kind": "file"} for f in files]
        if added:
            more["attachments"] = [a["name"] for a in added]
        if files:
            self.files.append(list(files))
        if pictures:
            self.pictures.append(list(pictures))
            more["pictures"] = self._stage.keep(*((at, p.data) for at, p in enumerate(pictures)))
        self._stage.say(tid, "inbound", said, self._stage.ago(), actor="owner", source="user_message",
                        message_id=mid, client_id=client_id, message_ids=[mid], **more)
        if _get_channel_lock(tid).locked():
            entry = self._stage.waits(tid, said, self._stage.ago(), own={
                "client_id": client_id, "post_ids": [mid], "posted_by_bot": True,
                "attachments": added, "fixed": bool(about)})
            if client_id in self.interrupting:
                self._now(entry.id)
        return SENT

    def _now(self, entry_id: str) -> steering.Answer:
        """It goes first. What runs is not stopped: nothing runs here."""
        return steering.put_first(steering.Bot(self._stage.store, self._stage.runner, None), entry_id)

    async def change(self, tid: str, client_id: str, message: str, revision: int, text: str) -> State:
        self._check(tid, client_id)
        if client_id in self.taken:
            return SENT
        answer = steering.hold(message, revision)
        if not answer.done:
            raise NotSent("stale", steering.too_late(answer))
        if self.LIKELY_KEY in text:
            self._held[client_id] = _OnHold(tid, text, [], ())
            return HELD
        self._take(tid, client_id, text)
        steering.change(message, text)
        return SENT

    async def attachment(self, tid: str, ref: FileRef) -> bytes | None:
        self.asked.append((tid, ref))
        await asyncio.sleep(0)
        if self.discord_down:
            raise ConnectionError(ref.message_ids[0])
        return next((self.in_discord[id_, ref.at] for id_ in ref.message_ids if (id_, ref.at) in self.in_discord), None)

    async def older(self, tid: str, before: int) -> OldPage:
        self.asked_older.append((tid, before))
        await asyncio.sleep(self.old_secs)
        if self.discord_down:
            raise ConnectionError(tid)
        found = [m for m in self.old.get(tid, []) if int(m.id) < before]
        return OldPage(tuple(found[-50:]), int(found[-50].id) if len(found) > 50 else None)

    async def older_copy(self, tid: str, before: int, limit: int | None, since: float | None) -> OldPage | None:
        self.asked_copy.append((tid, before, limit))
        if self.copy_broken:
            raise ValueError(tid)
        if tid in self.in_file:
            return await self._real().older_copy(tid, before, limit, since)
        if tid not in self.copied:
            return None
        found = [m for m in self.old.get(tid, []) if int(m.id) < before]
        return OldPage(tuple(found[-50:]), int(found[-50].id) if len(found) > 50 else None)

    async def older_copy_at(self, tid: str, place: OldPlace, limit: int | None, since: float | None) -> OldPage | None:
        self.asked_copy.append((tid, place, limit))
        if self.copy_broken:
            raise ValueError(tid)
        return await self._real().older_copy_at(tid, place, limit, since)

    async def older_at(self, tid: str, place: OldPlace, limit: int | None) -> OldPage:
        self.asked_older.append((tid, place))
        await asyncio.sleep(self.old_secs)
        if self.discord_down:
            raise ConnectionError(tid)
        there = [m for m in self.old.get(tid, []) if limit is None or int(m.id) < limit]
        here = [m for m in there if int(m.id) > place.id][: 50 if place.after else 25]
        if not place.after:
            here = [m for m in there if int(m.id) <= place.id][-25:] + here
        if not here:
            return OldPage()
        return OldPage(tuple(here), int(here[0].id) if here[0] != there[0] else None,
                       int(here[-1].id) if here[-1] != there[-1] else None)

    def _real(self) -> AppInbox:
        """What reads the bot's own copy, with the file ``into_copy`` made."""
        real = AppInbox.__new__(AppInbox)
        real._bot = SimpleNamespace(_store=self._stage.store, _is_owner=lambda id_: id_ == older_world.OWNER)
        return real

    def sent_from_app(self) -> dict[int, dict[str, str]]:
        return {}

    def old_said(self, kept: Sequence[older_store.Stored], me: int, sent: Mapping[str, str],
                 go_on: Callable[[], None], *, as_kept: bool = False) -> list[OldMessage]:
        messages = [older_form.message(m) for m in kept if not m.purged]
        return discord_older.read(messages, me=me, is_owner=lambda id_: id_ == older_world.OWNER, go_on=go_on, from_app=sent,
                                  as_kept=as_kept)

    old_whole = AppInbox.old_whole

    async def older_picture(self, tid: str, message_id: str, at: int) -> bytes | None:
        self.asked.append((tid, message_id))
        await asyncio.sleep(0)
        if self.discord_down:
            raise ConnectionError(message_id)
        return self.in_discord.get((message_id, at))

    async def pick(self, tid: str, client_id: str, button: str) -> State:
        self._check(tid, client_id)
        if client_id in self.taken:
            return SENT
        prefix, _, rest = button.partition(":")
        instance_id, _, index = rest.rpartition(":")
        if prefix != "choice" or not index.isdecimal():
            raise NotSent("bad_request")
        offer, label = choices.claim_for_tap(self._stage.store, tid, instance_id, int(index))
        if offer is None:
            raise NotSent("stale", choices.STALE_TAP_TEXT)
        self._take(tid, client_id, button)
        self._stage.say(tid, "buttons_removed", "", self._stage.ago(), message_id=offer["msg_id"], prefix="choice:")
        self._stage.say(tid, "tap", "", self._stage.ago(), actor="owner", message_id=offer["msg_id"],
                        callback=button, label=label)
        return SENT

    async def put_off(self, client_id: str, tids: Sequence[str], until: float | None, *,
                      when_short: bool = False) -> PutOff:
        if self.stopped:
            raise NotSent("unavailable")
        s, now = self._stage, self._stage.now - self._stage.ago()
        if until is not None:
            until = snooze.latest(now) if when_short else until
            if not now < until <= snooze.latest(now):
                raise NotSent("bad_request", "Pick a time that is still to come.")
        asks = {item.thread_id for item in waiting.collect(s.store, s.look().threads, now=now, git=waiting.GitReader())}
        stayed = () if until is None else tuple(
            Stayed(tid, s.info(tid)[1].topic, "Nothing in it waits for you") for tid in tids if tid not in asks)
        put = [tid for tid in tids if tid not in {one.thread_id for one in stayed}]
        if put and client_id not in self.taken:
            self._take(put[0], client_id, f"{len(put)} until {until}")
            for tid in put:
                if until is None:
                    snooze.take_back(s.store, tid, now=now)
                else:
                    snooze.put_off(s.store, tid, until, now=now, short=when_short)
        return PutOff(tuple(put), stayed, until if put else None)

    async def snooze(self, tid: str, client_id: str, until: float | None) -> State:
        self._check(tid, client_id)
        now = self._stage.now - self._stage.ago()
        if client_id in self.taken:
            return SENT
        if until is not None and not now < until <= now + snooze.MAX_DAYS * 86_400:
            raise NotSent("bad_request", "Pick a time that is still to come.")
        self._take(tid, client_id, f"until {until}")
        if until is None:
            snooze.take_back(self._stage.store, tid, now=now)
        else:
            snooze.put_off(self._stage.store, tid, until, now=now)
        return SENT

    async def change_settings(self, tid: str, client_id: str, chosen: Settings) -> State:
        self._check(tid, client_id)
        if client_id not in self.taken:
            self._take(tid, client_id, f"set {json.dumps(dict(chosen), sort_keys=True)}")
            _, info = self._stage.info(tid)
            for name, value in chosen.items():
                setattr(info, name, value)
        return SENT

    async def pin(self, tid: str, client_id: str, pinned: bool) -> State:
        self._check(tid, client_id)
        if client_id not in self.taken:
            self._take(tid, client_id, "pin" if pinned else "unpin")
            now = self._stage.now - self._stage.ago()
            owner_marks.put(self._stage.store, tid, pinned_at=now if pinned else None)
        return SENT

    async def rename(self, tid: str, client_id: str, name: str) -> State:
        self._check(tid, client_id)
        if client_id not in self.taken:
            if secret_detect.scan(name) or not 0 < len(shown := plain_line(name, 81)) <= 80:
                raise NotSent("bad_request", "That can't be its name.")
            self._take(tid, client_id, "name")
            owner_marks.put(self._stage.store, tid, name=shown)
        return SENT

    async def close(self, client_id: str, asked: Sequence[ToClose]) -> Closed:
        async with self._one_act:
            if self.stopped:
                raise NotSent("unavailable")
            if client_id in self.closings:
                return self.closings[client_id][0]
            if client_id in self.taken:
                raise NotSent("bad_request")
            s, now = self._stage, self._stage.now - self._stage.ago()
            closed, stayed, cap = {}, [], s.look()
            source = s.source()
            for one in asked:
                try:
                    page = await source.ask(lambda w, tid=one.thread_id: w.thread(tid, Page([], 0, False, False, 0)))
                except KeyError:
                    page = None
                if page is None:
                    stayed.append(Stayed(one.thread_id, "", "It is not there any more"))
                    continue
                can = page["actions"]
                why = offers.why_open(offers.ThreadOffers(can["can"]), busy=offers.is_busy(cap, one.thread_id), target=one.target)
                if why is None and can["branch"] and not one.confirmed:
                    why = "Its branch is not merged yet"
                if why:
                    stayed.append(Stayed(one.thread_id, page["thread"]["title"], why))
                    continue
                closed[one.thread_id] = owner_marks.of(s.store, one.thread_id).closed_at
                owner_marks.put(s.store, one.thread_id, closed_at=now)
            source.stop()
            until = now + snooze.UNDO_SECS if closed else None
            done = Closed(tuple(closed), tuple(stayed), until)
            if closed:
                self._take(next(iter(closed)), client_id, f"close {len(closed)}")
                self.closings[client_id] = (done, closed)
            return done

    async def undo_close(self, client_id: str) -> tuple[str, ...]:
        if self.stopped:
            raise NotSent("unavailable")
        done, before = self.closings.get(client_id, (None, {}))
        if done is None or self._stage.now - self._stage.ago() > done.undo_until:
            raise NotSent("stale", "It is too late to undo that.")
        for tid, was in before.items():
            owner_marks.put(self._stage.store, tid, closed_at=was)
        return tuple(before)

    async def act(self, tid: str, client_id: str, action: Action, target: str,
                  message_id: str | None = None) -> tuple[State, str]:
        # The bot has nothing to wait for between the look and the claim. This has.
        async with self._one_act:
            if action == "branch" and client_id in self.taken:
                return SENT, self.taken[client_id]
            self._check(tid, client_id)
            if action not in ACTIONS:
                raise NotSent("bad_request")
            if client_id not in self.taken:
                await self._act(tid, client_id, action, target, message_id)
        return SENT, self.taken[client_id]

    async def _act(self, tid: str, client_id: str, action: Action, instance_id: str, message_id: str | None) -> None:
        s = self._stage
        if action in ("send_now", "cancel_waiting"):
            entry = pending.get(instance_id)
            if action == "send_now" and entry is not None and entry.steered:
                raise NotSent("stale", "Something changed in this session just now.")
            answer = self._now(instance_id) if action == "send_now" else steering.take_back(instance_id)
            if not answer.done:
                raise NotSent("stale", steering.too_late(answer))
            self._take(tid, client_id, f"{action}:{instance_id}")
            return
        source = s.source()
        try:
            now = (await source.ask(lambda w: w.thread(tid, Page([], 0, False, False, 0))))["actions"]
        finally:
            source.stop()
        if action in offers.KINDS or action == "missed":
            marks = now["missed"]
            if action == "missed" and marks.get(instance_id, "none") is None:
                missed.note(s.store.get_instance(instance_id), tid)
            elif action != "missed" and any(m and m["id"] == instance_id and m["kind"] is None for m in marks.values()):
                missed.amend_kind(instance_id, offers.KINDS[action])
            else:
                raise NotSent("stale", "That changed in the meantime. Nothing was done.")
            self._take(tid, client_id, f"{action}:{instance_id}")
            return
        if action not in self.ACTS:
            offered = now["answers"].get(message_id) if message_id else now["can"].get(action)
            if offered != instance_id:
                raise NotSent("stale", "That changed in the meantime. Nothing was done.")
            self._take(tid, client_id, f"{action}:{instance_id}")
            s.say(tid, "tap", "", s.ago(), actor="owner", callback=f"{action}:{instance_id}")
            if action == "branch":
                project, info = s.info(tid)
                self.taken[client_id] = s.thread(project, f"{info.topic} (branch)", s.ago(), human=s.ago(), branched_from=tid)
            else:
                self._more(tid, action, instance_id)
            return
        branch = now["branch"] or {"instance_id": None, "busy": False}
        if branch["busy"] or instance_id != (now["stop"] if action == "stop" else branch["instance_id"]):
            raise NotSent("stale", "That is over.")
        button, _ = self.ACTS[action]
        self._take(tid, client_id, f"{button}:{instance_id}")
        s.say(tid, "tap", "", s.ago(), actor="owner", callback=f"{button}:{instance_id}", label=action.capitalize())
        inst = s.store.get_instance(instance_id)
        if action == "stop":
            self._over(tid, action, inst)
            return
        done = announce_branch_action(inst)
        task = asyncio.create_task(self._settle(tid, action, inst))
        self._acts.add(task)
        task.add_done_callback(lambda _: (done(), self._acts.discard(task)))
        if not self.act_secs:
            await task

    async def _settle(self, tid: str, action: Action, inst: Instance) -> None:
        await asyncio.sleep(self.act_secs)
        self._over(tid, action, inst)

    def _over(self, tid: str, action: Action, inst: Instance) -> None:
        """What is different afterwards. A merge that failed before fails again."""
        s = self._stage
        if action == "stop":
            s.runner.tracked_ids -= {inst.id}
            live_state._entries.pop(inst.id, None)
            inst.status, inst.finished_at = InstanceStatus.KILLED, iso(s.now - s.ago())
            s.store.update_instance(inst)
        elif action == "merge" and inst.id in s.store.list_pending_merges():
            s.merge_failed(tid, inst.id, s.ago())
            return
        else:
            s.git(inst.repo_name or "", "worktree", "remove", "--force", inst.worktree_path or "")
            s.git(inst.repo_name or "", "branch", "-q", "-D", inst.branch or "")
        name = inst.branch if action != "stop" else inst.id
        s.say(tid, "message", self.ACTS[action][1].format(name), s.ago())

    def _more(self, tid: str, action: Action, target: str) -> None:
        """What the bot has taken away or added right after such a tap."""
        s = self._stage
        file = config.USAGE_QUEUE_FILE
        queue = json.loads(file.read_text(encoding="utf-8")) if file.exists() else []
        if action == "fresh_back":
            fresh_start.drop(s.store, tid)
            s.say(tid, "message", "Back in the old conversation. Your next message goes on in it.", s.ago())
            return
        if action == "fresh_start":
            run = s.run(tid, ago=s.ago(), origin=InstanceOrigin.FRESH_SUMMARY)
            words = "**Goal**: a table of every tide of next year.\n\n**Done**: all twelve months are checked against last year's."
            s.say(tid, "result", f"{words}\n\n*The next message here starts a new conversation, with this summary as its background.*", s.ago(),
                  instance_id=run.id, status="completed", origin=run.origin.value, shape="inline")
            fresh_start._write(s.store, tid, {"record": {"old": run.session_id, "at": run.created_at, "summary": words}}, persist=False)
            return
        if action == "close":
            s.store.put_recap(tid, (s.store.get_recap(tid) or {"open_items": [], "posted_at": s.now}) | {"closed_at": iso(s.now)})
            return
        if action == "queue":
            queue = [e | {"status": "queued", "run_at": iso(s.now + 2 * HOUR)} if e["qid"] == target else e for e in queue]
        else:
            queue = [e for e in queue if e["qid"] != target]
        file.write_text(json.dumps(queue), encoding="utf-8")
        s.store.cancel_wakes(tid)
        s.store.delete_watch(target)
        orchestrator.pop_resume_payload(SimpleNamespace(_store=s.store), target)
        if inst := s.store.get_instance(target):
            inst.cooldown_retry_at = None
            s.store.update_instance(inst)
            if action == "continue":
                s.store.clear_autopilot_chain(inst.session_id)
        if action not in ("queue", "stop_waiting"):
            s.live(s.run(tid, "running", ago=s.ago(), prompt="Go on"), tid, s.ago(), "Starting")

    async def item(self, client_id: str, key: str, action: offers.ItemAction, stamp: str | None = None,
                   device: str = "") -> State:
        if self.stopped:
            raise NotSent("unavailable")
        if client_id in self.taken:
            return SENT
        s = self._stage
        offer = offers.for_item(s.look(), key)
        if offer is None or action not in offer.actions or (offer.stamp and offer.stamp != stamp):
            raise NotSent("stale", "That changed in the meantime. Nothing was done.")
        kind, _, about = key.partition(":")
        if kind == "notice" and device in notices.read(s.store, s.now)[key].not_by:
            raise NotSent("stale", "Another device has to do that.")
        self._take("", client_id, f"{action} {key}")
        repo = about.rpartition(":")[0]
        if kind == "secret":
            vault.pop_request(about)
        elif action == "approve":
            s.store.set_deploy_config(repo, s.store.get_deploy_config(repo) | {"approved": True})
        elif action == "deploy":
            state = s.store.get_deploy_state(repo)
            if state is not None:
                state.boot_ref = state.current_ref
                s.store.set_deploy_state(repo, state)
            self._ended(key, repo, "Deployed", "")
        elif action == "later":
            auto_update.leave_for_later(s.store, about, s.now + DAY)
        elif action == "apply":
            s.desk = replace(s.desk, busy=s.desk.busy | {key})
        elif kind == "notice":
            notices.got_it(s.store, key)
        else:
            record = s.store.peer_received(about)
            s.store.peer_drop_received(about)
            if action == "run":
                self._ended(key, record["repo"], "Question from another machine", "A session answers it now.")
        return SENT

    def _ended(self, key: str, repo: str, title: str, text: str) -> None:
        s = self._stage
        done = capture.Outcome(key, repo, title, text, True, s.now - s.ago())
        s.desk = replace(s.desk, outcomes=(done, *s.desk.outcomes))

    def desk(self) -> capture.Desk:
        return self._stage.desk

    async def bot_settings(self) -> BotSettings:
        if self.stopped:
            raise NotSent("unavailable")
        s = self._stage
        return BotSettings(
            public_usage(s.usage, datetime.fromtimestamp(s.now, timezone.utc)), None, self.quiet_hours, self.brake,
            tuple(self.schedules.values()),
            (Nudge("nudge-1", "Look whether the lanterns are lit.", "harbor", 7 * DAY, s.now + 2 * DAY),),
            BotSelf("1.4.0", s.now - 26 * HOUR, Newer("1.5.0", ("The berth list loads twice as fast",)),
                    self.restart_waits, self.works, 60, 120))

    async def restart(self, client_id: str) -> None:
        if self.stopped:
            raise NotSent("unavailable")
        if client_id not in self.taken:
            self._take("", client_id, "restart")
            now = self._stage.now - self._stage.ago()
            self.restart_waits = self.restart_waits or Restart("holding", now, now + HOUR)

    async def set_quiet(self, to: Literal["on", "off", "usual"] | Times) -> None:
        now = self.quiet_hours
        if self.stopped:
            raise NotSent("unavailable")
        if to == "usual":
            self.quiet_hours = replace(now, on=True, times=now.usual or now.times, usual=None)
        elif isinstance(to, Times):
            self.quiet_hours = replace(now, on=True, times=to, usual=Times("03:00", "09:00"))
        else:
            self.quiet_hours = replace(now, on=to == "on")

    async def set_brake(self, to: Literal["on", "off"] | int) -> None:
        if self.stopped:
            raise NotSent("unavailable")
        off = to == "off"
        self.brake = replace(
            self.brake, kept=to if isinstance(to, int) else self.brake.kept, standing="off" if off else "open", waits=(),
            lifts_at=None, off_until=self._stage.now + 2 * DAY if off else None)

    def schedules_of(self, devices: Collection[str]) -> tuple[str, ...]:
        return tuple(self.schedules[sid].name for sid, by in self.made_by.items() if by in devices and sid in self.schedules)

    async def add_schedule(self, client_id: str, wanted: NewSchedule, device: str) -> None:
        if self.stopped:
            raise NotSent("unavailable")
        if client_id in self.taken:
            return
        if wanted.repo not in self._stage.store.list_repos():
            raise NotSent("stale", "That project is not there any more. Pick another one.")
        self._take("", client_id, f"schedule {wanted.repo} {wanted.when}")
        sid = f"made-{len(self.made_by) + 1}"
        self.made_by[sid] = device
        self.schedules[sid] = OwnSchedule(sid, wanted.text.splitlines()[0], wanted.text, wanted.repo, wanted.change_files,
                                          wanted.when, False, False, False, False, self._stage.now + HOUR, None)

    async def on_schedule(self, client_id: str, sid: str, action: ScheduleAction, once: str | None = None) -> None:
        if self.stopped:
            raise NotSent("unavailable")
        if client_id in self.taken:
            return
        if sid not in self.schedules:
            raise NotSent("stale", "That schedule is not there any more.")
        row = self.schedules[sid]
        if action == "resume" and row.over and once is None:
            raise NotSent("bad_request", "It was meant for one moment, and that is over. Pick a new one.")
        self._take("", client_id, f"{action} {sid}" + (f" {once}" if once else ""))
        if action == "delete":
            del self.schedules[sid]
        elif action == "run_now":
            self.schedules[sid] = replace(row, running=True)
        else:
            self.schedules[sid] = replace(row, paused=action == "pause", over=False, when=Once(once) if once else row.when)

    # Two of them are in the project list as something else already.
    FOLDERS = (("folder-1", "sail-loft", None, HOUR), ("folder-2", "harbour", None, 3 * HOUR),
               ("folder-3", "mill", "mill", DAY), ("folder-4", "Rope Walk 2", None, 40 * DAY))

    async def project_folders(self) -> Folders:
        if self.stopped:
            raise NotSent("unavailable")
        mine = {n.folder: n.name for n in self.new}
        return Folders((PickRoot("root-1", "Projects"),), tuple(
            PickFolder(id_, name, "root-1", mine.get(id_, project), self._stage.now - ago)
            for id_, name, project, ago in self.FOLDERS), True)

    async def add_project(self, client_id: str, wanted: NewProject) -> str:
        if self.stopped:
            raise NotSent("unavailable")
        if client_id not in self.taken:
            store = self._stage.store
            if wanted.name in store.list_repos():
                raise NotSent("bad_request", f"That name is too close to a project you have: {wanted.name}. Pick another one.")
            if wanted.name == "harbour" and not wanted.similar_ok:
                raise NotSent("similar", "You already have harbor. Is this another project?")
            self._take("", client_id, f"project {wanted.name}")
            self.new.append(wanted)
            self._stage.project(wanted.name)
        return wanted.name

    def _known(self, name: str) -> None:
        if self.stopped:
            raise NotSent("unavailable")
        if name not in self._stage.store.list_repos():
            raise NotSent("not_found", "The bot does not have this project any more.")

    async def hide_project(self, name: str, hidden: bool) -> None:
        self._known(name)
        self._stage.store.set_repo_dormant(name, hidden)

    async def describe_project(self, name: str, text: str) -> None:
        self._known(name)
        own = text or "What the project says of itself."
        self._stage.store.set_repo_description(name, own, "repo.json" if text else "CLAUDE.md", "", 0.0, "")

    async def accounts(self) -> Accounts:
        if self.stopped:
            raise NotSent("unavailable")
        going = self.sign_in is not None and self.sign_in.step not in ("done", "failed")
        return Accounts(tuple(replace(a, can=tuple(c for c in a.can if not (going and c == "sign_in")))
                              for a in self.claude), self.sign_in, None)

    async def on_account(self, account: str, action: AccountAction) -> None:
        one = next((a for a in (await self.accounts()).accounts if a.id == account), None)
        if one is None:
            raise NotSent("not_found")
        if action not in one.can:
            raise NotSent("stale", "That can't be done about this account any more.")
        if action == "wait":
            self._account(account, waits_until=self._stage.now + 7 * DAY,
                          can=tuple(c for c in one.can if c != "wait"))
        elif action == "retry":
            self._works_again(account)
        elif action == "sign_in":
            self.sign_in = SignIn(f"{len(self.got) + 1:016x}", account, "starting", None, "", self._stage.now + 600)
            self._later(self._to, "code", link="https://claude.ai/invented-page")

    async def sign_in_code(self, sign_in: str, code: str) -> None:
        if self.sign_in is None or (self.sign_in.id, self.sign_in.step) != (sign_in, "code"):
            raise NotSent("stale", "This sign-in does not wait for a code any more.")
        self.codes += 1
        self._to("checking")
        if code == "wrong":
            self._later(self._to, "failed", text="That code did not work, so nothing changed. Start again, and copy the whole code.")
        else:
            self._works_again(self.sign_in.account)
            self._later(self._to, "done", text="Signed in. Work can use this account again.")

    async def stop_sign_in(self, sign_in: str) -> None:
        if self.sign_in is not None and self.sign_in.id == sign_in:
            self._to("failed", text="Stopped. Nothing changed.")

    def _to(self, step: str, link: str | None = None, text: str = "") -> None:
        if self.sign_in is not None and self.sign_in.step not in ("done", "failed"):
            self.sign_in = replace(self.sign_in, step=step, link=link, text=text)

    def _later(self, do: Callable[..., None], *args: object, **more: object) -> None:
        asyncio.get_running_loop().call_later(self.sign_in_secs, lambda: do(*args, **more))

    def _account(self, account: str, **more: object) -> None:
        self.claude = [replace(a, **more) if a.id == account else a for a in self.claude]

    def _works_again(self, account: str) -> None:
        self._account(account, state="works", text=None, since=None, waits_until=None,
                      ends=self._stage.now + 28 * DAY, can=("sign_in",))
        for folder in (MAIN_ACCOUNT, SPARE_ACCOUNT):
            if account_id(folder) == account:
                self._stage.store.resolve_account_alert(folder)

    async def started(self, repo: str, client_id: str) -> tuple[State, str] | None:
        if self.stopped:
            raise NotSent("unavailable")
        if repo not in self._stage.projects:
            raise NotSent("not_found")
        if client_id in self._starting:
            return await asyncio.shield(self._starting[client_id])
        tid = self.thread_of(client_id)
        return None if tid is None else (HELD if client_id in self._held else SENT, tid)

    async def start(self, repo: str, client_id: str, find: Callable[[], Awaitable[Start]]) -> tuple[State, str]:
        if (known := await self.started(repo, client_id)) is not None:
            return known
        task = self._starting[client_id] = asyncio.create_task(self._start(repo, client_id, find))
        task.add_done_callback(lambda _: self._starting.pop(client_id, None))
        return await asyncio.shield(task)

    async def _start(self, repo: str, client_id: str, find: Callable[[], Awaitable[Start]]) -> tuple[State, str]:
        s, start = self._stage, await find()
        heard = await self._hear(start.clips)
        self.starts.append(start)
        tid = s.thread(repo, "new-session", s.ago(), human=s.ago(), **start.settings)
        if start.about:
            s.say(tid, "message", f"-# About: {start.about}", s.ago(), silent=True)
        return self._screen(tid, client_id, start.text, heard, start.pictures, start.files), tid

    def sent_at(self, client_id: str) -> float | None:
        return self.at.get(client_id)

    def thread_of(self, client_id: str) -> str | None:
        tid = self.taken[client_id] if client_id in self.taken else getattr(self._held.get(client_id), "tid", None)
        if tid is None and self.starting:
            raise NotSent("unavailable")
        return tid

    async def stop(self) -> None:
        self.stopped = True
        if self._acts:
            await asyncio.wait(self._acts)


def invented(folder: Path, now: float) -> tuple[Stage, dict[str, str]]:
    """The stage, and the threads in it by what they are there for."""
    s = Stage(folder, now)
    t: dict[str, str] = {}

    s.project("harbor", "Berth planning for a small harbor: who lies where, and until when.")
    s.project("orchard", "Counts apples from photos of the trees.")
    s.project("lantern", "A lamp that follows the sun.", hidden=True)
    s.project("magpie", "Trades made-up coins on paper, to see whether its rules are any good.")
    s.project("driftwood", "A world for six friends to build in. It sleeps when nobody is there.")

    # Out of one thread: two rounds of helpers in two projects, and a branch.
    t["parent"] = s.thread("harbor", "A calendar that works on a phone", 9 * HOUR, turn=20 * MIN, human=8 * HOUR)
    t["old_a"] = s.thread("harbor", "What the harbor master asks for", 8 * HOUR, parent_thread_id=t["parent"])
    t["old_b"] = s.thread("orchard", "How the photo page does its swiping", 8 * HOUR - 10, parent_thread_id=t["parent"])
    t["asks"] = s.thread("harbor", "Swipe between weeks", 2 * HOUR, parent_thread_id=t["parent"])
    t["busy_child"] = s.thread("orchard", "One date picker for both projects", 2 * HOUR - 5, parent_thread_id=t["parent"],
                               mode="build")
    t["failed_child"] = s.thread("harbor", "Berths that overlap", 2 * HOUR - 10, parent_thread_id=t["parent"])
    t["branch"] = s.thread("harbor", "What if weeks start on Sunday", 90 * MIN, branched_from=t["parent"],
                           turn=80 * MIN, human=70 * MIN)
    s.run(t["parent"], ago=20 * MIN, summary="Started three helpers for the calendar.",
          spawn_dispatched_thread_ids=[t["asks"], t["busy_child"], t["failed_child"]])
    s.past(t["old_a"], 7.5 * HOUR, summary="They need the length of the ship first.")
    s.past(t["old_b"], 7.6 * HOUR, summary="It uses the browser's own scrolling.")
    # It asks its parent. That is no question to the owner.
    s.run(t["asks"], ago=30 * MIN, needs_input=True, summary="Should a swipe skip empty weeks?")
    s.run(t["failed_child"], "failed", ago=50 * MIN, error="The tests did not start.")
    s.run(t["branch"], ago=80 * MIN, summary="Four places assume Monday.")
    s.live(s.run(t["busy_child"], "running", ago=6 * MIN, prompt="Move the date picker into its own part"),
           t["busy_child"], 6 * MIN, "Editing the date picker", 41)

    # Busy, each in its own way.
    t["stalled"] = s.thread("orchard", "Count apples behind leaves", 3 * HOUR, human=40 * MIN)
    s.live(s.run(t["stalled"], "running", ago=40 * MIN), t["stalled"], 40 * MIN, "Running the photo set", 72, True)
    t["between"] = s.thread("harbor", "Tides in the berth list", 5 * HOUR, human=4 * HOUR)
    s.run(t["between"], ago=2 * MIN, id="t-70", origin=InstanceOrigin.BUILD, summary="Built.")
    s.track("chain:t-70")
    t["held"] = s.thread("harbor", "Print the week on one page", 26 * HOUR, human=5 * MIN)
    s.past(t["held"], 25 * HOUR, summary="The page is too wide for A4.")
    s.held(t["held"], "ab12", 5 * MIN, "Make it fit on A4", lane="drain")

    # Waiting for the owner.
    t["question"] = s.thread("harbor", "Which harbors come first", 7 * HOUR, turn=100 * MIN, human=3 * HOUR,
                             mode="explore", effort="xhigh", model="claude-sonnet-4-5")
    s.run(t["question"], ago=100 * MIN, id="q-50", needs_input=True, summary="Start with the three nearest ones?")
    s.store.put_choice_offer(t["question"], {
        "instance_id": "q-50", "msg_id": "41", "labels": ["The three nearest", "All of them"], "repo": "harbor",
        "offered_at": time.time()})
    t["turn"] = s.thread("harbor", "Ships that arrive at night", 30 * HOUR, turn=26 * HOUR, human=29 * HOUR)
    s.run(t["turn"], ago=26 * HOUR, summary="Night arrivals are marked with a moon.")
    t["open_items"] = s.thread("orchard", "A page for the harvest", 50 * HOUR, turn=49 * HOUR, human=49.5 * HOUR)
    s.run(t["open_items"], ago=49 * HOUR, summary="The harvest page is live.")
    s.store.put_recap(t["open_items"], {"repo": "orchard", "headline": "The harvest page is live",
                                        "open_items": ["Add the weights", "Ask for a logo"],
                                        "posted_at": now - 49 * HOUR})
    t["failed"] = s.thread("orchard", "Photos from the drone", 28 * HOUR, turn=27 * HOUR, human=27.5 * HOUR)
    s.run(t["failed"], "failed", ago=27 * HOUR, error="The drone folder is empty.")

    # Over.
    t["old_failure"] = s.thread("harbor", "Weather from a second source", 12 * DAY, turn=11 * DAY, human=11.5 * DAY)
    s.past(t["old_failure"], 11 * DAY, "failed", summary="The second source needs a contract.")
    t["killed"] = s.thread("harbor", "Colours for each quay", 6 * DAY, turn=5 * DAY, human=5.5 * DAY)
    s.run(t["killed"], "killed", ago=5 * DAY)
    t["closed"] = s.thread("harbor", "Names on the map", 10 * DAY, turn=9 * DAY, human=9.5 * DAY)
    s.past(t["closed"], 9 * DAY, summary="Every quay has its name.")
    s.store.put_recap(t["closed"], {"repo": "harbor", "headline": "Every quay has its name", "open_items": [],
                                    "posted_at": now - 9 * DAY, "closed_at": iso(now - 9 * DAY + 30)})
    t["no_record"] = s.thread("harbor", "Ideas for the harbor", 40 * DAY)
    t["resting"] = s.thread("lantern", "Follow the sun in winter", 30 * DAY)
    s.past(t["resting"], 29 * DAY, summary="It works down to a sun of ten degrees.")
    for n in range(1, 25):
        tid = s.thread("harbor", f"Quay {n} on the map", (20 + n) * DAY)
        s.past(tid, (19.5 + n) * DAY, summary=f"Quay {n} is drawn.")
    t["finished"] = tid
    t["family"] = s.thread("orchard", "Every tree gets a number", 15 * DAY)
    s.past(t["family"], 13 * DAY, summary="All rows are numbered.")
    for n in range(1, 34):
        tid = s.thread("orchard", f"Row {n} of the trees", 15 * DAY - HOUR - n, parent_thread_id=t["family"])
        s.past(tid, 14 * DAY - n * MIN, summary=f"Row {n} has its numbers.")

    # Git: one branch to merge, one that is still open, one that was merged.
    s.git("harbor", "init", "-q", "-b", "master")
    s.git("harbor", "commit", "-q", "--allow-empty", "-m", "Start", ago=60 * DAY)
    t["ready"] = s.thread("harbor", "Ships by length", 20 * HOUR, turn=19 * HOUR, human=18 * HOUR)
    tree = folder / "harbor" / ".worktrees" / "t-80"
    s.git("harbor", "worktree", "add", "-q", "-b", "claude-bot/t-80", str(tree))
    s.git("harbor", "-C", str(tree), "commit", "-q", "--allow-empty", "-m", "Sort by length", ago=19 * HOUR)
    s.run(t["ready"], ago=19 * HOUR, id="t-80", origin=InstanceOrigin.BUILD, branch="claude-bot/t-80",
          original_branch="master", worktree_path=str(tree), summary="Ships can be sorted by length.")
    s.git("harbor", "branch", "claude-bot/t-81", "master")          # nothing in it
    s.git("harbor", "checkout", "-q", "-b", "claude-bot/t-60")
    s.git("harbor", "commit", "-q", "--allow-empty", "-m", "Draw the names", ago=9.2 * DAY)
    s.git("harbor", "checkout", "-q", "master")
    s.git("harbor", "merge", "-q", "--no-ff", "-m", "Merge claude-bot/t-60 ([t-61:names])", "claude-bot/t-60", ago=9 * DAY)
    s.git("harbor", "branch", "-q", "-D", "claude-bot/t-60")
    s.past(t["closed"], 9 * DAY, id="t-61", summary="Every quay has its name.")

    _conversations(s, t)
    _live_pages(s, t)
    s.usage = [AccountUsage(
        label="Main", config_dir="/somewhere/private", state="ok", session_pct=34.0,
        session_resets_at=datetime.fromtimestamp(now + 2 * HOUR, tz=timezone.utc), week_pct=61.0,
        week_resets_at=datetime.fromtimestamp(now + 3 * DAY, tz=timezone.utc),
        scoped=[("Largest model", 80.0, None)], error="an address in here", fetched_at=now - 40)]
    return s, t


def with_actions(s: Stage, t: dict[str, str]) -> None:
    """One more project, with a thread for every answer to "what can be done
    here now". Apart from ``invented``, so that nothing there has to count them."""
    s.project("ropewalk", "Rope by the meter, made to order.")
    s.git("ropewalk", "init", "-q", "-b", "master")
    s.git("ropewalk", "commit", "-q", "--allow-empty", "-m", "Start", ago=20 * DAY)

    def built(key: str, name: str, topic: str, ago: float, said: str, tree: dict[str, str] | None = None,
              buttons: list[list[dict[str, str]]] | None = None) -> Instance:
        t[key] = s.thread("ropewalk", topic, ago + HOUR, turn=ago, human=ago + 30 * MIN)
        s.say(t[key], "inbound", f"{topic}, please.", ago + 30 * MIN, actor="owner", source="user_message", message_id=s.id_at(ago + 30 * MIN))
        answer = s.id_at(ago)
        s.say(t[key], "result", said, ago, message_id=answer, instance_id=name, status="completed", origin="build",
              shape="inline", meta={"Branch": f"claude-bot/{name}"},
              buttons=buttons or [[{"label": "Merge", "data": f"merge:{name}"}, {"label": "Discard", "data": f"discard:{name}"}]])
        return s.run(t[key], ago=ago, id=name, origin=InstanceOrigin.BUILD, summary=said, jsonl_uuid_by_msg_id={answer: "u1"},
                     **(s.branch("ropewalk", name, ago) if tree is None else tree))

    def work(inst: Instance) -> dict[str, str | None]:
        return {"branch": inst.branch, "original_branch": inst.original_branch, "worktree_path": inst.worktree_path}

    # A chain that stops before the merge. The turn that wrote its end card has
    # the branch too, and is newer than the build that owns it.
    build = built("act_held", "t-90", "Rope in two colours", 50 * MIN, "Two strands can have a colour of their own.")
    s.run(t["act_held"], ago=45 * MIN, id="q-90", origin=InstanceOrigin.RECAP, **work(build))
    s.store.put_recap(t["act_held"], {
        "repo": "ropewalk", "headline": "Rope can have two colours", "open_items": [], "held": True, "posted_at": s.now - 44 * MIN,
        "instance_id": "t-90", "branch_instance_id": "t-90", "msg_id": "90"})

    build = built("act_failed", "t-91", "Prices per meter", 3 * HOUR, "Every rope has its price.")
    s.store.set_pending_merge("t-91", session_id=build.session_id, channel_id=t["act_failed"], repo_name="ropewalk",
                              message="", branch=build.branch, target="master")
    s.merge_failed(t["act_failed"], "t-91", 2.9 * HOUR)

    # The resolver works on the branch, in this thread and in a session of its own.
    build = built("act_resolving", "t-92", "Order by phone", 4 * HOUR, "Orders by phone get a number.")
    s.store.set_pending_merge("t-92", session_id=build.session_id, channel_id=t["act_resolving"], repo_name="ropewalk",
                              message="", branch=build.branch, target="master")
    s.live(s.run(t["act_resolving"], "running", ago=3 * MIN, id="q-92", origin=InstanceOrigin.RESOLVE_MERGE,
                 prompt="Bring the branch up to date", session_id="s-resolver", **work(build)),
           t["act_resolving"], 3 * MIN, "Reading both sides", 12)

    build = built("act_paused", "t-93", "Knots with pictures", 5 * HOUR, "Every knot has a picture. The check did not pass.",
                  buttons=[[{"label": "Continue Autopilot", "data": "continue_autopilot:t-93"}]])
    s.store.set_autopilot_chain(build.session_id, ["verify", "merge"])
    s.store.set_autopilot_chain_status(build.session_id, "paused", reason="failed")
    # The store stamps this with the real clock, and nobody waits for a week.
    s.store._autopilot_chain_meta[build.session_id]["updated_at"] = iso(s.now - 5 * HOUR)

    # Merged from Discord right now, on the card of the run before the last.
    build = built("act_busy", "t-94", "Longer ropes", 6 * HOUR, "Ropes of up to 400 meters.")
    s.run(t["act_busy"], ago=5.5 * HOUR, id="q-94", origin=InstanceOrigin.REVIEW_CODE, summary="Looks right.", **work(build))
    s.in_flight(build)

    # Its card is still there, and its branch is not.
    built("act_gone", "t-95", "Ropes for a swing", 7 * HOUR, "A swing gets a thicker rope.",
          {"branch": "claude-bot/t-95", "original_branch": "master",
           "worktree_path": str(s.folder / "ropewalk" / ".worktrees" / "t-95")})

    # It starts when the limit is over. There is no run to stop before that.
    t["act_parked"] = s.thread("ropewalk", "Weigh a rope by its length", 8 * HOUR, human=10 * MIN)
    s.run(t["act_parked"], "failed", ago=10 * MIN, id="q-96", error="Out of usage.",
          cooldown_retry_at=iso(s.now + HOUR), cooldown_channel_id=t["act_parked"])


def with_waits(s: Stage, t: dict[str, str]) -> None:
    """One more project, with a thread for everything that can go on by itself,
    and for what became too old to ask. The app is held to the same cases."""
    s.project("lighthouse", "The lamp, the horn and who polishes them.")

    def answered(key: str, topic: str, ago: float, said: str, **fields: object) -> str:
        t[key] = s.thread("lighthouse", topic, ago + HOUR, turn=ago, human=ago + 30 * MIN)
        s.say(t[key], "inbound", f"{topic}, please.", ago + 30 * MIN, actor="owner", source="user_message",
              message_id=s.id_at(ago + 30 * MIN))
        run = s.run(t[key], **({"status": "completed", "ago": ago, "summary": said} | fields))
        s.say(t[key], "result", said, ago, message_id=s.id_at(ago), instance_id=run.id, status=run.status.value,
              origin="direct", shape="inline", meta={})
        return t[key]

    s.wake(answered("wait_wake", "Paint the door", 40 * MIN, "The first coat is on."), 3 * HOUR, "The paint has to dry")
    s.watch(answered("wait_watch", "Test the horn all night", 12 * MIN, "The long test runs."), 12 * MIN, "Horn test", progress="45%")
    s.held(answered("wait_usage", "Count the ships of a year", 3 * HOUR, "Say the word and I count them."), "u1", 10 * MIN,
           "Count them", until=2 * HOUR)
    s.held(answered("wait_brake", "Compare three lamps", 5 * HOUR, "Two of them are on paper."), "b1", 20 * MIN,
           "Compare the third one too", lane="brake")

    # It answered, and its helpers did not. One of them rests itself.
    parent = answered("wait_others", "A new roof", 30 * MIN, "Two helpers look at it.")
    child = s.thread("lighthouse", "Which slates", 29 * MIN, parent_thread_id=parent)
    s.run(child, ago=25 * MIN, summary="The shop opens at nine.")
    s.wake(child, 5 * HOUR, "The shop is closed")
    done = s.thread("lighthouse", "How many slates", 29 * MIN, parent_thread_id=parent)
    s.run(done, ago=20 * MIN, summary="Four hundred.")

    # It should have gone on, and did not.
    s.wake(answered("wait_late", "Is the fog gone", 2 * HOUR, "I look again in an hour."), -40 * MIN, "Fog")
    s.wake(answered("wait_owner", "Order new glass", 90 * MIN, "It needs your login first."), 6 * HOUR,
           "Your login at the glass shop", asks_owner=True)
    # A nudge is nothing it waits for.
    s.nudge(answered("wait_nudge", "The daily look at the lamp", 4 * HOUR, "The lamp is fine."), 20 * HOUR)
    s.held(answered("wait_pick", "Polish the brass", 6 * HOUR, "Shall I?"), "p1", 15 * MIN, "Yes, all of it", until=HOUR,
           status="awaiting_choice")

    # Nobody replied for more than two days.
    answered("wait_old_question", "The name of the boat", 3 * DAY, "Which name shall it have?", needs_input=True)
    answered("wait_old_failure", "Measure the tide", 2.5 * DAY, "The tide table is gone.", status="failed", error="The tide table is gone.")
    s.store.put_choice_offer(answered("wait_old_pick", "A colour for the tower", 4 * DAY, "Red or white?"), {
        "instance_id": "q-1", "msg_id": "42", "labels": ["Red", "White"], "repo": "lighthouse", "offered_at": s.now - 4 * DAY})


def with_messages(s: Stage, t: dict[str, str]) -> None:
    """One more project, whose sessions are at work while messages wait for them."""
    s.project("pilot-boat", "Who brings which ship in, and when.")

    def at_work(key: str, topic: str, said: str, source: str = "user_message") -> str:
        tid = t[key] = s.thread("pilot-boat", topic, HOUR, turn=30 * MIN, human=6 * MIN)
        s.say(tid, "inbound", said, 6 * MIN, actor="owner", source="user_message", message_id=s.id_at(6 * MIN))
        s.live(s.run(tid, "running", ago=6 * MIN, prompt=said), tid, 6 * MIN, "Reading the tide table", 23)
        s.takes(tid, source)
        return tid

    two = at_work("msg_two", "Which pilot is free", "Make a list of who is free tonight.")
    s.waits(two, "Leave out the ones on holiday.", 4 * MIN, pending_id="1a",
            own={"before": "[Quoted from a page] The names of all pilots", "after": "\n\nRead it at /somewhere/private/plan.pdf",
                 "client_id": "message-0000000041",
                 "attachments": [{"name": "plan.pdf", "size": 48_213, "kind": "file"}, {"name": "quay.jpg", "size": 91_004, "kind": "picture"}]})
    s.waits(two, "And sort them by name.", 2 * MIN, pending_id="1b")

    chain = at_work("msg_chain", "A rota for the winter", "Build it.")
    s.store.set_autopilot_chain(s.info(chain)[1].session_id, ["review_code", "verify", "release", "merge"])
    first = s.waits(chain, "Use the colours of the harbor.", 3 * MIN, pending_id="2a")
    first.steered, first.first = True, 1
    s.waits(chain, "Print it as well?", 5 * MIN, pending_id="2b", is_owner=False, user_name="Robin")
    press = s.waits(chain, "", MIN, pending_id="2c", callback_action="review_code")
    press.own = None
    change = s.waits(chain, "One page for a month.", 4 * MIN, pending_id="2d")
    change.state = pending.HELD

    release = at_work("msg_release", "The first real rota", "Release it.", source="callback_resume")
    s.store.set_autopilot_chain(s.info(release)[1].session_id, ["release", "merge"])
    s.waits(release, "Add the names of the boats later.", MIN, pending_id="3a")


def with_items(s: Stage, t: dict[str, str]) -> None:
    """One more project, with everything that waits for the owner next to the
    sessions, and a parent whose helpers are done."""
    s.project("foundry", "Bells, from the wax to the first ring.")
    s.project("bellows", "The air for the furnace.")
    s.project("mould-shop", "The forms the bells are cast in.")

    def deploy(repo: str, command: str, approved: bool, error: str | None, *changes: str) -> None:
        s.store.set_deploy_config(repo, {"command": command, "approved": approved})
        s.store.set_deploy_state(repo, DeployState(
            boot_ref="a1", current_ref="b2", pending_sessions=["s1"] * len(changes),
            pending_changes=list(changes), last_deploy_error=error))

    deploy("foundry", "make install && systemctl --user restart foundry", False, None,
           "The furnace says how warm it is", "A bell can have two names")
    deploy("bellows", "./deploy.sh --quick", True, "exit 1: the air valve is stuck", "Less noise at night")
    deploy("mould-shop", "self", True, None, "The forms have numbers")
    asks = t["items_key"] = s.thread("foundry", "Order more tin", 2 * HOUR, turn=20 * MIN, human=HOUR)
    s.run(asks, ago=20 * MIN, summary="I need the key of the shop to look at the prices.")
    token = vault.add_request("TIN_SHOP_TOKEN", "foundry", asks, s.info(asks)[1].session_id,
                              reason="to read the prices of the tin shop")
    with vault._lock:   # it stamps this with the real clock
        kept = vault._read_unlocked()
        kept["requests"][token] |= {"msg_id": "90", "created_at": s.now - 20 * MIN}
        vault._write_unlocked(kept)
    s.store.peer_put_received({"id": "pq1", "status": peer_questions.CARDED, "created_at": s.now - 5 * MIN, "repo": "bellows",
                               "text": "How much air does the furnace need?\nAnd is that per hour?", "card_message_id": "91"})
    # A bot of its own, with a commit on master that it does not have yet.
    (s.folder / "own").mkdir()
    s.git("own", "init", "-q", "-b", "master")
    s.git("own", "commit", "-q", "--allow-empty", "-m", "Start", ago=DAY)
    newer = s.git("own", "commit-tree", "-p", "HEAD", "-m", "A louder bell", "HEAD^{tree}", ago=HOUR).strip()
    config.CHECKOUT_ROOT = s.folder / "own"
    auto_update._record_carded(s.store, newer, ["c1a2b3c A louder bell", "d4e5f6a The clapper stays on"])
    s.store.set_platform_state(auto_update._STATE_KEY, s.store.get_platform_state(auto_update._STATE_KEY) | {"carded_at": s.now - HOUR})
    parent = t["items_resume"] = s.thread("foundry", "A bell for the town hall", 3 * HOUR, turn=90 * MIN, human=2 * HOUR)
    s.run(parent, ago=90 * MIN, summary="Two helpers look at the size and at the tone.")
    s.store.set_platform_state("discord", (s.store.get_platform_state("discord") or {}) | {
        orchestrator._PAYLOAD_KEY: {"r1": {"thread_id": parent, "prompt": "Both are done.", "at": iso(s.now - 30 * MIN), "msg_id": "92"}}})


def with_deploys(s: Stage) -> None:
    """A project that can go out whenever the owner wants. The last time failed."""
    s.store.set_deploy_config("harbor", {"command": "make tables && systemctl --user restart harbor-tables", "approved": True, "label": "Restart"})
    s.desk = replace(s.desk, deployed={"harbor": LastRun(
        False, "exit 1: no tide for the north quay", "Reading 6 stations\nexit 1: no tide for the north quay", s.now - 5 * MIN)})


def with_notices(s: Stage) -> None:
    """What the bot has to say itself: one of each sort, one that happened often,
    and one that asks. In projects of ``invented``."""
    s.notice("device", "9f9f9f9f", "Kitchen tablet came in with a code from Phone. If that was not you, forget it under "
             "Devices and apps, and Phone as well.", 4 * MIN)
    for ago in (3 * HOUR, 2 * HOUR, 9 * MIN):
        s.notice("schedule_failed", "sched-1", "The page of the tides did not answer within 30 seconds.", ago,
                 name="Tides of the week", repo="harbor")
    s.notice("monitor_level", "tides", "The water stands 40 cm above the mark. <b>Look</b> at https://bot.example.ts.net/x", 50 * MIN,
             name="tides", repo="harbor")
    s.notice("schedule_news", "sched-2", "Two new moorings on the list, both on the north quay.", 30 * MIN,
             name="Moorings", repo="harbor")
    s.notice("brake_on", "", "91% of the week is used. Work that starts by itself waits until Thursday.", 5 * HOUR)


def with_pictures(s: Stage, t: dict[str, str], inbox: Postbox) -> None:
    """One more project, with pictures from both sides and some from before the
    bot kept copies. Apart from ``invented`` for the same reason."""
    s.project("kiln", "Pots and glazes, one photo at a time.")
    blue, clay, sand, moss = (40, 90, 170), (170, 80, 50), (200, 170, 110), (70, 120, 70)
    tid = t["pictures"] = s.thread("kiln", "The blue glaze comes out grey", 3 * DAY, turn=20 * MIN, human=30 * MIN)
    before = s.id_at(3 * DAY)
    inbox.in_discord[before, 0] = png(900, 600, clay)
    s.say(tid, "inbound", "This is how it came out last week.", 3 * DAY, actor="owner", source="user_message",
          message_id=before, message_ids=[before], attachments=["last-week.jpg", "last-month.jpg", "firing.csv"])
    s.say(tid, "result", "The kiln was too cold for this glaze. Send me a photo of the next one.", 3 * DAY - 5 * MIN,
          message_id=s.id_at(3 * DAY - 5 * MIN), status="completed")
    now = s.id_at(30 * MIN)
    s.say(tid, "inbound", "Here are the new ones. Is this the blue it should be?", 30 * MIN, actor="owner", source="user_message",
          message_id=now, message_ids=[now], attachments=["picture-1.png", "picture-2.png"],
          pictures=s.keep((0, png(1200, 1600, blue)), (1, png(1600, 1200, moss))))
    s.say(tid, "progress", "Comparing the two with the recipe", 29 * MIN, message_id=s.id_at(29 * MIN), state="started")
    posted = s.id_at(21 * MIN)
    s.say(tid, "file", "The same glaze at four temperatures", 21 * MIN, message_id=posted, message_ids=[posted], files=[
              {"name": "at-1180.png", "size": 48_211}, {"name": "at-1200.png", "size": 51_902},
              {"name": "temperatures.csv", "size": 812}, {"name": "at-1220.png", "size": 50_377},
              {"name": "at-1240.png", "size": 49_640}],
          pictures=s.keep((0, png(1000, 700, sand)), (1, png(1000, 700, moss)), (3, png(700, 1000, blue)),
                          (4, png(1000, 700, clay))))
    s.say(tid, "result", "The left one is right: that is what 1220 degrees gives. The other one was 40 degrees too cold.",
          20 * MIN, message_id=s.id_at(20 * MIN), status="completed")


A_LOG = "09:14:02 warp 12 set\n09:14:40 tension 1.8 N\n09:15:11 thread broke at row 212\n"
A_DIFF = "--- a/pattern.txt\n+++ b/pattern.txt\n@@ -1,2 +1,2 @@\n-over two, under two\n+over two, under one\n row 213\n"
A_PAGE = "<!doctype html><title>Report</title><script>alert(1)</script><p>Row 212</p>"


def with_files(s: Stage, t: dict[str, str], inbox: Postbox) -> None:
    """One more project, with files that came out of a session. One is from
    before the bot kept copies."""
    s.project("loom", "Weaving patterns, one row at a time.")
    tid = t["files"] = s.thread("loom", "The thread breaks at row 212", 2 * DAY, turn=10 * MIN, human=40 * MIN)
    before = s.id_at(2 * DAY)
    inbox.in_discord[before, 0] = b"row,tension\n211,1.7\n212,2.6\n"
    s.say(tid, "file", "The tension of last week", 2 * DAY, message_id=before, message_ids=[before],
          files=[{"name": "tension.csv", "size": 27}])
    s.say(tid, "inbound", "Why does it break there every time?", 40 * MIN, actor="owner", source="user_message",
          message_id=s.id_at(40 * MIN), message_ids=[s.id_at(40 * MIN)])
    posted = s.id_at(12 * MIN)
    s.say(tid, "file", "The log, the change and the report", 12 * MIN, message_id=posted, message_ids=[posted],
          files=[{"name": "loom.log", "size": len(A_LOG)}, {"name": "pattern.diff", "size": len(A_DIFF)},
                 {"name": "report.html", "size": len(A_PAGE)}, {"name": "row-212.png", "size": 8_211},
                 {"name": "pattern.zip", "size": 11}],
          copies=s.keep_files((0, A_LOG.encode()), (1, A_DIFF.encode()), (2, A_PAGE.encode()), (4, b"PK\x03\x04\x00\xff\xfe\x00abc")),
          pictures=s.keep((3, png(800, 500, (120, 90, 60)))))
    s.say(tid, "result", "The tension jumps at row 212. The pattern goes over one thread too many there, and the change takes that out.",
          10 * MIN, message_id=s.id_at(10 * MIN), status="completed")


def with_older(s: Stage, t: dict[str, str], inbox: Postbox) -> None:
    """One more project, with what was said before the log was there: in one
    session that is all there is, and the other one went on after."""
    s.project("almanac", "Tides and moons for every day of the year.")

    def old(tid: str, ago: float, who: Who, text: str, *pictures: OldPicture) -> str:
        id_ = s.id_at(ago)
        inbox.old.setdefault(tid, []).append(OldMessage(id_, s.now - ago, who, text, pictures))
        return id_

    tid = t["old_only"] = s.thread("almanac", "Spring tides for a whole year", 12 * DAY, turn=8 * DAY, human=8 * DAY)
    old(tid, 12 * DAY, "bot", "**Session**\n\nCan the almanac give the spring tides for a whole year?")
    old(tid, 12 * DAY - 5, "owner", "Can the almanac give the spring tides for a whole year?")
    for n in range(1, 27):
        ago = 12 * DAY - n * 2 * HOUR
        old(tid, ago, "session", f"Fortnight {n} is worked out. The highest water comes {n % 3 + 1} days after the moon is full or new.")
        old(tid, ago - 5 * MIN, "owner", "Go on with the next one.")
    old(tid, 9 * DAY, "bot", "Implement the plan below exactly.\n\n" + "\n".join(
        f"{n}. Add the tables of fortnight {n} to the almanac." for n in range(1, 27)))
    chart = old(tid, 8.1 * DAY, "session", "All 26 are in. This is the year in one picture.", OldPicture(0, 1200, 500))
    inbox.in_discord[chart, 0] = png(1200, 500, (70, 110, 150))
    old(tid, 8 * DAY, "owner", "Good, that is what I meant.")
    old(tid, 8 * DAY - 5 * MIN, "session", "## The year is complete\n\nThe almanac has all **26 fortnights** now.\n\n" + "\n\n".join(
        f"In month {n} the water is highest two days after the full moon, and it is lowest a week later." for n in range(1, 13)))

    tid = t["old_start"] = s.thread("almanac", "A page for the phases of the moon", 6 * DAY, turn=3 * HOUR, human=4 * HOUR)
    photo = old(tid, 6 * DAY, "owner", "Can there be a page with the moon on it, like in this photo?", OldPicture(0, 800, 600))
    inbox.in_discord[photo, 0] = png(800, 600, (60, 60, 90))
    old(tid, 6 * DAY - 10 * MIN, "session", "Yes. One moon for each day, thirty to a page.")
    old(tid, 6 * DAY - 15 * MIN, "guest", "Could it show the time it rises too?")
    # In the log as well, because it was logged a moment after it was sent.
    first = old(tid, 4 * HOUR, "owner", "Then make that page now.")
    s.say(tid, "inbound", "Then make that page now.", 4 * HOUR - 2, actor="owner", source="user_message",
          message_id=first, message_ids=[first])
    done = old(tid, 3 * HOUR, "session", "The page is there, with the time the moon rises under each day.")
    s.say(tid, "result", "The page is there, with the time the moon rises under each day.", 3 * HOUR,
          message_id=done, status="completed")


def into_copy(inbox: Postbox, *tids: str) -> None:
    """Puts what was said there before the log in the real file of the bot's copy,
    as ``scripts/older_copy.py`` leaves it. Pictures stay out of it."""
    writer = older_store.Writer(older_store.path())
    try:
        writer.set_me(older_world.ME)
        for tid in tids:
            kept = []
            for m in inbox.old[tid]:
                by = {"owner": older_world.OWNER, "guest": older_world.FRIEND}.get(m.who, older_world.ME)
                ends = {"components": older_world.button(f"branch:q-{m.id}", "Branch")} if m.who == "session" else {}
                kept.append((int(m.id), older_form.stored(older_world.raw(int(m.id), by, m.text, **ends))))
            writer.keep(int(tid), kept, floor=0, done=True, top=kept[-1][0] + 1, at=kept[0][0], title="", project="")
    finally:
        writer.close()
    inbox.in_file.update(tids)


A_WHOLE_ANSWER = Path(__file__).resolve().parent.parent / "app" / "fixtures" / "texts" / "whole.md"


def with_answers(s: Stage, t: dict[str, str]) -> None:
    """One more project, with an answer that has everything an answer can have."""
    s.project("tidebook", "The yearly booklet with the tides, on paper.")
    cover = t["named"] = s.thread("tidebook", "A cover for the booklet", 3 * DAY, turn=2 * DAY, human=2 * DAY)
    s.say(cover, "result", "The cover has the lighthouse on it now.", 2 * DAY, message_id=s.id_at(2 * DAY), status="completed")
    tid = t["answer"] = s.thread("tidebook", "Print the booklet", 5 * HOUR, turn=9 * MIN, human=31 * MIN)
    asked = s.id_at(31 * MIN)
    s.say(tid, "inbound", "Can it go to the printer?", 31 * MIN, actor="owner", source="user_message", message_id=asked, message_ids=[asked])
    text = A_WHOLE_ANSWER.read_text(encoding="utf-8").replace("900000000000000301", cover)
    s.run(tid, ago=9 * MIN, id="q-7001", channel_id=tid, summary="The booklet can go to the printer on Monday.")
    s.say(tid, "result", text, 9 * MIN, message_id=s.id_at(9 * MIN), instance_id="q-7001", status="completed", origin="direct", shape="inline",
          meta={"Cost": "$0.7300", "Duration": "4m 12s"})
    s.suggest(tid, "q-7001", "Print 200 of them, on last year's paper", 9 * MIN)

    full = t["full"] = s.thread("tidebook", "Every tide of next year", 9 * HOUR, turn=2 * HOUR, human=3 * HOUR)
    s.say(full, "inbound", "Check December as well.", 3 * HOUR, actor="owner", source="user_message", message_id=s.id_at(3 * HOUR))
    s.run(full, ago=2 * HOUR, id="q-7002", channel_id=full, summary="All twelve months are checked.",
          context_tokens=158_000, context_model="claude-opus-5-6")
    s.say(full, "result", "All twelve months are checked. Two tides in December were an hour off, and are right now.", 2 * HOUR,
          message_id=s.id_at(2 * HOUR), instance_id="q-7002", status="completed", origin="direct", shape="inline")


SOME_PAGES = Path(__file__).resolve().parent.parent / "app" / "fixtures" / "pages"
DESIGNS = ["A: one big number", "B: the printed table", "C: the line of the water"]


def with_pages(s: Stage, t: dict[str, str]) -> None:
    """One more project, with a page of every kind a session may hand over: with a
    question that is open, with a picture, and from a session that gets no scripts."""
    s.project("signal-box", "Everything that is drawn for the harbor board.")

    def made(key: str, topic: str, asked: str, name: str, title: str, said: str, ago: float, *, scripts: bool = True,
             picture: bytes | None = None, labels: list[str] | None = None) -> None:
        tid = t[key] = s.thread("signal-box", topic, ago + HOUR, turn=ago, human=ago + 9 * MIN)
        s.say(tid, "inbound", asked, ago + 9 * MIN, actor="owner", source="user_message", message_id=s.id_at(ago + 9 * MIN))
        s.a_page(tid, name, (SOME_PAGES / name).read_text(encoding="utf-8"), ago + 5, title=title, scripts=scripts, picture=picture)
        run = f"q-80{len(t)}"
        buttons = [[{"label": label, "data": f"choice:{run}:{n}"}] for n, label in enumerate(labels or [])]
        s.run(tid, ago=ago, id=run, channel_id=tid, summary=said, needs_input=bool(labels))
        s.say(tid, "result", said, ago, message_id=s.id_at(ago), instance_id=run, status="completed", origin="direct",
              shape="inline", meta={}, **({"buttons": buttons} if labels else {}))
        if labels:
            s.store.put_choice_offer(tid, {"instance_id": run, "msg_id": s.id_at(ago), "labels": labels, "repo": "signal-box",
                                           "offered_at": time.time() - ago})

    made("page_designs", "The tide on the board", "Show me a few ways to draw the next tide.", "designs.html",
         "Three ways to draw the next tide",
         "These are three ways to draw it, each at the size of the board.\n\nWhich one shall I build?", 14 * MIN, labels=DESIGNS)
    made("page_chart", "Visitors of the lighthouse", "How many people came up this year?", "chart.html",
         "Visitors per month", "July was the busiest month. Tap a month in the chart for its number.", 50 * MIN,
         picture=png(1000, 625, (40, 90, 170)))
    made("page_report", "Six stations, one report", "Write down how the six stations are doing.", "report.html",
         "How the six stations are doing", "Five of the six are fine. What is wrong with the other one is in the report.",
         3 * HOUR, scripts=False)


def _conversations(s: Stage, t: dict[str, str]) -> None:
    """The log starts ten hours ago, so older threads have nothing in it."""
    s.say("", "gap", "", 9.5 * HOUR, dropped=3)
    main = t["parent"]
    s.say(main, "inbound", "The calendar is unusable on my phone. Can it work with one thumb?", 8 * HOUR,
          actor="owner", source="user_message", message_id="11")
    s.say(main, "progress", "Reading the calendar page", 8 * HOUR - 20, state="started", message_id="12")
    s.say(main, "result", (
        "Yes. The weeks have to become one column, and that takes three things:\n\n"
        "1. **Swipe** between weeks\n2. One date picker for both projects\n3. Berths that overlap get their own row\n\n"
        "```python\ndef weeks(first, last):\n    while first <= last:\n        yield first\n        first += WEEK\n```\n\n"
        "| Width | Columns |\n| --- | --- |\n| under 600 | 1 |\n| 600 and up | 7 |\n"), 7.9 * HOUR,
        message_id="12", instance_id="q-1", status="completed", origin="direct", mode="explore", shape="inline",
        result_file=str(s.folder / "results" / "q-1.md"), meta={"Duration": "1m 12s", "Turns": "4"})
    s.say(main, "inbound", "Do it, with helpers.", 2.1 * HOUR, actor="owner", source="user_message", message_id="13")
    s.say(main, "card", "Three helpers are at work.", 2 * HOUR, message_id="14", title="Helpers started",
          fields=[["Projects", "harbor, orchard"]], color="blurple", footer="")
    s.say("", "removed", "", 1.5 * HOUR, count=2)
    s.say(main, "result", "One helper failed and one asks something. I answered it, and started the failed one again.",
          20 * MIN, message_id="15", instance_id="q-9", status="completed", origin="direct", shape="inline")
    s.say(t["busy_child"], "inbound", "Move the date picker into its own part", 6 * MIN, source="spawn_dispatch", prompt=True)
    s.say(t["busy_child"], "result", "First half done: the picker is **one component** now.", 4 * MIN, message_id="21")
    s.say(t["question"], "inbound", "Which harbors do we start with?", 3 * HOUR, actor="owner", source="user_message", message_id="40")
    s.say(t["question"], "result", "Start with the three nearest ones, or with all of them?", 100 * MIN, message_id="41",
          instance_id="q-50", status="completed", origin="direct", shape="inline", buttons=[
              [{"label": "The three nearest", "data": "choice:q-50:0"}], [{"label": "All of them", "data": "choice:q-50:1"}]])
    s.check(t["question"], "q-51", 50 * MIN, "The harbor office has not answered yet.")
    s.say(t["turn"], "closed", "", 9 * HOUR)
    s.say(t["turn"], "inbound", "Wait, show me the moon first.", 8.5 * HOUR, actor="owner", source="user_message")
    s.say(t["finished"], "closed", "", 7 * HOUR)


def _live_pages(s: Stage, t: dict[str, str]) -> None:
    """Two projects that show what they put out, and one card for each way in
    which that goes wrong. Nothing has ever been done in the second one."""
    t["with_results"] = s.thread("magpie", "Sell sooner when a coin falls", 8 * DAY, turn=7 * DAY, human=7.5 * DAY)
    s.past(t["with_results"], 7 * DAY, summary="It sells at a loss of eight percent.")

    s.result("magpie", "results", 4 * MIN, 300, title="Trades on paper", scope="7 days", order=1, blocks=[
        {"kind": "stats", "stats": [{"value": "+$63.20", "label": "made in 7 days"}]},
        {"kind": "chart", "form": "bars", "prefix": "$", "decimals": 2, "points": [
            {"label": day, "value": value} for day, value in zip(
                ("Fri", "Sat", "Sun", "Mon", "Tue", "Wed", "Thu"), (12.4, -8.1, None, 41.3, -19.75, 6.05, 31.3), strict=True)]},
        {"kind": "stats", "stats": [
            {"value": "23", "label": "trades"}, {"value": "57%", "label": "won"}, {"value": "$4.10", "label": "in fees"}]},
    ])

    def looked_at(n: int, name: str, bought: bool, why: str) -> dict:
        checks = [
            ("Age", "3 days" if bought else "11 minutes", "ok" if bought else "problem"),
            ("Held by the ten largest", "14%", "ok"),
            ("Traded in an hour", f"${n * 310:,}", "ok"),
            ("Can be sold again", "Yes" if bought else "Not looked at", "ok" if bought else "off"),
        ]
        return {
            "id": f"scan-{n}", "title": name, "tag": f"No. {n}", "text": why, "value": "Bought" if bought else "Left",
            "at": int(s.now - n * 7 * MIN), "tone": "ok" if bought else "off", "detail": [
                {"kind": "status", "word": "Bought for $20" if bought else "Left alone", "tone": "ok" if bought else "off", "text": why},
                {"kind": "list", "title": "Checks", "rows": [
                    {"id": f"check-{i}", "title": title, "value": value, "tone": tone} for i, (title, value, tone) in enumerate(checks)]},
                {"kind": "text", "title": "What it was going by", "text": "Four checks have to pass before it buys. The first that fails decides."},
                {"kind": "link", "label": "Its page on the invented exchange", "url": f"https://example.com/coins/{n}"},
            ]}

    names = ("Acorn", "Biscuit", "Candle", "Dormouse", "Eiderdown", "Fiddle", "Gumboot", "Hazelnut", "Inkwell", "Jamjar", "Kettle", "Lantern")
    s.result("magpie", "scans", 40, 60, title="Coins it looked at", scope="today", order=2, blocks=[
        {"kind": "list", "total": 86, "rows": [
            looked_at(n, name, n % 5 == 2, "All four checks passed." if n % 5 == 2 else "Too new: it buys nothing younger than an hour.")
            for n, name in enumerate(names, 1)]}])
    s.result("magpie", "week", 9 * DAY, title="The test on old prices", order=3, blocks=[
        {"kind": "text", "text": "Over the prices of last spring the same rules would have lost a little."},
        {"kind": "stats", "stats": [{"value": "\u22122.3%", "label": "over 90 days", "tone": "problem"}]}])
    s.result("magpie", "newer", 2 * MIN, 300, title="Where it trades", order=4, blocks=[
        {"kind": "map", "places": 3}, {"kind": "text", "text": "A block of a kind that this app does not know is above this line."},
        {"kind": "status", "word": "Fine", "tone": "green"}])
    (s.folder / "magpie" / ".live" / "torn.json").write_text('{"v": 1, "title": "Half a fi', encoding="utf-8")

    s.result("driftwood", "server", 30, 60, title="Server", order=1, blocks=[
        {"kind": "status", "word": "Awake", "tone": "ok", "text": "Two are building.", "at": int(s.now - 2.2 * HOUR)}])
    s.result("driftwood", "players", 30, 60, title="Who is there", order=2, blocks=[
        {"kind": "list", "empty": "Nobody is there.", "total": 2, "rows": [
            {"id": "wren", "title": "Wren", "text": "In the harbor", "at": int(s.now - 2.2 * HOUR), "tone": "ok"},
            {"id": "tuck", "title": "Tuck", "text": "Under the hill", "at": int(s.now - 50 * MIN), "tone": "ok"}]},
        {"kind": "chart", "title": "The most at the same time", "form": "line", "caption": "For each day of last week.", "points": [
            {"label": day, "value": value} for day, value in zip(
                ("Thu", "Fri", "Sat", "Sun", "Mon", "Tue", "Wed"), (1, 3, 6, 5, None, 0, 2), strict=True)]}])
    s.result("driftwood", "events", 30, 60, title="What happened", order=3, blocks=[
        {"kind": "list", "rows": [
            {"id": f"event-{n}", "title": title, "at": int(s.now - ago * MIN)} for n, (title, ago) in enumerate((
                ("Tuck found an old mine", 12), ("Tuck came in", 50), ("Wren drowned", 71), ("Wren came in", 132),
                ("The server woke up", 133), ("The server went to sleep", 640), ("Pip went out", 641), ("Pip finished the bridge", 655)))]}])
    s.result("driftwood", "backup", 3 * HOUR, 300, title="Copies of the world", order=4, blocks=[
        {"kind": "stats", "stats": [{"value": "14", "label": "copies kept"}, {"value": "1.2 GB", "label": "for all of them"}]}])
