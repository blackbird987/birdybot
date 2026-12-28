"""Tests for the worktree guard hook (bot/claude/hooks/worktree_guard.py).

Runs the hook as a real subprocess, the way Claude Code does: exit 0 lets a
command through, exit 2 refuses it. Reading the main repo with ``git -C`` is
allowed, anything that could change it is not. A command that can kill the
user's systemd manager is refused too, also with ``--kills-only``. Those cases
ask the hook's own function, because a process for each of them is slow on a
busy machine. A few go through the real hook at the end.

Run: python scripts/test_worktree_guard.py
"""

from __future__ import annotations

import _bootstrap  # noqa: F401  -- relaunches under .venv if deps are missing

import getpass
import json
import os
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

HOOK = Path(__file__).resolve().parent.parent / "bot" / "claude" / "hooks" / "worktree_guard.py"
sys.path.insert(0, str(HOOK.parent))

import worktree_guard  # noqa: E402

REPO = "/srv/proj"
WT = "/srv/proj/.worktrees/t-1"

ALLOWED = [
    f"git -C {REPO} log --oneline -5",
    f'git -C "{REPO}" show HEAD:README.md',
    f"git -C {REPO} status --short",
    f"git -C {REPO} diff HEAD~1 -- a.py | head -20",
    f"git -C {REPO} rev-parse HEAD 2>/dev/null",
    f"git -C {REPO} rev-parse HEAD 2>&1",
    f"git -C {REPO} rev-list --count HEAD",
    f"git -C {REPO} merge-base HEAD master",
    f"git -C {REPO} ls-files; git -C {REPO} ls-tree HEAD",
    f"git -C {REPO} cat-file -p HEAD",
    f"git -C {REPO} describe --tags",
    f"git -C {REPO} blame a.py",
    f"git -C {REPO} grep -n 'a; b && c' -- '*.py'",
    f"git -C {REPO} for-each-ref --format='%(refname)' refs/heads",
    f"git -C {REPO} branch",
    f"git -C {REPO} branch --list 'claude-bot/*'",
    f"git -C {REPO} branch --show-current",
    f"git -C {REPO} branch --contains abc123",
    f"git -C {REPO} branch -v",
    f"git -C {REPO} worktree list --porcelain",
    f"git -C {REPO} --no-pager log -1",
    f'echo "$(git -C {REPO} log -1 --format="%h")"',
    f"base=$(git -C {REPO} rev-parse HEAD) && git diff $base",
    f"git -C {REPO} log \\\n  --oneline -3",
    f"git -C {REPO} log -3 > /tmp/log.txt",
    f"git -C {REPO}/sub log -1",
    # Not against the main repo at all.
    f"git -C {WT} commit -m x",
    "git -C /srv/other push",
    "git commit -m x",
]

REFUSED = [
    f"git -C {REPO} commit -m x",
    f"git -C {REPO} checkout master",
    f"git -C {REPO} reset --hard",
    f"git -C {REPO} stash",
    f"git -C {REPO} fetch",
    f"git -C {REPO} config user.name x",
    f"git -C {REPO} reflog expire --all",
    f"git -C {REPO}",
    f"git -C {REPO} $CMD",
    # A read chained with a write, both ways round and nested.
    f"git -C {REPO} log -1 && git -C {REPO} commit -m x",
    f"git -C {REPO} commit -m x; git -C {REPO} log -1",
    f"git -C {REPO} log $(git -C {REPO} stash)",
    f"git -C {REPO} status\ngit -C {REPO} clean -fd",
    # Options before the subcommand, and the ones that write or run something.
    f"git -C {REPO} -c alias.log='!rm x' log",
    f"git -C {REPO} -C ../proj log",
    f"git -C {REPO} diff --output={REPO}/a.patch",
    f"git -C {REPO} log -p --output a.patch",
    f"git -C {REPO} log -p --outp=a.patch",
    f"git -C {REPO} grep -Ovim foo",
    f"git -C {REPO} grep -nOvim foo",
    f"git -C {REPO} grep --open-files-in-pager=vim foo",
    f"git -C {REPO} show HEAD:a.py > {REPO}/a.py",
    f'git -C {REPO} show HEAD:a.py >>"{REPO}/a.py"',
    # branch and worktree read only in these forms.
    f"git -C {REPO} branch new",
    f"git -C {REPO} branch -v new",
    f"git -C {REPO} branch -D old",
    f"git -C {REPO} branch --list -D old",
    f"git -C {REPO} branch -m old new",
    f"git -C {REPO} worktree add ../x",
    f"git -C {REPO} worktree remove x",
    f"git -C {REPO} worktree prune",
    f"git -C {REPO} worktree",
    # Inside a string it cannot be read, so it stays refused.
    f'bash -c "git -C {REPO} log -1"',
    # The other rules are as they were.
    f"git --git-dir={REPO}/.git log",
    f"git --work-tree={REPO} status",
    f"rm -rf {REPO}",
    f"git -C {REPO} log -1; rm -r {REPO}/bot",
    f"git worktree remove {WT}",
]

# --- Killing the user's systemd manager. These are only ever text on the
# hook's stdin. NEVER run one: it would close the desktop and every session. ---
USER = getpass.getuser()
UID = os.getuid() if hasattr(os, "getuid") else 0

# The command that did it on 2026-12-28.
INCIDENT = (
    'S=$(pgrep -f "build/tests/unit/test_net_match the_match_over"); for p in $S; do '
    'pp=$(ps -o ppid= -p $p); kill $pp 2>/dev/null; kill $p 2>/dev/null; done'
)

KILLS_ALLOWED = [
    'kill 999999999',
    'kill -9 999999999 999999998',
    'kill $!',
    'kill %1',
    'kill -0 $PPID',
    'kill -0 $pid && echo up',
    'kill -s 0 $PPID',
    'kill -l',
    'kill -1 999999999',
    'sleep 5 & kill $!',
    "pkill -f 'test_net_match the_match_over'",
    'pkill -f "$PATTERN"',
    'pkill -9 -f build/tests/unit',
    'pkill -P $$',
    'pkill -P 123',
    'pkill godot',
    f'pkill -u {USER} godot',
    'pkill -u postgres',
    'killall godot',
    f'killall -u {USER} godot',
    'pkill -f systemd-run',
    "pkill -f 'systemd-run --user --scope sleep'",
    'kill -- -12345678',
    'kill -TERM -- -$PGID',
    'setsid sleep 9 & kill -- -$!',
    "kill -- -$(ps -o pgid= -p $pid | tr -d ' ')",
    'loginctl terminate-session 4',
    'loginctl list-users',
    'systemctl --user stop foo.scope',
    'systemctl --user restart claude-bot; exit',
    'systemctl --user kill foo.service',
    'ps -o ppid= -p 123',
    'ps -o pid,ppid,cmd -p 1; kill 999999999',
    'echo $PPID',
    'grep PPid /proc/self/status',
    'pp=$(ps -o ppid= -p $p); [ $pp = 1 ] && kill $p',
    "ps -eo pid,ppid,cmd | awk '$2==1 && /foo/{print $1}' | xargs kill",
    "kill $(ps -eo pid=,ppid= | awk '$2==1{print $1}')",
    'ps -eo pid=,ppid= | while read a b; do [ $b = 1 ] && kill $a; done',
    'ps --ppid 55 -o pid= | xargs kill',
    'kill $(pgrep -P $PPID)',
    'pp=$(ps -o ppid= -p 5); pp=$(pgrep foo); kill $pp',
    "git commit -m 'Guard: refuse kill $PPID and pkill systemd'",
    'git commit -m "never kill \\$PPID, or systemctl --user exit"',
    "grep -rn 'kill $PPID' docs",
    'grep -n "loginctl terminate-user" x',
    'echo "kill $PPID"',
    "rg 'pkill systemd|killall systemd'",
    "cat > n.md <<'EOF'\nDon't run kill $PPID or\nkill $(ps -o ppid= -p X)\npkill systemd\nEOF\necho ok",
    'git commit -F - <<EOF\nkill -- -1\nEOF',
    'git commit -m "$(cat <<\'EOF\'\nIt\'s a guard: (kill $PPID\nloginctl kill-user\nEOF\n)"',
    "python3 - <<'PY'\nprint('kill $PPID')\nPY",
    'ls # kill $PPID',
    "echo a << b; echo 'x",
    'man systemctl; echo --user exit',
    'timeout 5 sleep 1; kill 999999999',
    'kill $(lsof -t -p $(ps -o ppid= -p 5))',
    'systemctl --user status exit.target',
    "echo 'unclosed; kill $PPID",
    # The other columns of a line that also has a parent pid.
    "ps -eo pid,ppid,cmd | grep foo | while read -r line; do pid=$(echo $line | awk '{print $1}'); kill $pid; done",
    "info=$(ps -o pid,ppid,cmd -p 5); pid=$(echo $info | awk '{print $1}'); kill $pid",
    'ps -eo pid,ppid,cmd | while read -r line; do kill ${line%% *}; done',
    "ps -eo pid,ppid,cmd | grep foo | sed 's/^ *//' | cut -d' ' -f1 | xargs -r kill",
    'ps -eo ppid,pid,cmd | python3 pick.py | xargs kill',
    'while read a b; do [ $b = 1 ] && kill $a; done < <(ps -eo pid=,ppid=)',
    "ps -C mongo -o pid,ppid | awk '{print $1}' | xargs kill",
    "ps -ef | grep foo | grep -v grep | awk '{print $2}' | xargs kill -9",
    "ps -ef | awk '$3==1 && /foo/{print $2}' | xargs kill",
    "awk '{print $1}' /proc/5/stat | xargs kill",
    'ps -o ppid= -p 5 | xargs -I{} pgrep -P {} | xargs kill',
    'kill $(cat /tmp/job.$PPID.pid)',
    # A wrapper's option without a value, before a command that is not a kill.
    'sudo -n docker exec web kill 1',
    'env -i docker kill 1',
    'ls | xargs -r grep -n pkill systemd',
    'timeout -k 5 10 pkill -f myjob',
    'pkill -u $(id -u postgres)',
    'killall -v godot',
    "read -p 'Stop it?' x; kill $x",
    'cat > n.md <<\\EOF\nkill $PPID\nEOF',
    "cat > n.md <<'END-NOTE'\nkill $PPID\nEND-NOTE",
]

KILLS_REFUSED = [
    INCIDENT,
    'kill $(ps -o ppid= -p 123)',
    'kill -9 `ps -o ppid= -p 123`',
    'kill -TERM "$(ps -p 123 -o ppid=)"',
    'ps -o ppid= -p 123 | xargs kill',
    "ps -o ppid= -p 123 | tr -d ' ' | xargs -r kill -9",
    "ps -o pid,ppid -p 123 | awk 'NR>1{print $2}' | xargs kill",
    "kill $(ps -eo pid,ppid,cmd | awk '/foo/{print $2}')",
    'kill $(ps --format ppid -p 1 | tail -1)',
    "kill $(awk '/PPid/{print $2}' /proc/123/status)",
    'P=$(grep PPid /proc/$p/status | cut -f2); kill $P',
    "cat /proc/$p/status | grep PPid | awk '{print $2}' | xargs kill",
    'pp=$(ps -o ppid= -p $p)\nkill -9 ${pp// /}',
    'q=$(ps -o ppid= -p $p); r=$(echo $q | tr -d " "); kill "$r"',
    'ps -eo pid=,ppid= | while read a b; do kill $b; done',
    'for x in $(ps -o ppid= -p 1,2); do kill $x; done',
    'read x < <(ps -o ppid= -p 5); kill $x',
    'kill $PPID',
    'kill ${PPID}',
    'kill -9 $PPID',
    'kill -s TERM ${PPID}',
    'sudo kill $PPID',
    "bash -c 'kill $PPID'",
    'x=$PPID; kill $x',
    'sleep 1 && kill -KILL $PPID',
    "trap 'kill $PPID' EXIT",
    '(kill $PPID)',
    'echo $(kill $PPID)',
    'pkill systemd',
    'pkill -9 systemd',
    'pkill -x systemd',
    'pkill -f systemd',
    "pkill -f 'systemd --user'",
    'killall systemd',
    'killall -9 systemd',
    'kill $(pgrep -x systemd)',
    'kill $(pidof systemd)',
    'pkill -u $USER',
    'pkill -9 -u "$(id -u)"',
    f'pkill -u {USER}',
    f'pkill -u {UID}',
    f'killall -u {USER}',
    'killall -u $(whoami)',
    'pkill -KILL -U $UID',
    f'pkill --signal KILL --euid {USER}',
    'pkill .',
    'pkill -f user',
    'kill -- -1',
    'kill -9 -1',
    'kill -9 -- -1',
    'kill -s KILL -1',
    'kill -TERM -1',
    'systemctl --user exit',
    'systemctl --user --force exit',
    'systemctl --user start exit.target',
    f'loginctl terminate-user {USER}',
    f'loginctl kill-user {USER}',
    'loginctl terminate-user $USER',
    "xargs -I {} sh -c 'kill {}' < <(ps -o ppid= -p 5)",
    "ps -o ppid= -p 5 | xargs -I{} sh -c 'kill {}'",
    "ps -o ppid= -p 5 | xargs -I% sh -c 'kill %'",
    "ps -o ppid= -p 5 | xargs -n1 sh -c 'kill $1' _",
    'ps -o ppid= -p 5 | sudo xargs -r kill',
    'sudo xargs kill < <(ps -o ppid= -p 5)',
    'xargs kill <<< $PPID',
    "echo a | xargs sh -c 'pkill systemd'",
    'echo systemd | xargs pkill systemd',
    'timeout -s KILL 5 pkill systemd',
    'sudo --user bob -- kill $PPID',
    'while read a b; do kill $b; done < <(ps -eo pid=,ppid=)',
    'ps -o ppid:10= -p 5 | xargs kill',
    'ps -C mongo -o ppid= | xargs kill',
    'pp=$(ps -o ppid= -p $p | xargs); kill $pp',
    'pids=$(ps -o ppid= -p 5); pids+=" 77"; kill $pids',
    "ps -ef | grep foo | awk '{print $3}' | xargs kill",
    "kill $(awk '{print $4}' /proc/$p/stat)",
    "kill $(cut -d' ' -f4 /proc/$p/stat)",
    'pkill --inverse foo',
]
try:
    if Path("/proc/1/comm").read_text().strip() == "systemd":
        KILLS_REFUSED.append("kill 1")
except OSError:
    pass


def run(command: str, args: tuple = (WT, REPO), tool: str = "Bash") -> tuple[int, str]:
    tool_input = {"command": command} if tool == "Bash" else {"file_path": command}
    proc = subprocess.run(
        [sys.executable, str(HOOK), *args],
        input=json.dumps({"tool_name": tool, "tool_input": tool_input}),
        capture_output=True, text=True, timeout=30,
    )
    return proc.returncode, proc.stderr


def ask(command: str) -> tuple[int, str]:
    """What the hook does with a kill command, without starting it."""
    reason = worktree_guard._evaluate_bash(command, WT, REPO)
    return (2 if reason == worktree_guard.MANAGER_REASON else 0), reason or ""


def main() -> int:
    failed = 0
    with ThreadPoolExecutor(4) as pool:
        results = list(pool.map(run, ALLOWED + REFUSED))
    results += map(ask, KILLS_ALLOWED + KILLS_REFUSED)
    cases = [(c, 0) for c in ALLOWED] + [(c, 2) for c in REFUSED]
    cases += [(c, 0) for c in KILLS_ALLOWED] + [(c, 2) for c in KILLS_REFUSED]
    for i, (command, want) in enumerate(cases):
        code, err = results[i]
        ok = code == want and bool(err) == (want == 2)
        failed += not ok
        print(f"  {'ok' if ok else 'FAIL'}: {'allows' if want == 0 else 'refuses'} {command!r}"
              + ("" if ok else f" (exit {code}: {err[:200]})"))
    code, err = run(REFUSED[0])
    if "Reading it with `git -C` is fine" not in err:
        failed += 1
        print("  FAIL: the refusal says what is allowed")

    only = ("--kills-only",)
    code, err = run(INCIDENT, only)
    checks = [
        ("the hook in a worktree refuses the incident command", run(INCIDENT) == (code, err)),
        ("the hook in a worktree lets ordinary cleanup through",
         run("pkill -f 'test_net_match the_match_over'") == (0, "")),
        ("--kills-only refuses the incident command", code == 2),
        ("the refusal says why", "`systemd --user`" in err and "desktop" in err),
        ("the refusal says what to do instead", all(
            s in err for s in ("own pid", "pkill -f", "setsid", "systemd-run --user --scope"))),
        ("--kills-only allows a commit in the main repo",
         run(f"git -C {REPO} commit -m x", only) == (0, "")),
        ("--kills-only allows removing a worktree",
         run(f"git worktree remove {WT}; rm -rf {REPO}/x", only) == (0, "")),
        ("--kills-only allows an edit in the main repo",
         run(f"{REPO}/a.py", only, "Edit") == (0, "")),
    ]
    for label, ok in checks:
        failed += not ok
        print(f"  {'ok' if ok else 'FAIL'}: {label}")
    print(f"\n{'FAILED ' + str(failed) if failed else 'All passed'}")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
