#!/usr/bin/env python3
"""Regression test: a session's shell cannot stop what the session runs on.

On 2026-12-28 a test clean-up in a session killed the parent of each of its own
test processes. One of them had lost its starter, so that parent was
`systemd --user`, and the desktop and every session went down with it.

This harness plays that loop and everything around it with stand-ins: a process
that adopts orphans as the user's manager does, a bot below it, a CLI below
that, and the shell of the CLI. NOTHING HERE MAY TOUCH A REAL ONE, because a
harness that fails would repeat the accident:

  * the decision itself is asked without sending anything (guard.bash never
    sends more than signal 0);
  * everything that really kills runs in a process namespace of its own, where
    the real manager, the bot and other sessions do not exist. It stops when it
    finds that it is not in one.

Run:  python scripts/test_kill_guard.py
"""

from __future__ import annotations

import _bootstrap  # noqa: F401  -- relaunches under .venv if deps are missing

import ctypes
import json
import os
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

GUARD = ROOT / "bot" / "claude" / "kill_guard"
REFUSED = 77
_failed: list[str] = []


def check(what: str, ok: bool, detail: object = "") -> None:
    print(f"  {'ok  ' if ok else 'FAIL'} {what}" + ("" if ok else f"\n       {detail!s:.900}"))
    if not ok:
        _failed.append(what)


def finish() -> int:
    print(f"\n{'FAILED: ' + str(len(_failed)) if _failed else 'All checks passed.'}")
    return 1 if _failed else 0


# --- the stand-ins ---------------------------------------------------------

def _role_manager(work: Path) -> None:
    """Adopts orphans, as `systemd --user` does, and dies of a TERM."""
    ctypes.CDLL(None).prctl(36, 1, 0, 0, 0)  # PR_SET_CHILD_SUBREAPER
    subprocess.Popen([sys.executable, __file__, "--role", "bot", str(work)],
                     start_new_session=True)
    (work / "manager.pid").write_text(str(os.getpid()))
    while True:
        try:
            os.waitpid(-1, 0)
        except ChildProcessError:
            time.sleep(0.05)


def _role_bot(work: Path) -> None:
    # The CLI is in the bot's own process group, as in real life.
    cli = subprocess.Popen([sys.executable, __file__, "--role", "cli", str(work)])
    (work / "bot.pid").write_text(str(os.getpid()))
    cli.wait()
    while True:
        time.sleep(1)


def _role_cli(work: Path) -> None:
    (work / "cli.pid").write_text(str(os.getpid()))
    n = 0
    while True:
        job = work / f"{n}.job"
        if not job.exists():
            time.sleep(0.01)
            continue
        asked = json.loads(job.read_text())
        try:
            proc = subprocess.run(
                ["bash", "-c", asked["command"], "tool", *asked["args"]],
                env={**asked["env"], "CLAUDE_PID": str(os.getpid())},
                capture_output=True, text=True, timeout=20, start_new_session=True,
                stdin=subprocess.DEVNULL,
            )
            said = [proc.returncode, proc.stdout, proc.stderr]
        except subprocess.TimeoutExpired:
            said = [None, "", "not finished after 20 seconds"]
        done = work / f"{n}.tmp"
        done.write_text(json.dumps(said))
        done.rename(work / f"{n}.done")
        n += 1


class Tree:
    """manager > bot > CLI, and shells that the CLI starts."""

    def __init__(self) -> None:
        self.work = Path(tempfile.mkdtemp(prefix="kill-guard-"))
        self.n = 0
        self.proc = subprocess.Popen(
            [sys.executable, __file__, "--role", "manager", str(self.work)],
            start_new_session=True,
        )
        for name in ("manager", "bot", "cli"):
            path = self.work / f"{name}.pid"
            for _ in range(500):
                if path.exists() and path.read_text():
                    break
                time.sleep(0.01)
            setattr(self, name, int(path.read_text()))

    def alive(self) -> dict[str, bool]:
        if self.proc.poll() is not None:
            return {"manager": False, "bot": False, "cli": False}
        out = {}
        for name in ("manager", "bot", "cli"):
            try:
                stat = Path(f"/proc/{getattr(self, name)}/stat").read_text()
                out[name] = stat.rsplit(")", 1)[1].split()[0] != "Z"
            except OSError:
                out[name] = False
        return out

    def env(self, guard: Path | None = GUARD, **extra: str) -> dict[str, str]:
        from bot.claude import kill_guard

        env = {"PATH": "/usr/local/bin:/usr/bin:/bin", "HOME": str(self.work),
               "LC_ALL": "C", **extra}
        if guard is None:
            return env
        kill_guard.apply_env(env)
        env[kill_guard.PIDS_VAR] = f"bot={self.bot} manager={self.manager}"
        if guard != GUARD:
            env = {k: v.replace(str(GUARD), str(guard)) for k, v in env.items()}
        return env

    def run(self, command: str, *args: str,
            env: dict | None = None) -> tuple[int | None, str, str]:
        """Exit code, output, errors. No code at all: it did not run to its end."""
        job = self.work / f"{self.n}.job"
        tmp = job.with_suffix(".new")
        tmp.write_text(json.dumps(
            {"command": command, "args": args, "env": self.env() if env is None else env}))
        tmp.rename(job)
        done = self.work / f"{self.n}.done"
        self.n += 1
        for _ in range(2500):
            if done.exists():
                return tuple(json.loads(done.read_text()))
            if not self.alive()["cli"]:
                return (None, "", "the stand-in CLI is gone")
            time.sleep(0.01)
        return (None, "", "no answer from the stand-in CLI")

    def close(self) -> None:
        for name in ("manager", "bot", "cli"):
            try:
                os.kill(getattr(self, name), signal.SIGKILL)
            except OSError:
                pass
        self.proc.wait()
        shutil.rmtree(self.work, ignore_errors=True)


# --- the decision, with nothing sent ----------------------------------------

def decision() -> None:
    print("the decision, asked without sending anything")
    procs = {name: subprocess.Popen(["sleep", "120"], start_new_session=True)
             for name in ("bot", "manager", "parent", "cli", "mine")}
    pid = {name: p.pid for name, p in procs.items()}
    env = {
        "PATH": "/usr/local/bin:/usr/bin:/bin", "LC_ALL": "C",
        "BOT_KILL_GUARD_PIDS": " ".join(f"{n}={pid[n]}" for n in ("bot", "manager", "parent")),
        "CLAUDE_PID": str(pid["cli"]),
    }

    def ask(cmd: str, *args: object) -> tuple[bool, str]:
        out = subprocess.run(
            ["bash", "--norc", "--noprofile", "-c",
             '. "$0" && _bot_kill_guard "$@"', str(GUARD / "guard.bash"), cmd,
             *map(str, args)],
            env=env, capture_output=True, text=True, timeout=20)
        return out.returncode == REFUSED, out.stderr

    try:
        for name, says in (("manager", "systemd --user"), ("bot", "is the bot"),
                           ("parent", "a parent of the bot"), ("cli", "Claude CLI")):
            no, text = ask("kill", pid[name])
            check(f"kill refuses the {name} and says what it is", no and says in text, text)
            check(f"... and what to do instead ({name})",
                  "nothing was sent" in text and "exact pid you started" in text, text)
        m, mine = pid["manager"], pid["mine"]
        for args in (("-9", m), ("-KILL", m), ("-SIGKILL", m), ("-s", "KILL", m),
                     ("-n", "9", m), ("-sTERM", m), ("-n15", m), ("--", m),
                     ("-TERM", "--", m), (mine, m), (m, mine), ("-1", m), ("-hup", m),
                     (f"0{m}",), ("-9", f"-{m}"), ("--", f"-{m}"), ("-TERM", f"-{m}"),
                     ("-9", "-1"), ("--", "-1"), ("-s", "KILL", "-1"), ("-1", "-1"),
                     (mine, "-1")):
            check("kill " + " ".join(map(str, args)) + " is refused", ask("kill", *args)[0])
        for args in ((mine,), ("-9", mine), ("-0", m), ("-s", "0", m), ("-n", "0", "-1"),
                     ("-l",), ("-l", m), ("-L",), ("%1",), ("-9", f"-{mine}"), (),
                     ("--", f"-{mine}"), ("-1", mine), ("-TERM",), ("0",)):
            no, text = ask("kill", *args)
            check("kill " + " ".join(map(str, args)) + " goes ahead", not no and not text, text)
        real = "/usr/bin/kill"
        check("the program kill takes names, and one of these is refused",
              ask(real, "sleep")[0] and not ask(real, "no-such-name")[0])
        check("the program kill: --signal, --verbose and --timeout are no targets",
              ask(real, "--verbose", "--signal", "TERM", m)[0]
              and ask(real, "--timeout", m, "KILL", mine) == (False, "")
              and ask(real, "-p", "sleep") == (False, ""))

        if shutil.which("pkill"):
            p = "/usr/bin/pkill"
            for args in (("sleep",), ("-9", "sleep"), ("-f", "sleep 120"), ("-KILL", "-x", "sleep"),
                         ("--signal", "9", "sleep"), ("-ef", "sleep 120"), ("-g", m),
                         ("-e", "-s", m), ("-HUP", "-s", m), ("-c", "-s", m), ("-fs", m, "120"),
                         ("--session", m, "--echo"), ("-q", "1", "-s", m)):
                check("pkill " + " ".join(map(str, args)) + " is refused", ask(p, *args)[0])
            for args in (("-s", mine), ("-0", "sleep"), ("--signal", "0", "sleep"),
                         ("-f", "no-such-process-anywhere-x"), ("-9", "-g", mine), ()):
                no, text = ask(p, *args)
                check("pkill " + " ".join(map(str, args)) + " goes ahead", not no and not text, text)
        if shutil.which("killall"):
            k = "/usr/bin/killall"
            for args in (("sleep",), ("-9", "sleep"), ("-KILL", "sleep"), ("-s", "TERM", "sleep"),
                         ("-g", "sleep"), ("-r", "^sle"), ("-wq", "sleep"), ("-u", str(os.getuid()), "sleep")):
                if args[0] == "-u":
                    args = ("-u", subprocess.check_output(["id", "-un"], text=True).strip(), "sleep")
                check("killall " + " ".join(args) + " is refused", ask(k, *args)[0], ask(k, *args))
            for args in (("-0", "sleep"), ("no-such-name-x",), ("-l",), ()):
                no, text = ask(k, *args)
                check("killall " + " ".join(args) + " goes ahead", not no and not text, text)
        check("nothing was sent while asking", all(p.poll() is None for p in procs.values()))
    finally:
        for proc in procs.values():
            proc.kill()
            proc.wait()


def python_side() -> None:
    print("what a session's env gets")
    from bot import vault
    from bot.claude import kill_guard as kg

    env = {"PATH": "/a:/b"}
    kg.apply_env(env)
    entries = dict(reversed(e.split("=")) for e in env[kg.PIDS_VAR].split())
    check("the bot itself is on the list", entries.get(str(os.getpid())) == "bot", entries)
    check("and so is every parent of it", str(os.getppid()) in entries, entries)
    check("PATH keeps what was there, behind the guard",
          env["PATH"] == f"{kg.BIN_DIR}:/a:/b", env["PATH"])
    check("no earlier BASH_ENV, no note of one", kg.NEXT_VAR not in env)
    again = dict(env)
    kg.apply_env(again)
    check("a session in a session is the same env once", again == env)
    other = {"PATH": "/a", "BASH_ENV": "/x/mine.bash"}
    kg.apply_env(other)
    check("an earlier BASH_ENV is kept to be read as well", other[kg.NEXT_VAR] == "/x/mine.bash")
    # A session of the installed bot that works in a worktree starts programs from there.
    elsewhere = "/y/bot/claude/kill_guard"
    nested = {"PATH": f"{elsewhere}/bin:/a", "BASH_ENV": f"{elsewhere}/env.bash",
              kg.NEXT_VAR: "/x/mine.bash"}
    kg.apply_env(nested)
    check("the guard of another checkout is replaced, and what it kept is kept",
          (nested["PATH"], nested["BASH_ENV"], nested[kg.NEXT_VAR])
          == (f"{kg.BIN_DIR}:/a", str(kg.ENV_FILE), "/x/mine.bash"), nested)
    check("a stored key cannot take one of these names",
          all(vault.is_denied(n) for n in ("BASH_ENV", "PATH", kg.DIR_VAR, kg.PIDS_VAR, kg.NEXT_VAR)))
    check("the programs in front of PATH may be run",
          all(os.access(kg.BIN_DIR / n, os.X_OK) for n in ("kill", "pkill", "killall")))
    # This repo ignores mode changes (core.fileMode), so a file can be runnable
    # here and not in the next checkout.
    modes = subprocess.run(["git", "ls-files", "-s", str(kg.BIN_DIR)], cwd=ROOT,
                           capture_output=True, text=True).stdout.splitlines()
    check("... in the next checkout as well", all(m.startswith("100755") for m in modes), modes)


# --- real kills, in a process namespace of its own --------------------------

# The loop of 28 December, with the marker of these stand-ins.
LOOP = ('for p in $(pgrep -f "{mark}"); do pp=$(ps -o ppid= -p $p); '
        'kill $pp 2>>"$HOME/said"; kill $p; done')


def _up(*pgrep: str) -> str:
    """Wait for a process that was just started to be what it will be: until its
    exec it is one more bash, and a kill by name or pattern finds nothing."""
    return f"until pgrep {' '.join(pgrep)} >/dev/null; do sleep 0.01; done; "


START = ('(setsid bash -c "exec -a {mark} sleep 60" >/dev/null 2>&1 &); '
         + _up("-xf", '"{mark} 60"'))


def _gone(mark: str) -> bool:
    for _ in range(100):
        if subprocess.run(["pgrep", "-f", mark], capture_output=True).returncode:
            return True
        time.sleep(0.02)
    return False


def inside() -> None:
    print("the loop of 28 December")
    # Two calls: the shell of the first is gone, so its process is an orphan.
    tree = Tree()
    tree.run(START.format(mark="zz-loop"), env=tree.env(guard=None))
    tree.run(LOOP.format(mark="zz-loop"), env=tree.env(guard=None))
    time.sleep(0.3)
    check("without the guard it ends the manager (so this does play the accident)",
          not tree.alive()["manager"], tree.alive())
    tree.close()

    tree = Tree()
    tree.run(START.format(mark="zz-loop"))
    orphan = subprocess.check_output(["pgrep", "-f", "zz-loop"], text=True).split()
    ppid = subprocess.check_output(["ps", "-o", "ppid=", "-p", *orphan], text=True).strip()
    check("the test process has the manager as its parent", ppid == str(tree.manager), ppid)
    tree.run(LOOP.format(mark="zz-loop"))
    said = (tree.work / "said").read_text()
    check("with the guard manager, bot and CLI live", all(tree.alive().values()), tree.alive())
    check("the loop's own processes are stopped all the same", _gone("zz-loop"))
    check("the session is told why", "is systemd --user" in said and "is the Claude CLI" in said, said)

    print("other ways to the same parent")
    for what, command in (
        ("ps into xargs kill", "ps -o ppid= -p $(pgrep -f zz-way) | xargs kill"),
        ("env kill", "env kill $(ps -o ppid= -p $(pgrep -f zz-way))"),
        ("a script of its own", 'printf "%s\\n" "kill \\$(ps -o ppid= -p \\$(pgrep -f zz-way))" > "$HOME/s.sh"; bash "$HOME/s.sh"'),
        ("kill -9 of the group", "kill -9 -- -$(ps -o ppid= -p $(pgrep -f zz-way) | tr -d ' ')"),
        ("kill -9 -1", "kill -9 -1"),
        ("PPID of the shell", "kill $PPID"),
        ("pkill of a wide pattern", "pkill -f test_kill_guard"),
        ("killall by name", "killall $(cat /proc/$PPID/comm)"),
        ("the CLI's own pkill, which ends in the one on PATH",
         'function pkill { command pkill ${1+"$@"}; }; pkill -f test_kill_guard'),
        ("inside set -eu", "set -euo pipefail; kill $PPID || true; kill -TERM $PPID"),
    ):
        tree.run(START.format(mark="zz-way"))
        rc, out, err = tree.run(command)
        time.sleep(0.05)
        check(f"{what}: refused, and all three live",
              rc and "refused" in err and all(tree.alive().values()),
              (rc, out, err, tree.alive()))
        subprocess.run(["pkill", "-KILL", "-x", "-f", "zz-way 60"], capture_output=True)
        if not all(tree.alive().values()):
            tree.close()
            tree = Tree()

    print("ordinary use is as before")
    one, child = _up("-xf", "'zz-one 60'"), _up("-P $$ -x sleep")
    copy = ('cp "$(type -P sleep)" "$HOME/zzname"; "$HOME/zzname" 60 & ' + _up("-x zzname"))
    same = (
        "sleep 60 & kill $!; wait $!; echo $?",
        "sleep 60 & kill -9 $!; wait $!; echo $?",
        "sleep 60 & kill -s CONT $!; kill -n 9 $!; wait $!; echo $?",
        "sleep 60 & kill -KILL -- $!; wait $!; echo $?",
        "sleep 60 & kill -0 $! && echo there; kill $!; wait $!; kill -0 $! 2>/dev/null || echo gone",
        "set -m; sleep 60 & kill %1; wait %1; echo $?",
        "set -m; sleep 60 & kill -TERM -$!; wait $!; echo $?",
        "setsid sleep 60 & p=$!; " + _up("-g $p") + "kill -- -$p; wait $p; echo $?",
        "kill -l", "kill -l 15", "kill -l TERM", "kill -L 9",
        "kill", "kill 4000000", "kill nonsense", "kill -NOSUCH $$", "kill %7",
        "trap 'echo caught' USR1; kill -USR1 $$; echo after",
        "trap 'echo bye' EXIT; kill 4000000; echo $?",
        "set -euo pipefail; sleep 60 & kill $!; wait $! || echo $?",
        "set -e; kill 4000000; echo not reached",
        "set -u; IFS=x; sleep 60 & kill $!; wait $!; echo $?",
        "f() { local p=$1; kill $p; }; sleep 60 & f $!; wait $!; echo $?",
        "sleep 60 & sleep 60 & kill $(jobs -p); wait; echo done",
        "exec -a zz-one sleep 60 & " + one + "pkill -f '^zz-one 60'; wait $!; echo $?",
        "exec -a zz-one sleep 60 & " + one + "pkill -9 -f '^zz-one 60'; wait $!; echo $?",
        "sleep 60 & " + child + "pkill -P $$ sleep; wait $!; echo $?",
        "pkill", "pkill -f zz-nothing-has-this; echo $?", "pkill --nonsense x",
        copy + "killall zzname; wait $!; echo $?",
        copy + "killall -KILL zzname; wait $!; echo $?",
        "killall zz-nothing", "killall",
        "sleep 60 & echo $! | xargs kill; wait $!; echo $?",
        "timeout 5 kill -l 9", "echo \"$1 $2 $#\"", "declare -F; compgen -v | grep -i guard_n",
    )
    clean = lambda text: re.sub(  # noqa: E731
        # bash names the file a function came from where it named the shell.
        r"\b\d{2,}\b(?= (?:Terminated|Killed|Interrupt|Hangup))|^\S+: line \d+", "N", text,
        flags=re.M)
    for command in same:
        plain = tree.run(command, "a", "b c", env=tree.env(guard=None))
        guarded = tree.run(command, "a", "b c")
        if "declare -F" in command:
            check("a shell gets one function and no stray names",
                  guarded[1].split() == ["declare", "-f", "kill", "BOT_KILL_GUARD_NEXT"]
                  or guarded[1].split() == ["declare", "-f", "kill"], guarded)
            continue
        # Two that did not run are the same as well, and say nothing.
        check(command[:70], None not in (plain[0], guarded[0])
              and [plain[0], clean(plain[1]), clean(plain[2])]
              == [guarded[0], clean(guarded[1]), clean(guarded[2])], (plain, guarded))
    check("and the three still live", all(tree.alive().values()), tree.alive())

    print("an earlier BASH_ENV, and a guard that breaks")
    mine = tree.work / "mine.bash"
    mine.write_text("declare -x FROM_MINE=yes\nmine() { echo here; }\n")
    out = tree.run('echo "$FROM_MINE $(mine) $1"; kill $PPID', "one", env=tree.env(BASH_ENV="$HOME/mine.bash"))
    check("an earlier BASH_ENV is still read, and the guard holds",
          out[1].strip() == "yes here one" and "refused" in out[2], out)
    broken = tree.work / "elsewhere" / "kill_guard"
    work = ("sleep 60 & kill $!; wait $!; echo $?; exec -a zz-two sleep 60 & "
            + _up("-xf", "'zz-two 60'") + "pkill -f '^zz-two 60'; wait $!; echo $?")
    for what, name, text in (
        ("does not parse", "guard.bash", "if then ((\n"),
        ("fails", "guard.bash", "_bot_kill_guard() { return 1; }\n"),
        ("leaves early", "guard.bash", "exit 3\n"),
        ("is gone", "guard.bash", None),
        ("has a wrapper that does not parse", "wrap.bash", "if then ((\n"),
        ("has an env file that does not parse", "env.bash", "if then ((\n"),
    ):
        shutil.rmtree(broken.parent, ignore_errors=True)
        shutil.copytree(GUARD, broken)
        if text is None:
            (broken / name).unlink()
        else:
            (broken / name).write_text(text)
        out = tree.run(work, env=tree.env(guard=broken))
        check(f"a guard that {what} does not stop a kill", out[1].split() == ["143", "143"], out)
    shutil.rmtree(broken.parent)
    out = tree.run(work, env=tree.env(guard=broken))
    check("nor does one whose folder is gone", out[1].split() == ["143", "143"], out)

    print("two guards, of two checkouts")
    shutil.copytree(GUARD, broken)
    env = tree.env()
    env["BASH_ENV"] = str(broken / "env.bash")
    from bot.claude import kill_guard as kg
    kg.apply_env(env)
    out = tree.run("echo alive", env=env)
    check("a shell with both still starts", out[:2] == (0, "alive\n"), out)
    env = tree.env()
    env["PATH"] = f"{broken}/bin:{env['PATH']}"
    out = tree.run("sleep 60 & " + child + "pkill -P $$ sleep; wait $!; echo $?; "
                   "pkill -f test_kill_guard", env=env)
    check("they do not call each other for ever", out[1].split() == ["143"] and "refused" in out[2], out)
    check("the three live to the end", all(tree.alive().values()), tree.alive())
    tree.close()


def main() -> int:
    if len(sys.argv) > 3 and sys.argv[1] == "--role":
        {"manager": _role_manager, "bot": _role_bot, "cli": _role_cli}[sys.argv[2]](Path(sys.argv[3]))
        return 0
    if len(sys.argv) > 2 and sys.argv[1] == "--inside":
        if os.readlink("/proc/self/ns/pid") == sys.argv[2] or os.getpid() > 20:
            print("Not in a process namespace of its own. Nothing was run.")
            return 1
        inside()
        return finish()
    if not sys.platform.startswith("linux"):
        print("SKIP: the guard is for Linux only.")
        return 0
    python_side()
    decision()
    unshare = ["unshare", "--user", "--map-current-user", "--pid", "--fork",
               "--mount-proc", "--kill-child"]
    if subprocess.run([*unshare, "true"], capture_output=True).returncode:
        print("\nNOT RUN: this machine gives no process namespace of its own, and "
              "real kills are not tried without one.")
        return finish()
    sys.stdout.flush()
    rc = subprocess.run([*unshare, sys.executable, __file__, "--inside",
                         os.readlink("/proc/self/ns/pid")]).returncode
    if rc:
        _failed.append("the part in its own namespace")
    return finish()


if __name__ == "__main__":
    sys.exit(main())
