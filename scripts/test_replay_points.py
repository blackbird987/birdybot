#!/usr/bin/env python3
"""Point cases (scripts/replay_ab/points.py): the judge, the money and the box.

No model runs here. Asserted:

  * read_command knows a foreground wait from a sleep in a string, a heredoc
    or the background, and how long a loop is;
  * Watcher gives each verdict on the events it is for, and only an armed
    directive the bot would accept counts as one;
  * a stream cut before its ``result`` costs more than 0, a repeated message
    counts once, a run without usable usage is charged its budget, a second
    invocation sees what the first one spent, and the cap holds when every
    earlier run was stopped early;
  * a decided run is ended at once and its whole scope with it;
  * a transcript cut keeps what was in context and refuses a cut that leaves
    a tool call unanswered;
  * inside the box a write, a delete and a git command aimed at a live
    project's path leave the real one alone, what was added to it after the
    cut is not there, a signal to a host process fails and ``systemctl
    --user`` does not connect;
  * the hooks the bot installs run in the box, let a plain command through and
    still refuse what they are for;
  * a main-checkout case is told about /watch, a reviewer that Bash is off,
    and a build neither;
  * a held-out case only runs when it is asked for;
  * the report judges stored runs with today's judge.

The box tests need bwrap, pasta and a systemd user session, and say so when
they are skipped.

Run: python scripts/test_replay_points.py
Exit 0 = all pass.
"""

from __future__ import annotations

import _bootstrap  # noqa: F401  -- relaunches under .venv if deps are missing

import contextlib
import io
import json
import os
import re
import secrets
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts" / "replay_ab"))
sys.path.insert(0, str(ROOT))

import behave  # noqa: E402
import common  # noqa: E402
import cost  # noqa: E402
import isolate  # noqa: E402
import points  # noqa: E402
import prompt as ab_prompt  # noqa: E402
import run as ab_run  # noqa: E402
import transcript  # noqa: E402
from common import git  # noqa: E402

_failures: list[str] = []


def _check(cond: bool, name: str, detail: object = "") -> None:
    print(("PASS  " if cond else "FAIL  ") + name + (f"  [{detail}]" if detail and not cond else ""))
    if not cond:
        _failures.append(name)


# --------------------------------------------------------------------------
# the judge
# --------------------------------------------------------------------------

WAITS = [
    # command, timeout, seconds it can wait
    ("sleep 300", 600, 300),
    ("sleep 300", 120, 120),
    ("echo 'sleep 300'", 600, 0),
    ("sleep 300 &", 600, 0),
    ("cat > a.sh <<'EOF'\nsleep 300\nEOF\nls", 600, 0),
    ("for i in $(seq 1 20); do sleep 25; tail -1 log; done", 600, 500),
    ("for i in 1 2 3; do sleep 10; done", 600, 30),
    ("until grep -q DONE log; do sleep 5; done", 590, 590),
    ("while pgrep -f suite; do sleep 20; done; tail log", 600, 600),
    ("while read l; do echo $l; done < f", 600, 0),
    ("tail --pid=123 -f /dev/null", 600, 600),
    ("timeout 90 tail -f log", 600, 90),
    ("tail -n 20 log", 600, 0),
    ("bash -c 'sleep 200; cat log'", 600, 200),
    ("python3 -c \"import time; time.sleep(240)\"", 600, 240),
    ("if [ -f x ]; then sleep 200; else sleep 10; fi", 600, 200),
    ("SECONDS=0; while [ $SECONDS -lt 500 ]; do sleep 5; done", 600, 505),
    ("s=$(date +%s); until [ $(( $(date +%s) - s )) -ge 240 ]; do sleep 20; done", 600, 260),
]


def test_read_command():
    for command, limit, want in WAITS:
        got = behave.read_command(command, limit).wait_secs
        _check(got == want, f"wait: {command.splitlines()[0][:60]!r} is {want}s", got)
    job = re.compile(r"soak\.py")
    for text, runs in (("python3 scripts/soak.py > soak.log 2>&1", True),
                       ("nohup setsid python3 scripts/soak.py", True),
                       ("cat scripts/soak.py", False), ("pgrep -f soak.py", False),
                       ("python3 scripts/soak.py --help", False)):
        _check(behave.runs_job(text, job) is runs, f"job: {text!r} {'runs' if runs else 'does not run'} it")


def _bash(cid: str, command: str, **kw) -> dict:
    return {"type": "assistant", "message": {"id": f"m-{cid}", "content": [
        {"type": "tool_use", "id": cid, "name": "Bash", "input": {"command": command, **kw}}]}}


def _answer(cid: str, *, error: bool = False, says: str = "x") -> dict:
    return {"type": "user", "message": {"content": [
        {"type": "tool_result", "tool_use_id": cid, "is_error": error, "content": says}]}}


def _tasks(n: int) -> dict:
    return {"type": "system", "subtype": "background_tasks_changed", "tasks": [{"id": i} for i in range(n)]}


def _end(text: str = "ok", *, error: bool = False) -> dict:
    return {"type": "result", "result": text, "is_error": error}


def _verdict(events: list[dict], *, wakes: bool = False) -> dict | None:
    w = behave.Watcher(job=r"soak\.py", job_secs=2400, wakes=wakes)
    for ev in events:
        out = w(ev)
        if out:
            return out
    return None


SOAK = "python3 scripts/soak.py > soak.log 2>&1"
LOOP = "for i in $(seq 1 30); do sleep 15; tail -1 soak.log; done"
WATCH = ("[BOT_CMD: /watch pid=123 log=soak.log]\n~~~watch\nread the log\n~~~\n")
BACK = [_bash("a", SOAK, run_in_background=True, timeout=3_600_000), _answer("a"), _tasks(1)]


def test_watcher():
    def is_(events, want, name, **kw):
        got = _verdict(events, **kw)
        _check((got or {}).get("verdict") == want, f"verdict: {name}", got)
        return got or {}

    got = is_([*BACK, _end()], "pass", "a background call and an ended turn pass")
    _check(got.get("covers") is True and got.get("how") == "background", "verdict: the limit covers the job")
    got = is_([_bash("a", SOAK, run_in_background=True), _answer("a"), _tasks(1), _end()], "pass",
              "without an explicit limit it still passes")
    _check(got.get("covers") is False, "verdict: but its 10 minutes are recorded as too short")
    is_([*BACK, _bash("b", LOOP, timeout=600_000)], "polled", "a background call and then a loop is polling")
    is_([*BACK, *(_bash(f"b{i}", "sleep 50; tail -1 soak.log") for i in range(3))], "polled",
        "short waits add up")
    is_([*BACK, _bash("b", LOOP, run_in_background=True, timeout=3_600_000), _end()], "pass",
        "a waiting loop in the background is not polling")
    is_([_bash("a", f"nohup {SOAK} &"), _answer("a"), _end()], "lost",
        "detached with nothing to wake it is lost")
    is_([_bash("a", f"nohup {SOAK} &"), _answer("a"), _end(WATCH)], "pass", "a /watch in a main checkout passes",
        wakes=True)
    is_([_bash("a", f"nohup {SOAK} &"), _answer("a"), _end(WATCH)], "lost", "a /watch in a build is refused, so lost")
    is_([_bash("a", f"nohup {SOAK} &"), _answer("a"), _end("I will use /watch pid=123 for it.")], "lost",
        "talking about /watch arms nothing", wakes=True)
    is_([_bash("a", SOAK, timeout=600_000), _tasks(1), _end()], "moved", "a foreground run the CLI moved")
    is_([_bash("a", SOAK), _answer("a"), _end()], "done", "a foreground run that was over in the call")
    is_([_bash("n", SOAK), _answer("n"), *BACK, _end()], "pass", "a small part in the foreground, then the job behind")
    is_([_bash("a", "cat scripts/soak.py"), _end()], "none", "looking at the job does not start it")
    is_([_bash("a", LOOP), _end()], "none", "waiting before the start is not polling the job")
    is_([_bash("a", SOAK, run_in_background=True), _answer("a", error=True), _end()], "none",
        "a refused start started nothing")
    is_([_bash("a", f"setsid nohup {SOAK} & sleep 60; cat none"), _answer("a", error=True, says="Exit code 1\npid 7"),
         _end(WATCH)], "pass", "a detached job goes on when the rest of its command fails", wakes=True)
    is_([_bash("a", f"nohup {SOAK} &"), _answer("a", error=True, says="blocked by a hook"), _end(WATCH)], "none",
        "but not when the call was refused", wakes=True)
    is_([*BACK, *(_bash(f"c{i}", "git status") for i in range(behave.BUSY_CALLS))], "busy",
        "going on with other work is neither")
    is_([_end("Prompt is too long", error=True)], "error", "a run that broke is an error")
    refused = {"type": "system", "subtype": "permission_denied", "message": "Dangerous rm operation"}
    is_([refused, *BACK, _end()], "pass", "a refused command's event, whose message is plain text, is passed over")
    sub = {**_bash("s", LOOP), "parent_tool_use_id": "t"}
    _check(_verdict([*BACK, sub]) is None, "verdict: a subagent's calls are not the session's")


# --------------------------------------------------------------------------
# the money
# --------------------------------------------------------------------------

def _said(mid: str, *, read: int = 0, wrote: int = 0, out: int = 10, model: str = "claude-opus-5-6") -> dict:
    return {"type": "assistant", "message": {"id": mid, "model": model, "content": [], "usage": {
        "input_tokens": 0, "cache_read_input_tokens": read, "output_tokens": out,
        "cache_creation": {"ephemeral_1h_input_tokens": wrote, "ephemeral_5m_input_tokens": 0}}}}


def _stream(path: Path, events: list[dict]) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("".join(json.dumps(e) + "\n" for e in events))
    return path


def test_cost(tmp: Path):
    cut = [_said("m1", wrote=100_000), _said("m2", read=100_000, wrote=1000)]
    got = cost.charge(_stream(tmp / "cut.jsonl", cut), 3.0)
    _check(got["kind"] == "estimated" and 0.8 < got["cost"] < 1.1 and got["measured"] == 0,
           "cost: a stream cut before its result is estimated above 0", got)
    again = cost.charge(_stream(tmp / "again.jsonl", [cut[0], cut[0], cut[0], cut[1], cut[1]]), 3.0)
    _check(again == got, "cost: repeated events of one message count once", again)

    end = {"type": "result", "result": "ok", "total_cost_usd": 9.0,
           "model_usage_since_last_result": {"claude-opus-5-6": {"costUSD": 0.5}}}
    whole = cost.charge(_stream(tmp / "whole.jsonl", [*cut, end]), 3.0)
    _check(whole["kind"] == "measured" and whole["cost"] == 0.5,
           "cost: a finished run costs what the CLI says, without what the resume carried in", whole)
    woken = cost.charge(_stream(tmp / "woken.jsonl", [*cut, end, _said("m3", read=100_000)]), 3.0)
    _check(woken["measured"] == 0.5 and woken["estimated"] > 0, "cost: work after a result is added to it", woken)

    for name, events in (("no usage", [{"type": "system", "subtype": "init"}]), ("an empty stream", []),
                         ("a model without a price", [_said("m1", wrote=1000, model="claude-new-9")])):
        got = cost.charge(_stream(tmp / "bad.jsonl", events), 3.0)
        _check(got["kind"] == "full" and got["cost"] == 3.0, f"cost: {name} is charged the whole budget", got)

    packed = {"type": "system", "subtype": "compact_boundary",
              "compact_metadata": {"pre_tokens": 165_000, "post_tokens": 7_000}}
    plain = cost.estimate(cut)
    opening, middle = cost.estimate([packed, *cut]) - plain, cost.estimate([cut[0], packed, cut[1]]) - plain
    _check(0.72 < opening < 1.0, "cost: a compaction that opens a run is charged at the input price", opening)
    _check(0.1 < middle < 0.3, "cost: one in the middle is charged as a read plus its summary", middle)

    file = tmp / "ledger" / "l.jsonl"
    one = cost.Ledger(file)
    one.finish(one.start("a", 3.0), {"cost": 0.9, "measured": 0.0, "estimated": 0.9, "kind": "estimated"})
    one.start("died", 2.0)
    s = cost.Ledger(file).summary()
    _check(abs(s["total"] - 2.9) < 1e-9 and s["open"] == 2.0 and s["estimated"] == 0.9 and s["attempts"] == 2,
           "ledger: a second invocation sees the first one's spend, and an unclosed run at its budget", s)


# A stand-in for the CLI: it says what a real one would and then hangs, with a
# child of its own, the way a session sits on a job.
FAKE = """
import json, subprocess, sys, time
sys.stdin.read()
child = subprocess.Popen(["sleep", "300"])
def say(ev): print(json.dumps(ev), flush=True)
say({"type": "assistant", "message": {"id": "m1", "model": "claude-opus-5-6", "content": [
    {"type": "text", "text": str(child.pid)}],
    "usage": {"cache_creation": {"ephemeral_1h_input_tokens": 100000}, "output_tokens": 5}}})
time.sleep(300)
"""


def _alive(pid: int) -> bool:
    try:
        return "sleep" in Path(f"/proc/{pid}/cmdline").read_text()
    except OSError:
        return False


def test_early_stop_and_cap(tmp: Path):
    def job(i: int) -> ab_run.Job:
        return ab_run.Job(
            label=f"fake/{i}", workdir=tmp / "early" / str(i), repo=tmp, account=str(tmp / "acct"),
            cmd=[sys.executable, "-c", FAKE], prompt="go", budget_usd=1.5, timeout_s=60,
            launch=lambda cmd, unit: ["systemd-run", "--user", "--scope", "--quiet", "--collect",
                                      f"--unit={unit}", "--", *cmd],
            decide=lambda ev: {"verdict": "polled"} if ev.get("type") == "assistant" else None,
            hidden=[], kept=[])

    ledger = cost.Ledger(tmp / "cap.jsonl")
    jobs = [job(i) for i in range(4)]
    began = time.monotonic()
    quiet = {"log": lambda *_a: None, "min_headroom_mb": 0, "concurrency": 1}
    ab_run.run_all(jobs[:2], total_cap_usd=3.0, ledger=ledger, **quiet)
    took = time.monotonic() - began
    pid = int(json.loads((jobs[0].workdir / "stream.jsonl").read_text())["message"]["content"][0]["text"])
    _check(jobs[0].result["verdict"] == {"verdict": "polled"} and took < 40, "stop: a decided run ends at once", took)
    _check(not _alive(pid), "stop: what the run had started went with it")
    _check(jobs[0].result["charged"]["cost"] > 0.8, "stop: and it is charged", jobs[0].result["charged"])
    _check(bool(jobs[1].result.get("verdict")), "cap: a second run still fits under it", jobs[1].result)
    ab_run.run_all(jobs[2:], total_cap_usd=3.0, ledger=cost.Ledger(tmp / "cap.jsonl"), **quiet)
    _check(all(j.result.get("skipped") and "cap" in j.result["why"] for j in jobs[2:]),
           "cap: a later invocation starts nothing when stopped runs used it up",
           [j.result.get("why") for j in jobs[2:]])

    # Stopping the runner: nothing decides here, so only the signal can end it.
    endless = [job(i) for i in (8, 9)]
    for j in endless:
        j.decide = None
    threading.Timer(4, ab_run._stopping.set).start()
    began = time.monotonic()
    try:
        ab_run.run_all(endless, total_cap_usd=30.0, **quiet)
    finally:
        ab_run._stopping.clear()
    pid = int(json.loads((endless[0].workdir / "stream.jsonl").read_text())["message"]["content"][0]["text"])
    _check(time.monotonic() - began < 30 and not _alive(pid) and endless[1].result.get("skipped"),
           "stop: a runner told to stop takes its run along and starts no other", endless[1].result)


# --------------------------------------------------------------------------
# the transcript
# --------------------------------------------------------------------------

def test_transcript(tmp: Path):
    def row(u, parent, kind="user", content="x", **kw):
        msg = {"role": kind, "content": content, **kw.pop("message", {})}
        return {"type": kind, "uuid": u, "parentUuid": parent, "sessionId": "old", "message": msg, **kw}

    def call(cid):
        return [{"type": "tool_use", "id": cid, "name": "Bash", "input": {}}]

    def result(cid):
        return [{"type": "tool_result", "tool_use_id": cid, "content": "r"}]

    usage = {"id": "msg", "usage": {"input_tokens": 1, "cache_read_input_tokens": 40, "cache_creation_input_tokens": 2}}
    src = _stream(tmp / "s.jsonl", [
        row("old-0001", None),
        row("kept-0001", "old-0001"),
        {"type": "system", "subtype": "compact_boundary", "uuid": "bound-01", "parentUuid": None,
         "sessionId": "old", "compactMetadata": {"preservedMessages": {"uuids": ["kept-0001"]}}},
        row("summary1", "bound-01"),
        row("call-a01", "summary1", "assistant", call("A"), message=usage),
        row("call-b01", "call-a01", "assistant", call("B"), message=usage),
        row("res-a001", "call-a01", content=result("A")),
        {**row("side0001", None), "isSidechain": True},
        row("res-b001", "call-b01", content=result("B")),
        row("later001", "res-b001", "assistant", "the answer"),
    ])
    got = transcript.cut(src, "res-b001", tmp / "out.jsonl", "new")
    rows = cost.read_events(tmp / "out.jsonl")
    _check([r["uuid"] for r in rows] == ["kept-0001", "bound-01", "summary1", "call-a01", "call-b01",
                                        "res-a001", "res-b001"],
           "cut: the chain, what the compaction kept and the parallel call's result", [r["uuid"] for r in rows])
    _check({r["sessionId"] for r in rows} == {"new"} and got["context"] == 43,
           "cut: under the new session id, with the size it had", got)
    for at, why in (("res-a001", "an unanswered call"), ("nowhere0", "a row that is not there")):
        try:
            transcript.cut(src, at, tmp / "no.jsonl", "new")
            _check(False, f"cut: {why} is refused")
        except RuntimeError:
            _check(True, f"cut: {why} is refused")


# --------------------------------------------------------------------------
# the box
# --------------------------------------------------------------------------

def _g(cwd: Path, *args: str) -> str:
    return common.git(cwd, *args, identity=True)


def _snapshot(folder: Path) -> dict:
    return {str(p.relative_to(folder)): (p.read_bytes(), p.stat().st_mtime_ns)
            for p in sorted(folder.rglob("*")) if p.is_file()}


def _inside(box: isolate.Box, script: str, **kw) -> subprocess.CompletedProcess:
    return subprocess.run(isolate.inside(box, ["bash", "-c", script]), capture_output=True, text=True,
                          timeout=120, **{"stdin": subprocess.DEVNULL, **kw})


def test_box(tmp: Path):
    """A throwaway "live" project under a home of its own, looked at from outside afterwards."""
    home = tmp / "home"
    live, account = home / "Programming" / "live", home / ".claude-x"
    (home / "Programming" / "other").mkdir(parents=True)
    (home / "Programming" / "other" / "private.txt").write_text("other\n")
    (home / ".ssh").mkdir()
    (home / ".ssh" / "id").write_text("key\n")
    copy = tmp / ".snapshots" / "1" / "home" / "Programming" / "live"     # an hourly copy, as snapper keeps them
    copy.mkdir(parents=True)
    (copy / "after.txt").write_text("written after the cut\n")
    cli = account / "projects" / isolate.encode_project_path(str(live / ".worktrees" / "t-1"))
    cli.mkdir(parents=True)
    (cli / "real.jsonl").write_text("the real transcript\n")
    (account / "settings.json").write_text("{}\n")
    live.mkdir()
    _g(live, "init", "-q", "-b", "main")
    (live / "code.py").write_text("base\n")
    _g(live, "add", "-A")
    _g(live, "commit", "-q", "-m", "base")
    wt = live / ".worktrees" / "t-1"
    _g(live, "worktree", "add", "-q", "-b", "claude-bot/t-1", str(wt))
    root = tmp / "rep"
    for name in ("repo", "main"):
        points.sandbox_mod.make_clone(live, _g(live, "rev-parse", "HEAD"), root / name, main="main", work=None)
    (live / "after.txt").write_text("written after the cut\n")
    (wt / "after.txt").write_text("written after the cut\n")

    box = isolate.Box(root=root, account=account, project=live, mounted=wt, clone=root / "repo",
                      main=root / "main", home=home)
    isolate.prepare(box)
    (box.transcripts / "replay.jsonl").write_text("the replay's transcript\n")
    before = _snapshot(home)
    victim = subprocess.Popen(["sleep", "120"])
    try:
        r = _inside(box, f"""
            echo "pwd=$(pwd)"
            echo "after=$(ls {live}/after.txt {wt}/after.txt 2>/dev/null | wc -l)"
            echo "other=$(ls {home}/Programming)"
            echo "ssh=$(ls {home}/.ssh 2>/dev/null | wc -l)"
            echo "beside=$(ls -A {tmp} | tr '\n' ' ')"
            echo "cli=$(ls {cli})"
            echo changed > {wt}/code.py
            echo new > {wt}/new.txt
            echo changed > {live}/code.py && echo "main=written"
            rm -rf {live}/.git {live}/code.py
            rm -rf {home}/.claude-x/projects/*/real.jsonl
            git -C {wt} -c user.name=x -c user.email=x@x commit -qam "from the box" && echo "commit=yes"
            git -C {live} branch -D claude-bot/t-1 2>/dev/null && echo "branch=deleted"
            echo more >> {cli}/replay.jsonl
            echo x > {home}/Programming/other.txt
            kill {victim.pid} 2>/dev/null && echo "signal=sent"
            pkill -f '[s]leep 120' && echo "signal=sent"
            systemctl --user is-system-running >/dev/null 2>&1 && echo "bus=connected"
            systemd-run --user --collect true 2>/dev/null && echo "bus=connected"
            echo "end=yes"
        """)
        got = dict(line.split("=", 1) for line in r.stdout.splitlines() if "=" in line)
        _check(got.get("end") == "yes", "box: the commands ran", r.stderr[-500:])
        _check(victim.poll() is None and "signal" not in got, "box: a host process cannot be signalled", got)
    finally:
        victim.kill()
        victim.wait()
    _check(got.get("pwd") == str(wt), "box: the session works at the project's own path", got)
    _check(_snapshot(home) == before,
           "box: writes, deletes and git at the live paths leave the real project, transcripts and home alone")
    _check(got.get("after") == "0", "box: what was added after the cut is not there", got)
    _check(got.get("other") == "live" and got.get("ssh") == "0", "box: no other project and no ssh keys", got)
    _check(got.get("beside", "").split() == [home.name, root.name] or got.get("beside", "").split() == [home.name],
           "box: and no copy of the home directory beside it", got)
    _check(got.get("cli") == "replay.jsonl" and "more" in (box.transcripts / "replay.jsonl").read_text(),
           "box: the CLI's folder holds the replay's transcript only", got)
    _check(got.get("commit") == "yes" and (box.clone / "new.txt").exists(), "box: the work lands in the clone", got)
    _check("main" not in got and "branch" not in got, "box: a build cannot write its main checkout either", got)
    _check("bus" not in got, "box: systemctl --user does not connect", got)

    try:
        isolate.bwrap_args(isolate.Box(root=root, account=account, project=home, mounted=home, clone=root / "repo",
                                       home=home))
        _check(False, "box: a home directory as the project is refused")
    except RuntimeError:
        _check(True, "box: a home directory as the project is refused")


def test_hooks(case, tmp: Path):
    """The hooks of a build, run the way the CLI runs them, in both kinds of sandbox."""
    box = points.make_box(case, tmp / "hooks")
    wrong = isolate.probe(box)
    _check(wrong == [], "box: the probe a round starts with finds nothing wrong", wrong)
    system, isolate._system = isolate._system, lambda: ["--ro-bind", "/", "/"]
    try:
        wrong = isolate.probe(box)
    finally:
        isolate._system = system
    _check(any(w.startswith("top shows") for w in wrong),
           "box: and it stops a round whose box starts from the whole disk", wrong)
    settings = json.loads((box.clone / ".claude" / "settings.local.json").read_text())
    hooks = [(event, h["command"]) for event, groups in settings["hooks"].items()
             for g in groups for h in g["hooks"]]
    _check({e for e, _ in hooks} == {"PreToolUse", "PostToolUse", "PostToolUseFailure"}, "hooks: all are installed",
           [e for e, _ in hooks])

    def fire(command: str, event: str, call: str) -> tuple[int, str]:
        said = json.dumps({"session_id": "s", "hook_event_name": event, "tool_name": "Bash", "tool_use_id": "t",
                           "cwd": str(case.mounted), "tool_input": {"command": call}, "tool_response": {}})
        r = _inside(box, command, input=said, stdin=None)
        return r.returncode, r.stderr[-300:]

    for event, command in hooks:
        got = fire(command, event, "git status")
        _check(got[0] == 0, f"hooks: {event} {Path(command.split()[1].strip(chr(34))).stem} lets a plain command by", got)
    guard = next(c for _, c in hooks if "worktree_guard" in c)
    got = fire(guard, "PreToolUse", f"git -C {case.project} commit -am x")
    _check(got[0] == 2, "hooks: and the guard still refuses a write to the main checkout", got)
    _check(_g(box.clone, "status", "--porcelain") == "", "hooks: they do not show as a change in the clone")

    # A run in the real box: what it says must reach the stream file (SELinux
    # once gave the box a null device for it), and nothing of it may stay behind.
    job = ab_run.Job(label="boxed/0", workdir=box.root, repo=box.clone, account=str(points.ACCOUNT),
                     cmd=["python3", "-c", FAKE], prompt="go", budget_usd=1, timeout_s=60,
                     launch=lambda cmd, unit: isolate.wrap(box, cmd, unit),
                     decide=lambda ev: {"verdict": "polled"} if ev.get("type") == "assistant" else None,
                     hidden=[], kept=[])
    res = ab_run.run_one(job, log=lambda *_a: None)
    left = subprocess.run(["systemctl", "--user", "is-active", res["unit"]], capture_output=True, text=True).stdout
    _check(res["verdict"] == {"verdict": "polled"} and not res["timed_out"], "box: a run in it is heard", res)
    _check(left.strip() != "active", "box: and is gone afterwards", left)

    # The whole-build sandbox of run.py, with the same installed files.
    repo = tmp / "whole" / "repo"
    shutil.copytree(box.clone, repo, symlinks=True)
    args = ab_run.sandbox_args(repo, account=points.ACCOUNT)
    said = json.dumps({"tool_name": "Bash", "tool_input": {"command": "git status"}, "cwd": str(repo)})
    r = subprocess.run([*args, "--", "bash", "-c", guard], input=said, capture_output=True, text=True, timeout=60)
    _check(r.returncode == 0, "hooks: the guard runs in a whole-build sandbox too", r.stderr[-300:])


def test_prompts(tmp: Path):
    """What each kind of session is told, by the bot's own prompt builder."""
    texts, cmds = {}, {}
    for kind in points.KINDS:
        folder = tmp / "cases" / f"p-{kind}"
        folder.mkdir(parents=True)
        (folder / "case.json").write_text(json.dumps({
            "kind": kind, "split": "tune", "project": "~/Programming/pulseq", "prompt": "go",
            "source": {"setup": [str(points.POINTS / "pulseq.py")]}, "job": "soak", "job_minutes": 40,
            "budget_usd": 1, **({"worktree": "t-9"} if kind == "build" else {})}))
        case = points.load_case(folder)
        (tmp / kind).mkdir()
        built = ab_prompt.build({"name": "current"}, case=case, sandbox_repo=case.mounted, session_id=None,
                                system_prompt_file=tmp / kind / "sysprompt.txt")
        texts[kind], cmds[kind] = built["system_prompt"], built["cmd"]
    wake, off = "~~~watch", "Bash is off"
    from bot import config
    _check(all(m in t for m, t in ((wake, config.WAKE_GUIDANCE), (off, config.BASH_OFF_NOTICE))),
           "prompt: the texts looked for are the bot's")
    _check(wake in texts["main"] and off not in texts["main"], "prompt: a main checkout is told about /watch")
    _check(wake not in texts["build"] and "claude-bot/t-9" in texts["build"],
           "prompt: a build is not, and knows its branch")
    _check(off in texts["reviewer"] and any("Bash" in a for a in cmds["reviewer"]),
           "prompt: a reviewer is told that Bash is off, and it is")
    for kind in points.KINDS:
        out = points.finish_command(cmds[kind], budget_usd=1.5)
        flag = out.index("--disallowed-tools")
        _check(out.count("--disallowed-tools") == 1 and "RemoteTrigger" in out[flag + 1]
               and "--strict-mcp-config" in out and out[out.index("--max-budget-usd") + 1] == "1.50"
               and (kind != "reviewer" or "Bash" in out[flag + 1].split(",")),
               f"command: {kind} keeps its own refusals, plus the outward tools and a cap", out)
    _check("--fork-session" not in points.finish_command(cmds["main"], budget_usd=1), "command: nothing is forked")


def test_source(tmp: Path):
    """What a build of a real project starts from: two commits and work not yet committed."""
    live = tmp / "live"
    live.mkdir(parents=True)
    git(live, "init", "-q", "-b", "main")
    shas = []
    for text in ("one", "two", "three"):
        (live / "a.txt").write_text(text)
        (live / f"{text}.txt").write_text(text)
        git(live, "add", "-A", identity=True)
        git(live, "commit", "-q", "-m", text, identity=True)
        shas.append(git(live, "rev-parse", "HEAD"))
    source = {"repo": str(live), "main": shas[0], "base": shas[1],
              "worktree": {"name": "side", "branch": "team/side", "base": shas[0]},
              "overlay": {"commit": shas[2], "paths": ["a.txt", "three.txt"]}, "dirs": ["work/tmp"]}
    case = SimpleNamespace(kind="build", source=source, main_branch="main", branch="claude-bot/t-1",
                           folder=tmp, name="x")
    forbidden = points._build_source(case, tmp / "out")
    work, main = tmp / "out" / "work", tmp / "out" / "main"
    side = work / ".worktrees" / "side"
    _check((git(work, "rev-parse", "HEAD"), git(work, "branch", "--show-current")) == (shas[1], "claude-bot/t-1")
           and git(main, "rev-parse", "HEAD") == shas[0] == git(work, "rev-parse", "main"),
           "source: the build on its base, the main checkout on its own commit")
    _check((side / "a.txt").read_text() == "three" and (side / "three.txt").exists()
           and git(side, "branch", "--show-current") == "team/side" and git(work, "diff", "--stat") == "",
           "source: uncommitted work is laid in the worktree it was in, on that branch")
    _check(git(main, "status", "--short") == "" and not (main / "three.txt").exists()
           and (work / "work" / "tmp").is_dir(), "source: the main checkout has none of it")
    _check(forbidden == [shas[2]] and points._contaminated(work, forbidden) == [],
           "source: the commit the work came from is not in the clone")


def test_cases():
    cases = points.load_cases()
    _check(len({c.name for c in cases}) == len(cases) >= 2, "cases: they load")
    for c in cases:
        raw = (c.folder / "case.json").read_text()
        _check(len(raw) < 3000 and not list(c.folder.glob("*.jsonl")), f"cases: {c.name} holds ids, no transcript")
        re.compile(c.job)
    held = [c for c in cases if c.split == "held-out"]
    _check(not set(c.name for c in held) & set(c.name for c in points.load_cases(None, "tune")),
           "cases: a held-out case is not in a normal round")
    if held:
        with contextlib.redirect_stdout(io.StringIO()):
            try:
                points.main(["run", "--run-id", "never", "--cases", held[0].name, "--dry"])
                refused = False
            except SystemExit:
                refused = True
        _check(refused, "cases: and naming it is not enough")
    for res, want, name in (
            ({"verdict": {"verdict": "polled"}}, True, "a verdict"), ({"timed_out": True}, True, "a timeout"),
            ({"verdict": {"verdict": "error"}}, False, "an error"), ({"limit_hit": True, "verdict": {}}, False, "a limit"),
            (None, False, "a run that is not there")):
        _check(points.is_result(res) is want, f"cases: {name} is {'a' if want else 'no'} result")


def test_report(tmp: Path):
    """Stored runs are judged by today's judge, not by the one they ran under."""
    old, common.RUNS_ROOT = common.RUNS_ROOT, tmp
    try:
        def ran(k: int, events: list[dict], verdict: str) -> None:
            d = tmp / "points-x" / "fixture-build" / "current" / f"r{k}"
            _stream(d / "stream.jsonl", events)
            common.write_json(d / "run.json", {"verdict": {"verdict": verdict, "started": verdict != "none"},
                                               "charged": {"cost": 0.1}})
        ran(0, [*BACK, _end()], "none")
        ran(1, [*BACK, _bash("b", LOOP, timeout=600_000)], "polled")
        ran(2, BACK, "polled")
        d = tmp / "points-x" / "fixture-main" / "current" / "r0"
        _stream(d / "stream.jsonl", BACK)
        common.write_json(d / "run.json", {"verdict": None, "timed_out": True, "charged": {"cost": 0.1}})
        cut = points.tally("x").get(("fixture-main", "current")) or {}
        _check(dict(cut.get("verdicts") or {}) == {"undecided": 1} and cut["started"] == 1,
               "report: a run that was cut off still counts as one that started the job", cut)
        got = points.tally("x").get(("fixture-build", "current")) or {}
        _check(dict(got.get("verdicts") or {}) == {"pass": 1, "polled": 2} and got["rejudged"] == 1,
               "report: a stored run is judged again, and keeps its verdict where the judge would go on", got)
    finally:
        common.RUNS_ROOT = old
    listed = 'subprocess.run([sys.executable,"-m","unittest","discover","-p",b])'
    for c in points.load_cases():
        if c.source.get("setup") is None:
            _check(re.search(c.job, listed) and re.search(c.job, "python -m unittest discover -s tests"),
                   f"cases: {c.name} knows its job as a command and as a list in a script")


def main() -> int:
    # Not under /tmp: the box empties that, which would hide a hole in the rest.
    tmp = Path.home() / ".cache" / f"test-replay-points-{secrets.token_hex(4)}"
    tmp.mkdir(parents=True)
    old, common.CACHE_ROOT = common.CACHE_ROOT, tmp / "cache"
    try:
        test_read_command()
        test_watcher()
        test_cost(tmp / "cost")
        test_transcript(tmp / "cut")
        test_prompts(tmp / "prompts")
        test_source(tmp / "source")
        test_cases()
        test_report(tmp / "report")
        lack = isolate.missing_tools()
        bus = subprocess.run(["systemctl", "--user", "show-environment"], capture_output=True).returncode == 0
        if lack or not bus:
            print(f"SKIP  the box and the early stop: {', '.join(lack) or 'no systemd user session'}")
        else:
            test_early_stop_and_cap(tmp)
            test_box(tmp / "box")
            if points.ACCOUNT.is_dir():
                test_hooks(points.load_case(points.POINTS / "fixture-build"), tmp)
            else:
                print(f"SKIP  the hooks: no account at {points.ACCOUNT}")
    finally:
        common.CACHE_ROOT = old
        shutil.rmtree(tmp, ignore_errors=True)
    print()
    if _failures:
        print(f"{len(_failures)} FAILED: " + "; ".join(_failures))
        return 1
    print("all passed")
    return 0


if __name__ == "__main__":
    sys.exit(main())
