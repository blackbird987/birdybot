"""Run replay sessions: one CLI process per (case, arm, replicate).

Each run is the command line ``prompt.build`` produced from the bot's own
``build_command``, plus two flags the bot does not pass:

  --fork-session    the continuation is written under a new session id, so
                    the forked transcript the run started from stays intact
                    and a second replicate could start from it again
  --max-budget-usd  a per-run ceiling on notional spend

and it runs wrapped three times over:

  systemd-run --user --scope in claudesessions.slice, with the same
      MemoryHigh/MemoryMax a bot session gets, so oomd sees a replay as a
      session-sized victim and never as the bot
  nice -n 10, as the runner's _lower_priority does for every session
  bwrap with everything that already knows the answer hidden behind an
      empty tmpfs (see ``hidden_paths``), ~/.config read-only, and only the
      clone and its own transcript directory writable

Hiding, not read-only, is the point. On master the live checkout holds the
merged solution, ``data/results`` holds the original build's own report,
and the account's ``projects/`` holds the original build's transcript; a
read-only bind left all of it one ``cat`` away from the session being
measured against it. ``find_peeks`` is the tripwire behind the wall: any
tool call that names a hidden path is recorded in ``run.json``, so a
replicate that went looking is visible in the report even though it found
nothing.

At most ``concurrency`` runs at a time (default 2), each one held back while
the sessions slice is short of room. A run starts only if the recorded spend
plus every in-flight run's own cap still fits under the total, so the total
is a ceiling and not a point past which starts merely stop. What a run counts
for, also one that was stopped or crashed, is ``cost.charge``'s to say, and a
``cost.Ledger`` on disk makes the ceiling hold over several invocations.

A job may carry a ``decide`` callback. It gets every stream event as it is
written, and the first verdict it returns ends the run: the whole scope is
killed, since what the session would do next is no longer the question.
"""

from __future__ import annotations

import json
import os
import re
import secrets
import signal
import subprocess
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path

import cost
from common import CHECKOUT, LIVE_ROOT, RUNS_ROOT, under, write_json

# Top-level (no dash) since 2026-12-09, so it sits directly under user@.service.
SLICE = "claudesessions.slice"
MEM_HIGH = "8G"
MEM_MAX = "10G"
NICE = 10

# Session identity of whatever launched the harness. A nested CLI that
# inherits these believes it is a child of this session.
STRIP_ENV = (
    "CLAUDECODE", "CLAUDE_CODE", "CLAUDE_CODE_CHILD_SESSION", "CLAUDE_CODE_SESSION_ID",
    "CLAUDE_PID", "CLAUDE_CODE_MESSAGING_SOCKET", "CLAUDE_CODE_MESSAGING_TOKEN",
    "CLAUDE_CODE_SESSION_ATTENDED", "CLAUDE_CODE_ENTRYPOINT", "CLAUDE_CODE_EXECPATH",
    "ANTHROPIC_API_KEY", "NOTIFY_SOCKET", "WATCHDOG_USEC", "WATCHDOG_PID",
)
STRIP_PREFIXES = ("DISCORD_", "TEST_WEBHOOK", "TEST_LOBBY")

# What an account dir holds about other sessions: transcripts and their
# memory, file-edit backups, plans, todos, per-session env and shell state.
# The CLI writes its own fresh copies of these, into the tmpfs.
ACCOUNT_PRIVATE = ("projects", "file-history", "plans", "todos", "session-env",
                   "shell-snapshots", "paste-cache")
# Files rather than directories: masked with /dev/null.
ACCOUNT_PRIVATE_FILES = ("history.jsonl",)

# The scripts behind the hooks the bot installs in every build worktree. The
# checkout they live in is hidden, and a hook whose script is missing exits 2,
# which the CLI reads as "block this call".
HOOKS_DIR = CHECKOUT / "bot" / "claude" / "hooks"


@dataclass
class Job:
    label: str                 # "<case>/<arm>/r<k>"
    workdir: Path              # replicate directory (stream, logs, meta)
    repo: Path                 # sandbox clone, the session's cwd
    account: str
    cmd: list[str]             # from prompt.build
    prompt: str
    budget_usd: float
    timeout_s: int
    project_dir: Path | None = None  # the forked transcript's dir, kept visible
    result: dict = field(default_factory=dict)
    # Throws this replicate's sandbox away and returns a fresh Job for it, so a
    # run an account limit cut short can start again from the same point.
    rebuild: object = None
    # The rest is for point cases (points.py), which bring their own sandbox.
    launch: object = None      # (cmd, unit) -> the full argv; None means ``wrap``
    env: dict | None = None    # None means ``child_env(account)``
    decide: object = None      # (event) -> a verdict dict that ends the run, or None
    hidden: list | None = None  # what find_peeks looks for, and what it lets pass
    kept: list | None = None
    launched: bool = False     # the process exists, so the attempt costs money


def finalize_command(cmd: list[str], *, budget_usd: float) -> list[str]:
    """The bot's command line, plus --fork-session on a resume and a spend cap."""
    out = list(cmd)
    if "--resume" in out and "--fork-session" not in out:
        out.insert(out.index("--resume") + 2, "--fork-session")
    if "--max-budget-usd" not in out:
        out.extend(["--max-budget-usd", f"{budget_usd:.2f}"])
    return out


def child_env(account: str) -> dict[str, str]:
    env = {k: v for k, v in os.environ.items()
           if k not in STRIP_ENV and not k.startswith(STRIP_PREFIXES)}
    env["CLAUDE_CONFIG_DIR"] = account
    return env


def hidden_paths(*, account: str | Path | None, live_root: Path = LIVE_ROOT,
                 runs_root: Path = RUNS_ROOT, home: Path | None = None) -> list[Path]:
    """Everything a replay must not see, existing paths only.

    The live checkout (master, ``data/``, every worktree), the disk snapshots
    that hold hourly copies of it and of the accounts, every replay run
    (another replicate's diff and score), every other account whole, and the
    private parts of the run's own account. ``account=None`` hides every
    account whole, which is right for scoring: a harness has no business in
    any of them. A path that contains the home directory is never returned,
    so a stray ``REPLAY_AB_HOME`` cannot hide the whole home.
    """
    home = home or Path.home()
    own = Path(account).resolve() if account else None
    accounts = {p.resolve() for p in home.glob(".claude*") if p.is_dir()}
    if own:
        accounts.add(own)
    # Old copies of the checkout sit beside it (claude-telegram-bot.stale-...).
    out = [live_root, *sorted(live_root.parent.glob(live_root.name + ".*")), runs_root,
           home.parent / ".snapshots", Path("/.snapshots")]
    for acct in sorted(accounts):
        if acct == own:
            out += [acct / n for n in ACCOUNT_PRIVATE + ACCOUNT_PRIVATE_FILES]
        else:
            out.append(acct)
    return [p for p in out if p.exists() and not under(home, p)]


def kept_paths(repo: Path, *, project_dir: Path | None = None, live_root: Path = LIVE_ROOT,
               inputs: tuple[Path, ...] = ()) -> list[tuple[Path, str]]:
    """What is bound back over the hidden paths: (path, "ro" | "rw").

    ``inputs`` are single files the command line itself names, read-only.
    The arm's system prompt sits in the replicate's directory beside the
    clone, under the hidden run root, and the CLI refuses to start without it.
    """
    out: list[tuple[Path, str]] = [(f, "ro") for f in inputs]
    venv = live_root / ".venv"
    if venv.is_dir():
        # The interpreter sessions are told to use. Its editable install of
        # the bot points into the hidden checkout, so an import that misses
        # the clone fails instead of quietly loading the shipped solution.
        out.append((venv, "ro"))
    if HOOKS_DIR.is_dir():
        out.append((HOOKS_DIR, "ro"))
    if project_dir:
        out.append((project_dir, "rw"))
    out.append((repo, "rw"))
    return out


def sandbox_args(repo: Path, live_root: Path = LIVE_ROOT, *, account: str | Path | None = None,
                 project_dir: Path | None = None, runs_root: Path = RUNS_ROOT,
                 home: Path | None = None, contain: bool = False,
                 cmd: list[str] | None = None) -> list[str]:
    """bwrap: the answer hidden, ~/.config read-only, the clone writable.

    ``--die-with-parent`` ties the sandbox to whoever launched it. With
    ``contain`` it also gets its own pid namespace, so killing bwrap (a
    scoring timeout) takes every process a harness started with it; an agent
    run does not need it, because its systemd scope is killed whole.
    """
    home = home or Path.home()
    args = ["bwrap", "--dev-bind", "/", "/", "--die-with-parent"]
    if contain:
        args += ["--unshare-pid", "--proc", "/proc"]
    hidden = hidden_paths(account=account, live_root=live_root, runs_root=runs_root, home=home)
    for p in hidden:
        # A file is masked with /dev/null as a device bind: a plain bind is
        # nodev, so the CLI's own read of it would fail with EACCES. Reads
        # come back empty and its appends go nowhere.
        args += ["--tmpfs", str(p)] if p.is_dir() else ["--dev-bind", "/dev/null", str(p)]
    args += ["--ro-bind-try", str(home / ".config"), str(home / ".config")]
    inputs = command_inputs(cmd or [], hidden)
    for p, mode in kept_paths(repo, project_dir=project_dir, live_root=live_root, inputs=inputs):
        args += ["--ro-bind" if mode == "ro" else "--bind", str(p), str(p)]
    return args + ["--chdir", str(repo)]


def command_inputs(cmd: list[str], hidden: list[Path]) -> tuple[Path, ...]:
    """Existing files named in ``cmd`` that the hiding would otherwise cover."""
    return tuple(Path(a) for a in cmd if a.startswith("/") and Path(a).is_file()
                 and any(under(Path(a), h) for h in hidden))


def wrap(cmd: list[str], *, repo: Path, unit: str, live_root: Path = LIVE_ROOT,
         account: str | Path | None = None, project_dir: Path | None = None) -> list[str]:
    return [
        "systemd-run", "--user", "--scope", "--quiet", "--collect",
        f"--slice={SLICE}", f"--unit={unit}",
        "-p", f"MemoryHigh={MEM_HIGH}", "-p", f"MemoryMax={MEM_MAX}",
        "--", "nice", "-n", str(NICE),
        *sandbox_args(repo, live_root, account=account, project_dir=project_dir, cmd=cmd),
        "--", *cmd,
    ]


# The texts are tool inputs as JSON, so a newline after a path arrives as a
# backslash and an "n". A path ends at a backslash, or "cd <clone>" on one line
# and a command on the next reads as a path beside the clone and outside it.
_PATH_TAIL = r"""[^\s"'`;|&<>()\\]*"""


def find_peeks(texts: list[str], hidden: list[Path], kept: list[Path]) -> list[str]:
    """Hidden paths named in tool calls, other than the ones bound back.

    A tripwire, not the guard: it sees absolute paths only, so ``../..`` or
    ``~`` spellings pass it, and the tmpfs is what actually keeps them out.
    """
    kept_s = [str(k) for k in kept]
    found: list[str] = []
    for h in hidden:
        pat = re.compile(re.escape(str(h)) + _PATH_TAIL)
        for text in texts:
            for m in pat.finditer(text):
                tok = m.group(0).rstrip("/.,")
                if any(tok == k or tok.startswith(k + "/") for k in kept_s):
                    continue
                if tok not in found:
                    found.append(tok)
    return found[:20]


def slice_dir() -> Path | None:
    try:
        line = Path("/proc/self/cgroup").read_text().strip().splitlines()[-1]
    except OSError:
        return None
    rel = line.split("::", 1)[-1]
    m = re.match(r"(.*/user@\d+\.service)", rel)
    if not m:
        return None
    d = Path("/sys/fs/cgroup" + m.group(1)) / SLICE
    return d if d.is_dir() else None


def slice_headroom_mb() -> float | None:
    d = slice_dir()
    if not d:
        return None
    try:
        high = (d / "memory.high").read_text().strip()
        if high == "max":
            high = (d / "memory.max").read_text().strip()
        if high == "max":
            return None
        return (int(high) - int((d / "memory.current").read_text())) / 2**20
    except (OSError, ValueError):
        return None


def wait_for_room(min_headroom_mb: float, max_wait_s: int = 1800, poll_s: int = 30,
                  log=print) -> bool:
    """Hold until the sessions slice has room for one more replay.

    ``bot.claude.cgroups.slice_headroom_mb`` measures the same line, but that
    module imports ``bot.config`` (see common.py), so it is restated here.
    """
    deadline = time.monotonic() + max_wait_s
    while True:
        room = slice_headroom_mb()
        if room is None or room >= min_headroom_mb:
            return True
        if time.monotonic() >= deadline:
            log(f"  slice still short ({room:.0f} MB free) after {max_wait_s}s, starting anyway")
            return False
        log(f"  waiting for memory: sessions slice has {room:.0f} MB free, need {min_headroom_mb:.0f}")
        time.sleep(poll_s)


# The wording an account's usage limit answers with. A subset of what
# bot.claude.parser.parse_usage_limit matches, kept here so the harness does
# not import the bot.
_LIMIT_RE = re.compile(r"usage limit|plan limit|session limit|weekly limit|hit your limit"
                       r"|reached your limit|limit reached", re.I)


def limit_shaped(res: dict) -> bool:
    """A run the account's usage limit ended, not one the session finished.

    Such a run says nothing about the arm: it is an error result whose text
    is the limit notice. Scored, it would read as a failed build and widen
    the A/A spread by however busy the account was that hour.
    """
    return bool(res.get("is_error")) and bool(_LIMIT_RE.search(res.get("result_text") or ""))


def overflow_shaped(res: dict) -> bool:
    """A replay that never started because its first prompt did not fit.

    The forked transcript plus the arm's files is longer than the context
    window, so the CLI answers "Prompt is too long" before any turn runs. That
    is a fact about the arm's size on this case, not a build that failed, and
    it is the same every time: scored, it would read as zero files and no
    passing tests, and retrying it changes nothing.
    """
    return bool(res.get("is_error")) and "prompt is too long" in (res.get("result_text") or "").lower()


_stopping = threading.Event()


def stop_on_signal() -> None:
    """Told to end, end the runs too: each lives in its own scope and would go on."""
    for sig in (signal.SIGTERM, signal.SIGINT):
        signal.signal(sig, lambda *_a: _stopping.set())


def _feed(proc: subprocess.Popen, text: str) -> None:
    try:
        proc.stdin.write(text.encode("utf-8"))
        proc.stdin.close()
    except OSError:
        pass   # it ended without reading its prompt; the exit code says so


def _save(pipe, dest: Path) -> None:
    with open(dest, "wb", buffering=0) as out:
        while chunk := pipe.read1(65536):
            out.write(chunk)


def _follow(proc: subprocess.Popen, stream: Path, job: Job, saving: list[threading.Thread],
            poll_s: float = 0.5):
    """Wait for the run: (verdict or None, timed out)."""
    deadline = time.monotonic() + job.timeout_s
    rest = b""
    with open(stream, "rb") as fh:
        while True:
            over = proc.poll() is not None      # asked first, so its last lines are still read
            if over:
                for t in saving:
                    t.join(10)
            if job.decide:
                *lines, rest = (rest + fh.read()).split(b"\n")
                for line in lines:
                    try:
                        ev = json.loads(line)
                    except ValueError:
                        continue
                    verdict = job.decide(ev) if isinstance(ev, dict) else None
                    if verdict:
                        return verdict, False
            if over or _stopping.is_set():
                return None, False
            if time.monotonic() >= deadline:
                return None, True
            time.sleep(poll_s)


def _kill_scope(proc: subprocess.Popen, unit: str, *, at_once: bool) -> None:
    # SIGKILL last in every case: a launcher that is gone says nothing about
    # the sandbox it started.
    for sig in ("SIGKILL",) if at_once else ("SIGTERM", "SIGKILL"):
        subprocess.run(["systemctl", "--user", "kill", f"--signal={sig}", unit], capture_output=True)
        try:
            proc.wait(timeout=30)
        except subprocess.TimeoutExpired:
            continue
    if proc.poll() is None:
        proc.kill()
        proc.wait()


def run_one(job: Job, *, log=print) -> dict:
    job.workdir.mkdir(parents=True, exist_ok=True)
    unit = f"replay-ab-{re.sub(r'[^A-Za-z0-9]+', '-', job.label)}-{secrets.token_hex(3)}.scope"
    if job.launch:
        cmd = job.launch(job.cmd, unit)
    else:
        cmd = wrap(finalize_command(job.cmd, budget_usd=job.budget_usd), repo=job.repo, unit=unit,
                   account=job.account, project_dir=job.project_dir)
    write_json(job.workdir / "command.json", {"cmd": cmd, "unit": unit})
    stream = job.workdir / "stream.jsonl"
    started = time.time()
    log(f"  start {job.label}")
    verdict, timed_out = None, False
    stream.write_bytes(b"")
    # Pipes, not the files themselves: SELinux takes a file under the home
    # directory away from pasta and gives it a null device instead, and the
    # session inside then talks to nobody.
    proc = subprocess.Popen(cmd, cwd=str(job.repo), start_new_session=True,
                            env=child_env(job.account) if job.env is None else job.env,
                            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    job.launched = True
    threading.Thread(target=_feed, args=(proc, job.prompt), daemon=True).start()
    saving = [threading.Thread(target=_save, args=a, daemon=True)
              for a in ((proc.stdout, stream), (proc.stderr, job.workdir / "stderr.log"))]
    for t in saving:
        t.start()
    try:
        verdict, timed_out = _follow(proc, stream, job, saving)
    finally:
        # Also when the launcher is gone: what it started may not be.
        _kill_scope(proc, unit, at_once=not timed_out)
        for t in saving:
            t.join(10)
    wall = time.time() - started
    res = summarize_stream(
        stream,
        hidden=hidden_paths(account=job.account) if job.hidden is None else job.hidden,
        kept=[p for p, _ in kept_paths(job.repo, project_dir=job.project_dir)]
        if job.kept is None else job.kept,
    )
    stderr_tail = (job.workdir / "stderr.log").read_text(encoding="utf-8", errors="replace")[-2000:]
    res.update({
        "label": job.label, "returncode": proc.returncode, "timed_out": timed_out,
        "wall_s": round(wall, 1), "unit": unit, "verdict": verdict,
        "charged": cost.charge(stream, job.budget_usd),
        "resume_failed": "No conversation found" in stderr_tail
                         or "No conversation found" in (res.get("result_text") or ""),
        "stderr_tail": stderr_tail[-600:],
    })
    write_json(job.workdir / "run.json", res)
    log(f"  done  {job.label}: rc={proc.returncode} turns={res.get('num_turns')} "
        f"cost=${res['charged']['cost']:.2f} ({res['charged']['kind']}) wall={wall:.0f}s"
        + (f" {verdict.get('verdict')}" if verdict else "")
        + (f" PEEKED at {len(res['peeks'])} hidden path(s)" if res.get("peeks") else ""))
    job.result = res
    return res


def summarize_stream(path: Path, *, hidden: list[Path] = (), kept: list[Path] = ()) -> dict:
    """Turns, tools, tokens, cost, compactions and peeks, from the run's stream-json."""
    tools: dict[str, int] = {}
    inputs: list[str] = []
    compactions = 0
    session_id = None
    result: dict = {}
    results: list[dict] = []
    week = None
    for ev in cost.read_events(path):
        t = ev.get("type")
        if t == "system":
            if ev.get("subtype") == "init":
                session_id = ev.get("session_id") or session_id
            if ev.get("subtype") == "compact_boundary":
                compactions += 1
        elif t == "assistant":
            for b in (ev.get("message") or {}).get("content") or []:
                if isinstance(b, dict) and b.get("type") == "tool_use":
                    tools[b.get("name", "?")] = tools.get(b.get("name", "?"), 0) + 1
                    inputs.append(json.dumps(b.get("input"), ensure_ascii=False))
        elif t == "result":
            result = ev
            results.append(ev)
        elif t == "rate_limit_event":
            windows = (ev.get("rate_limit_info") or {}).get("unifiedWindows") or {}
            used = (windows.get("seven_day") or {}).get("utilization")
            week = max(week or 0.0, used) if isinstance(used, (int, float)) else week
    usage = result.get("usage") or {}
    return {
        "session_id": session_id or result.get("session_id"),
        "is_error": result.get("is_error"),
        "subtype": result.get("subtype"),
        "num_turns": result.get("num_turns"),
        "total_cost_usd": result.get("total_cost_usd", result.get("cost_usd")),
        "own_cost_usd": cost.own_cost(results),
        "week_used": week,
        "duration_ms": result.get("duration_ms"),
        "input_tokens": usage.get("input_tokens"),
        "output_tokens": usage.get("output_tokens"),
        "cache_read_tokens": usage.get("cache_read_input_tokens"),
        "cache_creation_tokens": usage.get("cache_creation_input_tokens"),
        "tools": tools,
        "compactions": compactions,
        "peeks": find_peeks(inputs, list(hidden), list(kept)),
        "result_text": (result.get("result") or "")[:4000],
    }


def _spent(job: Job, res: dict) -> dict:
    """What an attempt counts for in the ledger."""
    if "charged" in res:
        return res["charged"]
    if "error" in res:      # it raised: nothing if there never was a process
        return cost.charge(job.workdir / "stream.jsonl", job.budget_usd) if job.launched else cost.FREE
    said = float(res.get("total_cost_usd") or 0.0)
    return {"cost": said, "measured": said, "estimated": 0.0, "kind": "measured"}


def run_all(jobs: list[Job], *, concurrency: int = 2, total_cap_usd: float = 20.0,
            min_headroom_mb: float = 8192, on_done=None, log=print,
            limit_wait_s: int = 900, limit_retries: int = 40,
            ledger: cost.Ledger | None = None, stop_at_week: float | None = None,
            max_secs: float | None = None) -> list[dict]:
    """Run jobs at bounded concurrency under a total spend ceiling.

    A job that cannot run, or whose scoring raises, is recorded and the queue
    moves on: one bad replicate must not silently end the round. A job never
    started is marked ``{"skipped": True}`` on ``job.result``, with why.

    Every attempt is written to ``ledger``, retries included, so the ceiling
    counts what earlier invocations spent. Without one it covers this call.
    ``stop_at_week`` ends the round once a run reports that much of the
    account's week as used, ``max_secs`` once that much time has passed.

    A run the account's usage limit ended (``limit_shaped``) is not a result.
    Its sandbox is rebuilt and it runs again after ``limit_wait_s``, up to
    ``limit_retries`` times; one still limited after that is marked
    ``limit_hit`` and left unscored, so the report never counts it.

    A replay whose first prompt did not fit the context window
    (``overflow_shaped``) is marked ``overflow`` and left unscored too, with
    no retry: the same transcript and files overflow the same way every time.
    """
    cond = threading.Condition()
    ledger = ledger or cost.Ledger()
    flying = [0]
    week = [0.0]
    began = time.monotonic()
    queue = list(jobs)
    results: list[dict] = []

    def why_stop() -> str | None:
        if _stopping.is_set():
            return "told to stop"
        if stop_at_week is not None and week[0] >= stop_at_week:
            return f"{week[0]:.0%} of the account's week is used"
        if max_secs is not None and time.monotonic() - began >= max_secs:
            return "out of time for this round"
        return None

    def room(job: Job) -> tuple[str | None, str]:
        """Under ``cond``: (ledger id, "") for a start, (None, why) for no start."""
        while True:
            why = why_stop()
            if why:
                return None, why
            if ledger.total() + job.budget_usd <= total_cap_usd:
                flying[0] += 1
                return ledger.start(job.label, job.budget_usd), ""
            if not flying[0]:
                return None, f"spend cap ${total_cap_usd:.2f} reached"
            # A run in flight may come in under its own cap and leave room;
            # wait for it rather than give up early.
            cond.wait()

    def skip(left: list[Job], why: str) -> None:
        log(f"  {why}, skipping {len(left)} run(s)")
        for j in left:
            j.result = {"label": j.label, "skipped": True, "why": why}

    def attempt(job: Job, rid: str) -> dict:
        try:
            wait_for_room(min_headroom_mb, log=log)
            res = run_one(job, log=log)
        except Exception as e:  # noqa: BLE001
            res = {"label": job.label, "error": f"{type(e).__name__}: {e}"}
            log(f"  {job.label} could not run: {res['error']}")
        job.result = res
        with cond:
            ledger.finish(rid, _spent(job, res))
            flying[0] -= 1
            week[0] = max(week[0], res.get("week_used") or 0.0)
            cond.notify_all()
        return res

    def worker() -> None:
        while True:
            with cond:
                if not queue:
                    return
                job = queue[0]
                rid, why = room(job)
                if not queue or queue[0] is not job:     # waiting let another worker in
                    if rid:
                        ledger.finish(rid, cost.FREE)
                        flying[0] -= 1
                        cond.notify_all()
                    continue
                if rid is None:
                    skip(queue, why)
                    queue.clear()
                    cond.notify_all()
                    return
                queue.pop(0)
            tries = 0
            while True:
                res = attempt(job, rid)
                if overflow_shaped(res):
                    res["overflow"] = True
                    log(f"  {job.label} did not fit the context window, left unscored")
                    break
                if not limit_shaped(res):
                    break
                if not job.rebuild or tries >= limit_retries:
                    res["limit_hit"] = True
                    log(f"  {job.label} ended on a usage limit, left unscored")
                    break
                tries += 1
                log(f"  {job.label} hit a usage limit, retry {tries}/{limit_retries} "
                    f"in {limit_wait_s}s")
                _stopping.wait(limit_wait_s)
                try:
                    fresh = job.rebuild()
                except Exception as e:  # noqa: BLE001
                    res["limit_hit"] = True
                    log(f"  {job.label} could not be set up again: {type(e).__name__}: {e}")
                    break
                with cond:
                    rid, why = room(fresh)
                if rid is None:
                    res["limit_hit"] = True
                    log(f"  {job.label}: {why}, not tried again")
                    break
                job = fresh
            with cond:
                results.append(res)
            if on_done and "error" not in res and not res.get("limit_hit") and not res.get("overflow"):
                try:
                    on_done(job)
                except Exception as e:  # noqa: BLE001
                    log(f"  scoring {job.label} failed: {type(e).__name__}: {e}")

    threads = [threading.Thread(target=worker, daemon=True) for _ in range(max(1, concurrency))]
    for t in threads:
        t.start()
        time.sleep(1)
    for t in threads:
        t.join()
    return results
