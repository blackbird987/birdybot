#!/usr/bin/env python3
"""Harness: a state file that does not read never costs the state.

Everything runs on real files in scratch folders. Pinned here
(docs/design/state-saves.md):

  * an empty, a cut-off and an unknown-value ``state.json`` each start with the
    last good copy; the bad file is kept byte for byte and the copy stays
  * the same unknown value in both files costs that one record and no more
  * a missing ``state.json`` with a copy is a loss, without one a new start
  * nothing readable, or a bad file that cannot be kept: no start, nothing changed
  * The Ark hears about it once, and only a message that landed ends the notice
  * a save is forced to disk before the rename, and the folder after it
  * the writer thread: newest wins, a backup wish survives, a failure is retried,
    ``wait=True`` is on disk on return, stopping flushes, a reload stands down
  * the backup is refreshed after direct saves too, and never from an outside edit
  * ``scripts/schedule.py`` and ``scripts/instances.py`` refuse a file they cannot read

    python scripts/test_state_recovery.py
"""

from __future__ import annotations

import _bootstrap  # noqa: F401  -- relaunches under .venv if deps are missing

import asyncio
import contextlib
import io
import json
import logging
import os
import sys
import tempfile
import threading
import time
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import instances as instances_cli  # noqa: E402
import schedule as schedule_cli  # noqa: E402

from bot import app, boot_recovery, config, fsutil  # noqa: E402
from bot.claude.types import InstanceType, Watch  # noqa: E402
from bot.engine import pending  # noqa: E402
from bot.store import state as state_mod  # noqa: E402
from bot.store.state import StateStore, StateUnreadable  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]
STATE_LOG = logging.getLogger(state_mod.__name__)
_failures: list[str] = []
_count = 0


def check(name: str, ok: bool, detail: object = "") -> None:
    global _count
    _count += 1
    print(f"{'PASS' if ok else 'FAIL'}  {name}" + ("" if ok or detail == "" else f"  ({detail})"))
    if not ok:
        _failures.append(name)


@contextlib.contextmanager
def scratch():
    with tempfile.TemporaryDirectory(prefix="state_recovery_") as d:
        yield Path(d)


@contextlib.contextmanager
def logged(level: int = logging.WARNING):
    """What the store logs, and nothing on the screen."""
    lines: list[str] = []
    handler = logging.Handler(level)
    handler.emit = lambda r: lines.append(r.getMessage())  # type: ignore[method-assign]
    STATE_LOG.addHandler(handler)
    was, STATE_LOG.propagate = STATE_LOG.propagate, False
    try:
        yield lines
    finally:
        STATE_LOG.removeHandler(handler)
        STATE_LOG.propagate = was


def open_store(tmp: Path) -> StateStore:
    return StateStore(tmp / "state.json", tmp / "results")


def files(tmp: Path) -> dict[str, tuple[bytes, int]]:
    return {p.name: (p.read_bytes(), p.stat().st_mtime_ns) for p in tmp.iterdir() if p.is_file()}


def read(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


def aside(tmp: Path, name: str = "state.json") -> list[Path]:
    return sorted(tmp.glob(f"{name}.corrupt-*"))


def good_pair(tmp: Path, copy_age: float = 600) -> None:
    """A state with its copy: two sessions, a schedule and a watch in both files."""
    store = open_store(tmp)
    store.add_repo("orchard", str(tmp))
    for prompt in ("first", "second"):
        store.create_instance(InstanceType.QUERY, prompt)
    store.create_instance(InstanceType.TASK, "a task")
    store.add_schedule("count the apples", interval_secs=3600)
    store.add_watch(Watch(id="w-001", channel_id="c1", prompt="job done", pid=1))
    store.save()
    store.save(backup=True)
    then = time.time() - copy_age
    os.utime(tmp / "state.bak", (then, then))


def edit(path: Path, change) -> None:  # noqa: ANN001
    was = path.stat()
    data = read(path)
    change(data)
    path.write_text(json.dumps(data), encoding="utf-8")
    os.utime(path, ns=(was.st_atime_ns, was.st_mtime_ns))


def unknown_status(data: dict) -> None:
    data["instances"][0]["status"] = "a_status_from_a_newer_version"


def check_goes_back_to_the_copy() -> None:
    damage = {
        "empty": lambda p: p.write_bytes(b""),
        "cut off": lambda p: p.write_bytes(p.read_bytes()[: p.stat().st_size // 2]),
        "zeroes": lambda p: p.write_bytes(b"\0" * 4096),
        "not text": lambda p: p.write_bytes(b"\xff\xfe\x80{"),
        "a list": lambda p: p.write_text("[]"),
        "an unknown value": lambda p: edit(p, unknown_status),
        "a watch that does not read": lambda p: edit(p, lambda d: d["watches"].append({"id": 3})),
        "repos of the wrong kind": lambda p: edit(p, lambda d: d.update(repos=[])),
        "only {}": lambda p: p.write_text("{}"),
    }
    for what, do in damage.items():
        with scratch() as tmp, logged() as lines:
            good_pair(tmp)
            do(tmp / "state.json")
            bad, copy = (tmp / "state.json").read_bytes(), files(tmp)["state.bak"]
            counters = {k: v for k, v in read(tmp / "state.bak").items() if k.endswith("_counter")}
            store = open_store(tmp)
            check(f"{what}: starts with the copy",
                  len(store.list_instances(all_=True)) == 3 and store.list_repos() == {"orchard": str(tmp)}
                  and len(store.list_schedules()) == 1 and len(store.list_watches()) == 1)
            check(f"{what}: the bad file is kept byte for byte",
                  [p.read_bytes() for p in aside(tmp)] == [bad])
            check(f"{what}: the copy is as it was", files(tmp)["state.bak"] == copy)
            saved = read(tmp / "state.json")
            check(f"{what}: the state is on disk again, its counters 1000 further",
                  len(saved["instances"]) == 3 and
                  {k: saved[k] for k in counters} == {k: v + 1000 for k, v in counters.items()})
            notice = store.state_notice or {}
            check(f"{what}: the notice has the age of the copy and the name of the file",
                  notice.get("what") == "unreadable" and not notice["left_out"]
                  and 590 < notice["at"] - notice["copy_at"] < 700
                  and notice["kept"] == [p.name for p in aside(tmp)], notice)
            check(f"{what}: the log says so", any("could not be used" in line for line in lines), lines)
            again = open_store(tmp)
            check(f"{what}: the next start is an ordinary one that still has the notice",
                  again.state_notice == notice and len(aside(tmp)) == 1
                  and again.create_instance(InstanceType.QUERY, "x").id == "q-1003")


def check_same_value_in_both() -> None:
    with scratch() as tmp, logged() as lines:
        good_pair(tmp)
        for name in ("state.json", "state.bak"):
            edit(tmp / name, unknown_status)
        before = files(tmp)
        store = open_store(tmp)
        left = (store.state_notice or {}).get("left_out")
        check("both have it: only that session is gone",
              [i.id for i in store.list_instances(all_=True)] == ["t-001", "q-002"]
              or sorted(i.id for i in store.list_instances(all_=True)) == ["q-002", "t-001"])
        check("both have it: the rest is there", len(store.list_schedules()) == 1
              and len(store.list_watches()) == 1 and store.list_repos() != {})
        check("both have it: the record is named", left is not None and len(left) == 1
              and (left[0]["kind"], left[0]["id"]) == ("session", "q-001"), left)
        check("both have it: and in the log, without what it said",
              any("session q-001" in line for line in lines)
              and not any("first" in line for line in lines), lines)
        check("both have it: the newest is used, and kept as it was",
              [p.read_bytes() for p in aside(tmp)] == [before["state.json"][0]])
        check("both have it: the counters stay, nothing was lost since",
              read(tmp / "state.json")["query_counter"] == 2)
    # The copy is all there is and has a bad record: it is about to be replaced by
    # the next refresh, so it is kept as well.
    with scratch() as tmp, logged():
        good_pair(tmp)
        (tmp / "state.json").write_bytes(b"")
        edit(tmp / "state.bak", unknown_status)
        copy = (tmp / "state.bak").read_bytes()
        store = open_store(tmp)
        check("a copy with a bad record is used without it", len(store.list_instances(all_=True)) == 2)
        check("and both files are kept", [p.read_bytes() for p in aside(tmp)] == [b""]
              and [p.read_bytes() for p in aside(tmp, "state.bak")] == [copy]
              and len(store.state_notice["kept"]) == 2)
        store.save(backup=True)
        check("also after the copy is refreshed",
              [p.read_bytes() for p in aside(tmp, "state.bak")] == [copy])


def check_missing() -> None:
    with scratch() as tmp, logged():
        good_pair(tmp)
        (tmp / "state.json").unlink()
        store = open_store(tmp)
        check("missing with a copy: starts with the copy", len(store.list_instances(all_=True)) == 3)
        check("missing with a copy: the notice says missing", store.state_notice["what"] == "missing"
              and store.state_notice["kept"] == [])
    with scratch() as tmp, logged() as lines:
        store = open_store(tmp)
        check("missing without a copy: a new start, nothing written", not store.list_instances(all_=True)
              and store.state_notice is None and files(tmp) == {} and not lines)
    with scratch() as tmp, logged():
        (tmp / "state.json").write_text("{}")
        check("only {} and no copy: a new start", open_store(tmp).state_notice is None)
    with scratch() as tmp, logged():
        good_pair(tmp)
        (tmp / "state.json").unlink()
        (tmp / "state.bak").rename(tmp / "state.json.bak-by-hand")
        check("a copy somebody made by hand is never used", not open_store(tmp).list_instances(all_=True))


def refused(tmp: Path) -> str:
    try:
        open_store(tmp)
    except StateUnreadable as exc:
        return str(exc)
    return ""


def check_nothing_readable() -> None:
    cases = {
        "a bad file and no copy": (b"{nope", None),
        "both bad": (b"", b"{nope"),
        "missing and a bad copy": (None, b"[]"),
        "missing and a copy the bot did not write": (None, b"{}"),
        "a bad file and a copy the bot did not write": (b"", b"{}"),
        "neither written by the bot": (b"{}", b"{}"),
        "only {} and a bad copy": (b"{}", b"{nope"),
    }
    for what, (main, copy) in cases.items():
        with scratch() as tmp, logged():
            for name, raw in (("state.json", main), ("state.bak", copy)):
                if raw is not None:
                    (tmp / name).write_bytes(raw)
            before = files(tmp)
            why = refused(tmp)
            check(f"{what}: no start, and it names both files", "state.json" in why and "state.bak" in why, why)
            check(f"{what}: nothing changed", files(tmp) == before)
    with scratch() as tmp, logged():
        good_pair(tmp)
        (tmp / "state.json").write_bytes(b"")
        before = files(tmp)
        with mock.patch.object(state_mod, "set_aside_corrupt", side_effect=OSError("read-only")):
            why = refused(tmp)
        check("a bad file that cannot be moved: no start", "kept aside" in why, why)
        check("a bad file that cannot be moved: nothing written over it", files(tmp) == before)
    with scratch() as tmp, logged():
        good_pair(tmp)
        (tmp / "state.json").write_bytes(b"")
        with mock.patch.object(StateStore, "_write_payload", return_value=False):
            store = open_store(tmp)  # as if it died before this save
        check("a crash between moving it and saving heals at the next start",
              store._dirty and len(open_store(tmp).list_instances(all_=True)) == 3)


def check_run_refuses() -> None:
    with scratch() as tmp, logged(), \
            mock.patch.multiple(config, DATA_DIR=tmp, STATE_FILE=tmp / "state.json",
                                RESULTS_DIR=tmp / "results", CLAUDE_ACCOUNTS=[]), \
            mock.patch.object(app, "setup_logging"), mock.patch.object(app, "harden_git_env"), \
            mock.patch.object(app, "_start_event_log", side_effect=AssertionError("went on")), \
            mock.patch.object(app, "log") as app_log:
        (tmp / "state.json").write_bytes(b"{nope")
        code = asyncio.run(app.run())
        check("run() ends with its own status", code == app.STATE_UNREADABLE_EXIT_CODE
              and code not in (0, app.ALREADY_RUNNING_EXIT_CODE), code)
        check("run() gives the PID lock back and changes nothing",
              list(files(tmp)) == ["state.json"] and (tmp / "state.json").read_bytes() == b"{nope")
        check("run() says it once, with no traceback",
              app_log.critical.call_count == 1 and not app_log.exception.called)


class Ark:
    """A lobby whose sends answer from a list: a message id, "" or an error."""

    def __init__(self, *answers: object, lobby: str = "9") -> None:
        self.answers, self.sent = list(answers), []
        self._lobby_channel_id, self.messenger = lobby, self

    async def send_text(self, channel_id: str, text: str) -> str:
        self.sent.append((channel_id, text))
        answer = self.answers.pop(0)
        await asyncio.sleep(0)
        if isinstance(answer, Exception):
            raise answer
        return str(answer)


def check_notice() -> None:
    with scratch() as tmp, logged():
        good_pair(tmp)
        (tmp / "state.json").write_bytes(b"")
        store = open_store(tmp)

        async def go() -> Ark:
            await boot_recovery.post_state_notice(store, None)
            await boot_recovery.post_state_notice(store, Ark(lobby=""))
            ark = Ark("", RuntimeError("no network"), "123")
            with mock.patch.object(boot_recovery, "log"):
                for left in (True, True):
                    await boot_recovery.post_state_notice(store, ark)
                    check("a send that did not land keeps the notice", bool(store.state_notice) is left
                          and bool(read(tmp / "state.json")["state_notice"]))
            # The start and the loop at the same moment.
            await asyncio.gather(*(boot_recovery.post_state_notice(store, ark) for _ in range(3)))
            return ark

        ark = asyncio.run(go())
        check("then it is sent once", len(ark.sent) == 3 and not ark.answers)
        check("and is gone, on disk too", store.state_notice is None
              and read(tmp / "state.json")["state_notice"] is None)
        text = ark.sent[-1][1]
        check("it says what happened in one line",
              "could not be used" in text and "(10 min before this start)" in text and "<t:" in text
              and aside(tmp)[0].name in text and "\n" not in text, text)
    with scratch() as tmp, logged():
        good_pair(tmp)
        (tmp / "state.json").write_bytes(b"")
        store = open_store(tmp)

        class Hangs(Ark):
            async def send_text(self, channel_id: str, text: str) -> str:
                self.sent.append((channel_id, text))
                await asyncio.sleep(60)
                return "1"

        async def hang() -> tuple[float, float, int]:
            ark, began = Hangs(), time.monotonic()
            first = asyncio.create_task(boot_recovery.post_state_notice(store, ark))
            await asyncio.sleep(0.05)
            await boot_recovery.post_state_notice(store, ark)
            second_took = time.monotonic() - began
            await first
            return second_took, time.monotonic() - began, len(ark.sent)

        with mock.patch.object(boot_recovery, "_NOTICE_SEND_SECS", 0.5), \
                mock.patch.object(boot_recovery, "log"):
            second, both, sent = asyncio.run(hang())
        check("a send that hangs holds up neither the loop that saves nor the next try",
              second < 0.4 and both < 5 and sent == 1 and bool(store.state_notice), (second, both, sent))
    base = {"at": 1_000_000.0, "copy_at": 1_000_000.0 - 3 * 86400, "kept": [], "left_out": []}
    text = boot_recovery.state_notice_text({**base, "what": "missing"})
    check("wording: missing, days old", "was missing" in text and "3 days" in text
          and "kept" not in text, text)
    many = [{"kind": "session", "id": f"q-{n}", "why": "x"} for n in range(14)]
    text = boot_recovery.state_notice_text(
        {**base, "what": "records", "copy_at": None, "kept": ["a.corrupt-1"], "left_out": many})
    check("wording: records left out, not a wall of them",
          "session q-9 and 4 more" in text and "went back" not in text and "`a.corrupt-1`" in text, text)


def check_fsync_order() -> None:
    calls: list[str] = []
    real = {name: getattr(os, name) for name in ("fsync", "replace", "link")}

    def fsync(fd: int) -> None:
        calls.append("folder" if os.path.isdir(f"/proc/self/fd/{fd}") else "file")
        real["fsync"](fd)

    def record(name: str):  # noqa: ANN202
        def call(src, dst, *a):  # noqa: ANN001, ANN002, ANN202
            calls.append(f"{name} {Path(dst).name}")
            return real[name](src, dst, *a)
        return call

    with scratch() as tmp:
        store = open_store(tmp)
        store.save()
        with mock.patch.object(os, "fsync", fsync), mock.patch.object(os, "replace", record("replace")), \
                mock.patch.object(os, "link", record("link")):
            store.save()
            check("a save: file, rename, folder", calls == ["file", "replace state.json", "folder"], calls)
            calls.clear()
            store.save(backup=True)
            check("a save with a backup: the new file is safe before anything moves",
                  calls == ["file", "link state.bak.tmp", "replace state.bak", "replace state.json", "folder"],
                  calls)
            calls.clear()
            fsutil.atomic_write_text(tmp / "x.json", "{}")
            check("the shared helper does the same", calls == ["file", "replace x.json", "folder"], calls)
        with mock.patch.object(os, "fsync", side_effect=OSError("disk")):
            before = (tmp / "x.json").read_text()
            try:
                fsutil.atomic_write_text(tmp / "x.json", "new")
                raised = False
            except OSError:
                raised = True
        check("a file that cannot be forced to disk never takes the name", raised
              and (tmp / "x.json").read_text() == before and not list(tmp.glob("*.tmp")))
        fsutil.fsync_dir(tmp / "not there")
        check("a folder that cannot be opened is no error", True)


class Gate:
    """Holds the writer inside a write until it is let go, and counts the writes."""

    def __init__(self, store: StateStore) -> None:
        self.inside, self.go = threading.Event(), threading.Event()
        self.modes: list[tuple[str, bool]] = []
        self.fail = 0
        self._real = store._write_payload
        store._write_payload = self  # type: ignore[method-assign, assignment]

    def __call__(self, payload: str, backup: bool) -> bool:
        self.modes.append((json.loads(payload)["mode"], backup))
        self.inside.set()
        self.go.wait(10)
        if self.fail:
            self.fail -= 1
            if self.fail % 2:
                raise RuntimeError("an error nobody thought of")
            return False
        return self._real(payload, backup)


def settle(store: StateStore) -> None:
    end = time.monotonic() + 10
    while (store._waiting is not None or store._number != store._written) and time.monotonic() < end:
        time.sleep(0.002)


def check_writer() -> None:
    with scratch() as tmp, logged():
        f = tmp / "state.json"
        store = open_store(tmp)
        store.save()
        gate = Gate(store)
        store.start_writer()
        store.start_writer()
        check("one thread, however often it is started",
              sum(t.name == "state-writer" for t in threading.enumerate()) == 1)
        try:
            store._mode = "one"
            began = time.monotonic()
            store.save()
            check("a save does not wait for the disk", time.monotonic() - began < 1)
            gate.inside.wait(10)
            edit(f, lambda d: d.update(mode="outside"))
            os.utime(f, (time.time() + 5,) * 2)
            check("a reload stands down while a write is on its way",
                  store.reload_if_changed() is False and store._mode == "one")
            store._mode = "two"
            store.save(backup=True)
            for n in range(20):
                store._mode = f"later {n}"
                store.save()
            gate.go.set()
            settle(store)
            check("only the newest of those that wait is written, with the backup one asked for",
                  gate.modes == [("one", False), ("later 19", True)], gate.modes)
            check("and it is the one on disk", read(f)["mode"] == "later 19")

            store._mode = "waited"
            store.save(wait=True)
            check("wait=True is on disk on return", read(f)["mode"] == "waited")
            for n in range(30):
                store._mode = f"mixed {n}"
                store.save(wait=n % 7 == 0)
                if n % 7 == 0 and read(f)["mode"] != f"mixed {n}":
                    check("wait=True among others is on disk on return", False, n)
            settle(store)
            check("the last save wins over any mix", read(f)["mode"] == "mixed 29")

            for how in ("a failed write", "an unexpected error"):
                gate.fail = 1 if how.startswith("an") else 2
                store._mode = how
                store.save()
                end = time.monotonic() + 10
                while not store._dirty and time.monotonic() < end:
                    time.sleep(0.002)
                gate.fail = 0
                check(f"{how} marks the store dirty and keeps the old file",
                      store._dirty and read(f)["mode"] != how)
                store.save_if_dirty()
                settle(store)
                check(f"after {how} the next tick saves it", read(f)["mode"] == how and not store._dirty)

            store._mode = "last"
            store.save()
            check("stopping writes what waits", store.stop_writer(10) and read(f)["mode"] == "last")
            check("and ends the thread",
                  not any(t.name == "state-writer" for t in threading.enumerate()))
            store._mode = "after"
            store.save()
            check("a save after that is on disk at once", read(f)["mode"] == "after")
            check("stopping twice is no error", store.stop_writer(1))
        finally:
            gate.go.set()
            store.stop_writer(10)

    with scratch() as tmp, logged() as lines:
        store = open_store(tmp)
        gate = Gate(store)
        store.start_writer()
        store.save()
        gate.inside.wait(10)
        began = time.monotonic()
        check("a stuck disk: stopping gives up", store.stop_writer(0.1) is False)
        store.save(wait=True)
        check("a stuck disk: nothing waits for it again", time.monotonic() - began < 2 and store._dirty
              and any("not saved" in line for line in lines), lines)
        gate.go.set()
        end = time.monotonic() + 10
        while any(t.name == "state-writer" for t in threading.enumerate()) and time.monotonic() < end:
            time.sleep(0.01)


def check_order_under_load() -> None:
    """The file on disk only ever moves forward, whoever writes it."""
    with scratch() as tmp:
        store = open_store(tmp)
        store.start_writer()
        written: list[int] = []
        real = store._write_payload

        def spy(payload: str, backup: bool) -> bool:
            written.append(json.loads(payload)["query_counter"])
            return real(payload, backup)

        store._write_payload = spy  # type: ignore[method-assign]
        for n in range(1, 301):
            store._query_counter = n
            store.save(backup=n % 50 == 0, wait=n % 25 == 0)
        store.stop_writer(10)
        check("many saves: written in order, the last one last",
              written == sorted(set(written)) and written[-1] == 300, written)
        check("many saves: the file reads and nothing is left over",
              read(tmp / "state.json")["query_counter"] == 300 and not list(tmp.glob("*.tmp")))


def check_backup() -> None:
    with scratch() as tmp, logged() as lines:
        f, bak = tmp / "state.json", tmp / "state.bak"
        store = open_store(tmp)
        store._mode = "one"
        store.save()
        store._mode = "two"
        store.save()
        check("direct saves leave the store clean and no backup", not store._dirty and not bak.exists())
        store.save_if_dirty()
        check("a tick without a backup has nothing to do", not bak.exists())
        store.save_if_dirty(backup=True)
        check("the 60 second tick refreshes the backup all the same", read(bak)["mode"] == "two")
        stamp = f.stat().st_mtime_ns
        store.save_if_dirty(backup=True)
        check("and with nothing saved since it does nothing", f.stat().st_mtime_ns == stamp)

        store._mode = "three"
        store.save()
        f.write_text('{"half', encoding="utf-8")
        os.utime(f, (time.time() + 5,) * 2)
        check("a refused outside edit is not loaded", store.reload_if_changed() is False)
        store.save_if_dirty(backup=True)
        check("and does not become the backup", read(bak)["mode"] == "two" and read(f)["mode"] == "three")
        store.save_if_dirty(backup=True)
        check("the next refresh catches up", read(bak)["mode"] == "three")

        f.write_text('{"again', encoding="utf-8")
        store.save(backup=True)
        check("an outside edit nobody looked at does not either",
              read(bak)["mode"] == "three" and any("changed by something else" in line for line in lines), lines)

        edit(f, lambda d: d.update(mode="by a script"))
        os.utime(f, (time.time() + 5,) * 2)
        check("an edit that was taken in may", store.reload_if_changed() is True
              and store._mode == "by a script")
        store.save(backup=True)
        check("become the backup", read(bak)["mode"] == "by a script")
        check("no temp file is left", not list(tmp.glob("*.tmp")))


def exits(call) -> str | None:  # noqa: ANN001
    try:
        with contextlib.redirect_stdout(io.StringIO()):
            call()
    except SystemExit as exc:
        return str(exc.code)
    return None


def check_scripts() -> None:
    def add() -> None:
        with mock.patch.object(sys, "argv", ["schedule.py", "add", "--every", "24h", "count the apples"]):
            schedule_cli.main()

    bad = {"missing": None, "cut off": b'{"instances": [', "empty": b"", "a list": b"[]"}
    for what, raw in bad.items():
        with scratch() as tmp, mock.patch.object(schedule_cli, "STATE_FILE", tmp / "state.json"), \
                mock.patch.object(instances_cli, "STATE_FILE", tmp / "state.json"):
            if raw is not None:
                (tmp / "state.json").write_bytes(raw)
            before = files(tmp)
            said = exits(add)
            check(f"schedule.py, {what}: refuses in one line and writes nothing",
                  bool(said) and "\n" not in (said or "") and "Nothing was changed" in (said or "")
                  and files(tmp) == before, said)
            said = exits(instances_cli.Registry)
            check(f"instances.py, {what}: one line, no traceback", bool(said) and "\n" not in (said or ""), said)

    with scratch() as tmp, mock.patch.object(schedule_cli, "STATE_FILE", tmp / "state.json"):
        good_pair(tmp)
        there: list[bool] = []
        real = os.replace

        def replace(src, dst):  # noqa: ANN001, ANN202
            there.append((tmp / "state.json").exists())
            real(src, dst)

        with mock.patch.object(os, "replace", replace), \
                mock.patch.object(Path, "unlink", side_effect=AssertionError("removed a file")):
            exits(add)
        check("schedule.py: state.json is there until it is replaced", there == [True], there)
        check("schedule.py: the schedule is added and the rest stays",
              len(read(tmp / "state.json")["schedules"]) == 2 and len(read(tmp / "state.json")["instances"]) == 3)


def check_waiting_messages() -> None:
    for raw in (b'{"not": "a list"}', b"{nope"):
        with scratch() as tmp, mock.patch.object(config, "PENDING_PROMPTS_FILE", tmp / "pending.json"), \
                mock.patch.object(pending, "log"):
            (tmp / "pending.json").write_bytes(raw)
            got = pending.load_from_disk()
            check("waiting messages that are no list are kept aside", got == []
                  and [p.read_bytes() for p in aside(tmp, "pending.json")] == [raw])


def check_who_waits() -> None:
    """The callers that go on to something that cannot be taken back."""
    with scratch() as tmp:
        store = open_store(tmp)
        store.start_writer()
        gate = Gate(store)
        gate.go.set()
        try:
            f = tmp / "state.json"
            run = store.create_instance(InstanceType.QUERY, "x")
            store.update_instance(run, wait=True)
            check("update_instance(wait=True) is on disk", run.id in f.read_text())
            store.peer_put_received({"id": "pq-1", "status": "running"}, wait=True)
            check("peer_put_received(wait=True) is on disk", "pq-1" in f.read_text())
        finally:
            store.stop_writer(10)
    src = {name: (ROOT / name).read_text(encoding="utf-8") for name in (
        "bot/app.py", "bot/engine/cut_off.py", "bot/engine/limit_wait.py", "bot/engine/query.py",
        "bot/engine/peer_questions.py", "bot/discord/orchestrator.py", "bot/claude/runner/core.py")}
    want = {"bot/app.py": 3, "bot/engine/cut_off.py": 2, "bot/engine/limit_wait.py": 1,
            "bot/engine/query.py": 1, "bot/engine/peer_questions.py": 1,
            "bot/discord/orchestrator.py": 2, "bot/claude/runner/core.py": 1}
    got = {name: text.count("wait=True)") + text.count("wait=ctx.source not in HUMAN_SOURCES)")
           for name, text in src.items()}
    check("the callers named in the design note wait", got == want, got)
    run_src = src["bot/app.py"]
    check("the thread starts before Discord, stops before it closes, and before the PID lock goes",
          run_src.index("ended = cut_off.plan(store)") < run_src.index("store.start_writer()")
          < run_src.index("await _start_discord(store") < run_src.index("store.stop_writer, 10.0")
          < run_src.index("await discord_bot.close()") < run_src.index('log.info("Shutdown complete")'))
    others = [str(p.relative_to(ROOT)) for p in (ROOT / "bot").rglob("*.py")
              if ".start_writer()" in p.read_text(encoding="utf-8")]
    check("only bot/app.py starts it", others == ["bot/app.py"], others)


def main() -> int:
    for part in (
        check_goes_back_to_the_copy, check_same_value_in_both, check_missing,
        check_nothing_readable, check_run_refuses, check_notice, check_fsync_order,
        check_writer, check_order_under_load, check_backup, check_scripts,
        check_waiting_messages, check_who_waits,
    ):
        print(f"\n{part.__name__[6:].replace('_', ' ')}")
        part()
    print()
    if _failures:
        print(f"FAIL: {len(_failures)} of {_count} checks failed")
        for name in _failures:
            print(f"  - {name}")
        return 1
    print(f"PASS: all {_count} checks passed")
    return 0


if __name__ == "__main__":
    sys.exit(main())
