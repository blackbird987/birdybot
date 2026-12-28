"""Regression test for watches — the event-triggered self-wake.

A self-wake fires on a clock, so a session facing a long job has to guess a
delay. A *watch* fires on the job: the poller checks the process (or a
done-marker in its log) on the scheduler's 30s tick and, when it finishes,
calls ``store.add_wake`` with ``next_run_at=now``. Everything downstream of a
wake is therefore inherited rather than reimplemented, and this harness locks
in exactly that: a fired watch must leave behind a **thread-bound Schedule**,
not some parallel resume mechanism.

Runs the real production code against a real StateStore on a temp file and
real OS processes — no mocking of liveness, because "is this process still
running" is the one thing a mock would happily get wrong forever.

Covers:
  - directive parsing, including the quoted/fenced EXAMPLE guards
  - a directive with no trigger (no pid, no done marker) is refused
  - duration parsing (``6h`` / ``90m`` / bare seconds / garbage -> default)
  - liveness against a live process, an exited one, and a RECYCLED pid
  - firing on process exit, on a done-marker, and on timeout
  - the fired watch becomes a due, thread-bound wake carrying the resume prompt
  - progress parsing (1 group = percent, 2 groups = cur/total) and its
    degradation to elapsed-only on a bad regex
  - the heartbeat posts once then EDITS, and disarms on fire
  - one watch per thread; arming a watch retires a stale timer

Run: python scripts/test_watch.py
Exit 0 = all pass, exit 1 = failures.
"""

from __future__ import annotations

import _bootstrap  # noqa: F401  -- relaunches under .venv if deps are missing

import asyncio
import os
import subprocess
import sys
import tempfile
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

_HERE = os.path.dirname(os.path.abspath(__file__))
_ROOT = os.path.dirname(_HERE)
sys.path.insert(0, _ROOT)

from bot import config
from bot.engine import watches
from bot.scheduler import Scheduler
from bot.store.state import StateStore

_failures: list[str] = []


def check(name: str, got, want) -> None:
    if got == want:
        print(f"  ok:   {name}")
    else:
        _failures.append(f"{name}: want={want!r} got={got!r}")
        print(f"  FAIL: {name}: want={want!r} got={got!r}")


def ok(name: str, cond: bool) -> None:
    check(name, bool(cond), True)


class FakeMessenger:
    """Records posts and edits so the heartbeat can be asserted on."""

    def __init__(self) -> None:
        self.posts: list[tuple[str, str]] = []       # (channel, text)
        self.edits: list[tuple[str, str, str]] = []  # (channel, msg_id, text)
        self.last_buttons = "unset"
        self._n = 0

    async def send_text(self, channel_id, text, buttons=None, silent=False):
        self._n += 1
        self.posts.append((channel_id, text))
        self.last_buttons = buttons
        return f"msg-{self._n}"

    async def edit_text(self, channel_id, msg_id, text, buttons=None):
        self.edits.append((channel_id, msg_id, text or ""))
        self.last_buttons = buttons


def new_store(tmp: Path) -> StateStore:
    return StateStore(tmp / "state.json", tmp / "results")


def arm(store, tmp, **kw):
    """Build + store a watch with sane test defaults."""
    data = {
        "prompt": kw.pop("prompt", "Read the log and report."),
        "pid": kw.pop("pid", None),
        "done": kw.pop("done", ""),
        "log": kw.pop("log", ""),
        "progress": kw.pop("progress", ""),
        "label": kw.pop("label", "test job"),
        "timeout": kw.pop("timeout", None),
        "every": kw.pop("every", None),
    }
    w = watches.build_watch(
        data, channel_id=kw.pop("channel_id", "chan-1"),
        repo_path=str(tmp), now=kw.pop("now", None),
    )
    return store.add_watch(w)


# ---------------------------------------------------------------- parsing ---
print("Directive parsing")

d = watches.parse_watch_directive(
    '[BOT_CMD: /watch pid=4242 log="run.log" progress="step (\\d+)/(\\d+)" '
    'label="model fit" timeout=6h]\n~~~watch\nRead the log.\n~~~\n'
)
ok("parses a full directive", d is not None)
check("  pid", d["pid"], 4242)
check("  log", d["log"], "run.log")
check("  progress", d["progress"], "step (\\d+)/(\\d+)")
check("  label", d["label"], "model fit")
check("  prompt", d["prompt"], "Read the log.")

check(
    "done= plus log= is a valid trigger",
    (watches.parse_watch_directive(
        '[BOT_CMD: /watch done="=== finished ===" log="run.log"]\n~~~watch\nGo.\n~~~\n'
    ) or {}).get("done"),
    "=== finished ===",
)
# A done marker with no log to look in can only ever expire — refused at parse
# time so the caller explains it, instead of becoming a silent six-hour wait.
check(
    "done= without log= is refused",
    watches.parse_watch_directive(
        '[BOT_CMD: /watch done="=== finished ==="]\n~~~watch\nGo.\n~~~\n'
    ),
    None,
)
check(
    "no trigger (no pid, no done) is refused",
    watches.parse_watch_directive(
        '[BOT_CMD: /watch label="nothing"]\n~~~watch\nGo.\n~~~\n'
    ),
    None,
)

# has_watch_directive tells "no directive" apart from "unarmable directive" —
# the second has to be reported, and it shares the example-guards so merely
# discussing the feature still doesn't trip it.
ok("unarmable directive is still SEEN",
   watches.has_watch_directive(
       '[BOT_CMD: /watch label="nothing"]\n~~~watch\nGo.\n~~~\n') is True)
ok("no directive at all reads as absent",
   watches.has_watch_directive("just prose about watching a job") is False)
ok("a quoted example is not seen as a directive",
   watches.has_watch_directive(
       '> [BOT_CMD: /watch pid=1]\n~~~watch\nGo.\n~~~\n') is False)
check(
    "no ~~~watch body is refused",
    watches.parse_watch_directive("[BOT_CMD: /watch pid=1]"),
    None,
)
# The guards that stop this feature from arming itself when it is discussed.
check(
    "quoted line is an example, not a request",
    watches.parse_watch_directive(
        "> [BOT_CMD: /watch pid=1]\n~~~watch\nGo.\n~~~\n"
    ),
    None,
)
check(
    "inside a ``` fence is an example",
    watches.parse_watch_directive(
        "```\n[BOT_CMD: /watch pid=1]\n~~~watch\nGo.\n~~~\n"
    ),
    None,
)
check(
    "inline backticks are an example",
    watches.parse_watch_directive(
        "use `[BOT_CMD: /watch pid=1]` like so\n~~~watch\nGo.\n~~~\n"
    ),
    None,
)
# An example shown ABOVE a real directive must not shadow it.
d = watches.parse_watch_directive(
    "> [BOT_CMD: /watch pid=1]\n\n"
    "[BOT_CMD: /watch pid=99]\n~~~watch\nReal one.\n~~~\n"
)
check("a real directive after an example still wins", (d or {}).get("pid"), 99)

print()
print("Duration parsing")
check("6h", watches.parse_duration("6h", 0), 21600)
check("90m", watches.parse_duration("90m", 0), 5400)
check("45s", watches.parse_duration("45s", 0), 45)
check("bare number is seconds", watches.parse_duration("300", 0), 300)
check("2d", watches.parse_duration("2d", 0), 172800)
check("2w", watches.parse_duration("2w", 0), 1209600)
check("a unit typo falls back, not its prefix",
      watches.parse_duration("3days", 777), 777)
check("garbage falls back", watches.parse_duration("soonish", 777), 777)
check("None falls back", watches.parse_duration(None, 777), 777)
check("a compound", watches.parse_duration("2h30m", 0), 9000)


def _armed(args: str):
    data = watches.parse_watch_directive(
        f"[BOT_CMD: /watch pid=1 {args}]\n~~~watch\ngo\n~~~")
    at = datetime(2026, 12, 23, tzinfo=timezone.utc)
    watch = watches.build_watch(data, channel_id="1", now=at)
    span = datetime.fromisoformat(watch.timeout_at) - at
    return int(span.total_seconds()), watch.every_secs, watches.unreadable_fields(data)


check("an unquoted spaced timeout is read whole",
      _armed("timeout=2h 30m every=1m 30s"), (9000, 90, []))
check("absent durations give no notice",
      _armed("label=x"), (config.WATCH_DEFAULT_TIMEOUT_SECS, config.WATCH_HEARTBEAT_SECS, []))
_t, _e, _notes = _armed("timeout=3days every=soon")
check("unreadable durations still arm with the defaults",
      (_t, _e), (config.WATCH_DEFAULT_TIMEOUT_SECS, config.WATCH_HEARTBEAT_SECS))
ok("both are named with the value used instead",
   len(_notes) == 2 and '"3days"' in _notes[0] and "6.0 h" in _notes[0]
   and '"soon"' in _notes[1] and "2 min" in _notes[1])


# ------------------------------------------------------------- liveness ---
print()
print("Process liveness (real processes, no mocks)")

proc = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"])
start_token = watches.read_pid_start(proc.pid)
ok("start token readable for a live process", bool(start_token) or os.name != "posix")
ok("live process reads as alive", watches.process_alive(proc.pid, start_token))
ok(
    "a DIFFERENT start token means the pid was recycled",
    not watches.process_alive(proc.pid, "999999999999"),
)
proc.kill()
proc.wait()
# The parent reaped it, so /proc/<pid> is gone entirely.
ok("killed process reads as finished", not watches.process_alive(proc.pid, start_token))


# ------------------------------------------------------------ progress ---
print()
print("Progress parsing")
tail = "step 10/3000\nstep 1410/3000 loss 0.02\n"
got = watches.parse_progress(tail, r"step (\d+)/(\d+)")
ok("two groups -> fraction", got is not None and abs(got[0] - 1410 / 3000) < 1e-9)
check("two groups -> detail", got[1] if got else None, "1410/3000")
got = watches.parse_progress("progress: 73%\n", r"progress: (\d+)%")
ok("one group -> percent", got is not None and abs(got[0] - 0.73) < 1e-9)
check("bad regex degrades to None", watches.parse_progress(tail, "step (("), None)
check("no match degrades to None", watches.parse_progress(tail, r"epoch (\d+)"), None)
check("zero total degrades to None", watches.parse_progress("1/0", r"(\d+)/(\d+)"), None)


# ------------------------------------------------------- firing: on exit ---
print()
print("Firing — process exit becomes a due, thread-bound wake")

with tempfile.TemporaryDirectory() as td:
    tmp = Path(td)
    store = new_store(tmp)
    msg = FakeMessenger()

    proc = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"])
    w = arm(store, tmp, pid=proc.pid, label="sculpt fit", prompt="Extract the mesh.")
    check("armed with a real pid", w.pid, proc.pid)

    fired = asyncio.run(watches.poll_watches(store, msg))
    check("running job does not fire", fired, 0)
    ok("still armed", store.watch_for_channel("chan-1") is not None)
    check("heartbeat posted once", len(msg.posts), 1)
    ok("heartbeat names the job", "sculpt fit" in msg.posts[0][1])
    ok("heartbeat carries a Stop button", bool(msg.last_buttons))

    # Second poll inside the cadence must not post again.
    asyncio.run(watches.poll_watches(store, msg))
    check("no second heartbeat post inside cadence", len(msg.posts), 1)

    proc.kill()
    proc.wait()
    time.sleep(0.2)

    fired = asyncio.run(watches.poll_watches(store, msg))
    check("exited job fires", fired, 1)
    check("watch disarmed after firing", store.watch_for_channel("chan-1"), None)

    wakes = [s for s in store.list_schedules() if s.resume_thread]
    check("exactly one wake left behind", len(wakes), 1)
    sched = wakes[0]
    check("wake is bound to the thread", sched.channel_id, "chan-1")
    check("wake is one-shot", sched.is_recurring, False)
    ok("wake carries the resume prompt", "Extract the mesh." in sched.prompt)
    ok("wake explains why it woke", "finished" in sched.prompt)
    ok(
        "wake is due immediately",
        datetime.fromisoformat(sched.next_run_at)
        <= datetime.now(timezone.utc) + timedelta(seconds=1),
    )
    ok("heartbeat edited to a final line", any("finished after" in e[2] for e in msg.edits))
    check("final edit drops the Stop button", msg.last_buttons, None)


# --------------------------------------------------- firing: done marker ---
print()
print("Firing — done marker in the log")

with tempfile.TemporaryDirectory() as td:
    tmp = Path(td)
    store = new_store(tmp)
    log_file = tmp / "run.log"
    log_file.write_text("step 1/10\n", encoding="utf-8")

    arm(store, tmp, done="=== done ===", log="run.log", pid=None)
    check("marker absent -> no fire", asyncio.run(watches.poll_watches(store, None)), 0)

    log_file.write_text("step 10/10\n=== done ===\n", encoding="utf-8")
    check("marker present -> fires", asyncio.run(watches.poll_watches(store, None)), 1)
    wakes = [s for s in store.list_schedules() if s.resume_thread]
    ok("done-marker wake explains itself", "done marker" in wakes[0].prompt)


# ------------------------------------------------------- firing: timeout ---
print()
print("Firing — safety timeout on a job that never ends")

with tempfile.TemporaryDirectory() as td:
    tmp = Path(td)
    store = new_store(tmp)
    proc = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"])
    try:
        past = datetime.now(timezone.utc) - timedelta(hours=2)
        w = arm(store, tmp, pid=proc.pid, timeout="1h", now=past)
        ok("timeout deadline is in the past", w.timeout_at < datetime.now(timezone.utc).isoformat())

        check("timed-out watch fires", asyncio.run(watches.poll_watches(store, None)), 1)
        sched = [s for s in store.list_schedules() if s.resume_thread][0]
        ok("prompt says it did NOT finish", "did NOT" in sched.prompt)
        ok("prompt still carries the original instruction", "Read the log" in sched.prompt)
        ok("process really was still running", watches.process_alive(proc.pid))
    finally:
        proc.kill()
        proc.wait()

    # A NAIVE armed_at (hand-edited or migrated state) used to raise TypeError
    # inside the fire path, wedging the watch forever instead of resuming.
    store3 = new_store(Path(td) / "c")
    w3 = arm(store3, tmp, done="never", log="run.log")
    w3.armed_at = "2020-01-01T00:00:00"          # no timezone offset
    w3.timeout_at = "2020-01-01T00:01:00"
    store3.update_watch(w3)
    check("naive timestamps still fire rather than wedging",
          asyncio.run(watches.poll_watches(store3, None)), 1)

    # A watch armed with an unreadable deadline must not wait forever.
    store2 = new_store(Path(td) / "b")
    w = arm(store2, tmp, pid=None, done="never")
    w.timeout_at = "not-a-date"
    store2.update_watch(w)
    check("unreadable deadline fires rather than hanging",
          asyncio.run(watches.poll_watches(store2, None)), 1)


# A log line is a file nobody wrote for Discord: a stray backtick would pair
# with the progress bar's and mangle the heartbeat, and an @everyone would ping.
ok("backticks in a log line are neutralised",
   "`" not in watches._sanitize_excerpt("run `foo` done"))
ok("@everyone in a log line cannot ping",
   "@everyone" not in watches._sanitize_excerpt("WARN @everyone check this"))


# ------------------------------------------------- invariants & clamping ---
print()
print("Invariants")

with tempfile.TemporaryDirectory() as td:
    tmp = Path(td)
    store = new_store(tmp)

    arm(store, tmp, done="a", label="first")
    arm(store, tmp, done="b", label="second")
    check("one watch per thread", len(store.list_watches()), 1)
    check("the newer one wins", store.watch_for_channel("chan-1").label, "second")

    arm(store, tmp, done="c", label="other thread", channel_id="chan-2")
    check("other threads are untouched", len(store.list_watches()), 2)

    # A leftover timer must not fire mid-job — cancel_wakes is what the arming
    # path calls to retire it.
    store.add_wake(prompt="old timer", channel_id="chan-1",
                   next_run_at=datetime.now(timezone.utc).isoformat())
    check("stale wake cancelled", store.cancel_wakes("chan-1"), 1)
    check("no wakes left for that thread",
          [s for s in store.list_schedules() if s.channel_id == "chan-1"], [])

    ok("has_armed_watch sees an armed thread", watches.has_armed_watch(store, "chan-1"))
    ok("has_armed_watch is false for a bare thread",
       not watches.has_armed_watch(store, "chan-nope"))

    # A multi-day timeout is HONOURED, not clamped — the ceiling moved off 24h
    # so a watch can sit on a job that legitimately runs for days.
    w = watches.build_watch(
        {"prompt": "x", "pid": None, "done": "z", "timeout": "10d", "every": "300"},
        channel_id="chan-3d",
    )
    span = (datetime.fromisoformat(w.timeout_at)
            - datetime.fromisoformat(w.armed_at)).total_seconds()
    check("a 10d timeout survives past the old 24h cap", int(span), 10 * 86400)

    # Clamping: a session asking for a wildly out-of-range timeout or a 1s
    # heartbeat still lands on the ceiling/floor.
    w = watches.build_watch(
        {"prompt": "x", "pid": None, "done": "z", "timeout": "365d", "every": "1s"},
        channel_id="chan-3",
    )
    span = (datetime.fromisoformat(w.timeout_at)
            - datetime.fromisoformat(w.armed_at)).total_seconds()
    check("timeout clamped to the ceiling", int(span), config.WATCH_MAX_TIMEOUT_SECS)
    check("heartbeat clamped to the floor", w.every_secs, config.WATCH_MIN_HEARTBEAT_SECS)


# --------------------------------------------------- restart & rendering ---
print()
print("Restart survival and rendering")

with tempfile.TemporaryDirectory() as td:
    tmp = Path(td)
    store = new_store(tmp)
    (tmp / "run.log").write_text("step 1410/3000 loss 0.0231\n", encoding="utf-8")
    arm(store, tmp, done="never", log="run.log",
        progress=r"step (\d+)/(\d+)", label="sculpt fit")

    reloaded = new_store(tmp)          # fresh process reading the same file
    w = reloaded.watch_for_channel("chan-1")
    ok("watch survives a restart", w is not None)
    check("  label survives", w.label, "sculpt fit")
    check("  progress pattern survives", w.progress_re, r"step (\d+)/(\d+)")

    body = watches.render_heartbeat(w, datetime.now(timezone.utc))
    ok("heartbeat shows the label", "sculpt fit" in body)
    ok("heartbeat draws a bar", "█" in body and "░" in body)
    ok("heartbeat shows cur/total", "1410/3000" in body)
    ok("heartbeat shows the last log line", "loss 0.0231" in body)
    ok("heartbeat fits a Discord message", len(body) < 2000)

    # No progress pattern -> still useful, just elapsed + last line.
    w.progress_re = ""
    body = watches.render_heartbeat(w, datetime.now(timezone.utc))
    ok("no pattern -> no bar", "█" not in body)
    ok("no pattern -> still shows the last line", "loss 0.0231" in body)

    # A log that has gone missing must not break the heartbeat.
    w.log_path = "vanished.log"
    body = watches.render_heartbeat(w, datetime.now(timezone.utc))
    ok("missing log still renders", "sculpt fit" in body)


# ------------------------------------------------- end-to-end arming ---
# Everything above tests the watch machinery. This drives the real production
# entry point — lifecycle.check_wake_request, the same function the runner
# calls after every turn — so the harness cannot drift from what actually
# happens when a session emits the directive.
print()
print("End-to-end arming through check_wake_request")

from types import SimpleNamespace

from bot.claude.types import Instance, InstanceStatus, InstanceType
from bot.engine import lifecycle
from bot.platform.base import RequestContext


def run_turn(store, final_text, *, branch=None, channel="chan-1", source="user"):
    msg = FakeMessenger()
    inst = Instance(
        id="q-1", name=None, instance_type=InstanceType.QUERY, prompt="p",
        repo_name="bot", repo_path=str(_ROOT), status=InstanceStatus.COMPLETED,
    )
    inst.branch = branch
    ctx = RequestContext(
        messenger=msg, channel_id=channel, platform="test",
        store=store, runner=SimpleNamespace(),
    )
    ctx.bump_wake_count = lambda: 1
    ctx.reset_wake_count = lambda: None
    ctx.bump_nudge_count = lambda: 1
    ctx.reset_nudge_count = lambda: None
    ctx.source = source
    asyncio.run(lifecycle.check_wake_request(ctx, inst, final_text=final_text))
    return msg


with tempfile.TemporaryDirectory() as td:
    tmp = Path(td)
    store = new_store(tmp)
    proc = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"])
    try:
        text = (
            "Kicked the fit off in the background.\n\n"
            f'[BOT_CMD: /watch pid={proc.pid} log="run.log" label="sculpt fit"]\n'
            "~~~watch\nPull the held-out numbers.\n~~~\n"
        )
        msg = run_turn(store, text)
        w = store.watch_for_channel("chan-1")
        ok("a real turn arms the watch", w is not None)
        check("  pid captured", w.pid, proc.pid)
        ok("  start token captured", bool(w.pid_start))
        check("  resume prompt captured", w.prompt, "Pull the held-out numbers.")
        ok("  user is told it is watching",
           any("Watching" in t for _c, t in msg.posts))

        # A /watch that cannot be armed must SAY so. Silence here is the exact
        # dead-end the feature exists to remove: the turn thinks it is being
        # watched, nothing is watching, and the thread dies quietly.
        store_bad = new_store(tmp / "bad")
        bad = ('[BOT_CMD: /watch done="finished"]\n~~~watch\nGo.\n~~~\n')
        msg_bad = run_turn(store_bad, bad)
        check("an unarmable /watch arms nothing",
              store_bad.watch_for_channel("chan-1"), None)
        ok("  but the drop is explained",
           any("couldn't arm that watch" in t for _c, t in msg_bad.posts))

        # A /wake in a LATER turn retires the watch (the session changed its mind).
        run_turn(store, '[BOT_CMD: /wake delay=60]\n~~~wake\nCheck again.\n~~~\n')
        check("a later /wake disarms the watch", store.watch_for_channel("chan-1"), None)
        check("  and leaves a timer instead",
              len([s for s in store.list_schedules() if s.resume_thread]), 1)

        # /watch outranks /wake when a turn emits both.
        store2 = new_store(tmp / "c")
        both = (
            f'[BOT_CMD: /watch pid={proc.pid} label="the job"]\n~~~watch\nGo.\n~~~\n'
            "[BOT_CMD: /wake delay=300]\n~~~wake\nGuess.\n~~~\n"
        )
        run_turn(store2, both)
        ok("/watch outranks /wake in the same turn",
           store2.watch_for_channel("chan-1") is not None)
        check("  no timer armed",
              [s for s in store2.list_schedules() if s.resume_thread], [])

        # A worktree build cannot watch — its directory may be merged away.
        store3 = new_store(tmp / "d")
        msg = run_turn(
            store3,
            f'[BOT_CMD: /watch pid={proc.pid} label="x"]\n~~~watch\nGo.\n~~~\n',
            branch="claude-bot/t-1",
        )
        check("build session refused", store3.watch_for_channel("chan-1"), None)
        ok("  and told why", any("worktree" in t for _c, t in msg.posts))
    finally:
        proc.kill()
        proc.wait()

    # A directive whose pid is ALREADY gone arms anyway (the poller fires it on
    # the next tick rather than the session waiting on nothing) — but it must
    # not be reported as a clean finish. `setsid`/`nohup` FORK when the caller
    # is a process-group leader, so `echo $!` can hand back a launcher that
    # exits instantly while the real job runs on; "finished after 0s" would
    # then have the session confidently describe output that never existed.
    store4 = new_store(tmp / "e")
    dead = subprocess.Popen([sys.executable, "-c", "pass"])
    dead.wait()
    msg = run_turn(
        store4,
        f'[BOT_CMD: /watch pid={dead.pid} label="already done"]\n~~~watch\nGo.\n~~~\n',
    )
    w4 = store4.watch_for_channel("chan-1")
    ok("already-finished job still arms", w4 is not None)
    ok("  dead-at-arm is recorded on the watch", bool(w4 and w4.pid_dead_at_arm))
    ok("  and the notice warns it may be a wrapper pid",
       any("wrapper" in t for _c, t in msg.posts))
    check("  next poll fires it", asyncio.run(watches.poll_watches(store4, None)), 1)
    fired = [s for s in store4.list_schedules() if s.resume_thread][0]
    ok("  resume prompt refuses to claim a clean finish",
       "finished after" not in fired.prompt)
    ok("  resume prompt names the wrapper-pid possibility", "wrapper" in fired.prompt)
    ok("  resume prompt still carries the instruction", "Go." in fired.prompt)

    # A LIVE pid must not be flagged — the warning has to stay rare enough to
    # mean something.
    store5 = new_store(tmp / "f")
    live = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"])
    try:
        run_turn(store5,
                 f'[BOT_CMD: /watch pid={live.pid} label="live"]\n~~~watch\nGo.\n~~~\n')
        w5 = store5.watch_for_channel("chan-1")
        ok("a live pid is NOT flagged dead-at-arm",
           w5 is not None and w5.pid_dead_at_arm is False)
    finally:
        live.kill()
        live.wait()


# ------------------------------------------- what the session waits for ---
print()
print("needs=you, the reason, and the owner ending a wait")

for written, want in (("needs=you", True), ('needs="You"', True), ("needs=owner", False),
                      ("needs=", False), ("", False)):
    got = watches.parse_watch_directive(f"[BOT_CMD: /watch pid=1 {written}]\n~~~watch\nGo.\n~~~")
    check(f"/watch {written or 'without it'}", got["asks_owner"], want)
    got = lifecycle._parse_wake_directive(f"[BOT_CMD: /wake delay=5m {written}]\n~~~wake\nGo.\n~~~")
    check(f"/wake {written or 'without it'}", got["asks_owner"], want)
ok("prose never says it", not lifecycle._parse_wake_directive(
    "This needs you.\n[BOT_CMD: /wake delay=5m reason=\"needs=you to log in\"]\n~~~wake\nGo.\n~~~")["asks_owner"])

with tempfile.TemporaryDirectory() as td:
    tmp = Path(td)
    store = new_store(tmp)
    run_turn(store, '[BOT_CMD: /wake delay=5m needs=you reason="the *label*  is not there, '
             + "x" * 300 + '"]\n~~~wake\nLook again.\n~~~\n')
    wake = store.one_shot_wakes("chan-1")[0]
    ok("a wake keeps why it waits", wake.reason.startswith("the *label* is not there"))
    ok("  on one line and cut", len(wake.reason) <= config.WAKE_REASON_CHARS)
    ok("  and that it needs the owner", wake.asks_owner)
    key = "ghp_" + "a1B2" * 9
    run_turn(store, f'[BOT_CMD: /wake delay=5m reason="{key} is not live"]\n~~~wake\nLook.\n~~~\n')
    wake = store.one_shot_wakes("chan-1")[0]
    ok("  without a key in it", "a1B2" not in wake.reason and "is not live" in wake.reason)
    ok("a wake without needs=you does not", not wake.asks_owner)

    # The re-arm of a busy thread keeps the whole row.
    wake = store.add_wake("Look.", "chan-1", datetime.now(timezone.utc).isoformat(),
                          reason="the tests", asks_owner=True, owner_started=True)

    async def busy(_channel, _prompt, *, owner_started=False):
        return "busy"

    asyncio.run(Scheduler(store, None, on_wake=busy)._fire_wake(wake))
    again = StateStore(tmp / "state.json", tmp / "results").one_shot_wakes("chan-1")[0]
    check("a busy thread keeps what the wake knows",
          (again.reason, again.asks_owner, again.owner_started), ("the tests", True, True))
    ok("  and only its time moves", again.next_run_at != "" and again.prompt == "Look.")
    check("a wake that was started now is not started twice",
          watches.start_now(store, "chan-1"), None)

    planned = "2099-01-01T14:20:00+00:00"
    store.add_wake("Look.", "chan-1", planned, reason="the tests")
    now = datetime.now(timezone.utc)
    ok("Start now on a wake", watches.start_now(store, "chan-1", now) is not None)
    wake = store.one_shot_wakes("chan-1")[0]
    check("  makes it due", (wake.next_run_at, wake.owner_started), (now.isoformat(), True))
    ok("  and says who, and when it was planned",
       wake.prompt.startswith("The owner woke you") and "2099-01-01 14:20 UTC" in wake.prompt
       and wake.prompt.endswith("\n\nLook."))
    ok("Stop waiting drops it", watches.stop_waiting(store, "chan-1") is not None
       and not store.one_shot_wakes("chan-1"))
    check("  once", watches.stop_waiting(store, "chan-1"), None)

    proc = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"])
    try:
        msg = FakeMessenger()
        arm(store, tmp, pid=proc.pid, label="test run")
        asyncio.run(watches.poll_watches(store, msg))
        ended = watches.start_now(store, "chan-1")
        asyncio.run(watches.tell_ended(msg, "chan-1", ended))
        wake = store.one_shot_wakes("chan-1")[0]
        ok("Start now on a watch wakes the session", wake.owner_started and wake.reason == "test run")
        ok("  says the job was still running", "still running" in wake.prompt and "not touched" in wake.prompt)
        ok("  and settles the watch's own message", "still running" in msg.edits[-1][2] and not msg.last_buttons)
        check("  without a second post", len(msg.posts), 1)
        ok("  the job goes on", proc.poll() is None)
        arm(store, tmp, pid=proc.pid, label="test run")
        store.add_wake("left over", "chan-1", planned)
        ended = watches.stop_waiting(store, "chan-1")
        ok("Stop waiting drops the watch and any timer", ended is not None and not store.list_watches()
           and not store.one_shot_wakes("chan-1"))
        asyncio.run(watches.tell_ended(msg, "chan-1", ended))
        check("  and says so where there was no message yet", len(msg.posts), 2)
        ok("  the job goes on", proc.poll() is None)
    finally:
        proc.kill()
        proc.wait()


# ------------------------------------------------------------- summary ---
print()
if _failures:
    print(f"FAILED ({len(_failures)}):")
    for f in _failures:
        print(f"  - {f}")
    sys.exit(1)
print("All cases passed.")
sys.exit(0)
