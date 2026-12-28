# The guard on `kill` in a session's shells

`bot/claude/kill_guard/`: `env.bash`, `guard.bash`, `wrap.bash`, `bin/`, and
`apply_env` which `core._prepare_spawn` calls. Harness:
`python scripts/test_kill_guard.py`.

## What happened

On 28 December 2026 a session cleaned up after a test. For every process that
`pgrep -f` found it looked up the parent and killed that as well:

    for p in $(pgrep -f "<the test>"); do pp=$(ps -o ppid= -p $p); kill $pp; kill $p; done

One of those processes had lost its starter. The kernel gives such an orphan to
the nearest process that adopts orphans, and for everything the user runs that is
`systemd --user`. That one stops everything when it gets a TERM. Half a second
later the desktop, the bot and every session were gone. No log line names the
sender. The time and the mechanism fit, and
`study/findings/` holds what was and was not shown.

## What it does

`kill`, `pkill` and `killall` refuse, and send nothing at all, when one of their
targets is

- the user's `systemd --user`;
- the bot, or one of the bot's parents;
- the CLI that runs this session (`CLAUDE_PID`, and the process the bot started
  above this shell, for a CLI that does not set that);
- a process group that holds one of these;
- `-1`, which is every process of the user.

The refusal says which one it was, why a parent pid is never the right target,
and what to do instead. Signal 0 only asks whether a process is there and always
goes through.

It looks at the pids and not at the text of a command, because in the accident
the pid was computed. For `pkill` it asks `pgrep` with the same filters, for
`killall` it lets the real one send signal 0 and say to whom.

## Rules that must not drift

- **When the guard breaks, the kill goes through.** Only exit status 77 means
  refused. A guard that does not parse, that is gone or that fails costs nothing
  but its protection. A session that cannot stop its own processes would be worse.
- **Two ways in, and both are needed.** `BASH_ENV` puts a function over the `kill`
  that is built into bash, which no PATH can reach. `bin/` in front of PATH covers
  `xargs kill`, `env kill`, and `pkill`: the CLI's own shell snapshot defines a
  `pkill` function after `BASH_ENV` was read, so a function of ours would be
  replaced, but it ends in `command pkill`, which is found on PATH.
- **An earlier `BASH_ENV` is still read**, through `BOT_KILL_GUARD_NEXT`. Not when it is
  this guard from another checkout, as in a worktree's code started by a session of the
  installed bot: that one replaces it. Its `env.bash` read as the next would read itself
  for ever, and every bash of the session crashed.
- **The wrapper skips every guard folder on PATH**, not only its own. A session
  that works on this repo can have two, and they would call each other for ever.
- **The names `BOT_KILL_GUARD*`, `BASH_ENV` and `PATH` are reserved in the vault.**
- **Never test it against the real ones.** The harness asks for the decision
  without sending anything, and does every real kill in a process namespace of
  its own, where the real manager and the bot do not exist. It refuses to go on
  when it is not in one. A harness that fails would otherwise repeat the accident.
- **Not in a sandboxed session** (`docs/design/session-sandbox.md`). Its shells
  have process numbers of their own, so none of these processes can be reached,
  and the same number there is some other process.

## Next to the check on the text

`bot/claude/hooks/worktree_guard.py` (`_kills_manager`, v0.102.67) was made on the same
day for the same accident. It reads a command before it runs and follows a looked-up
parent pid to a kill. The two look at different things, so both stay:

- The check on the text also refuses `systemctl --user exit` and `loginctl`, which send
  no signal this guard could see, and it refuses before anything of the command has run.
- This guard sees the pid itself. That covers a kill inside a bash script or in text fed
  to bash, a pid kept in a file or an array, a wide `pkill -f`, the bot and the
  session's own CLI as targets, and a run on the API key, which loads no hooks.

## What it is not

A speed bump for accidents, not a boundary. `os.kill` in Python, `/usr/bin/kill`
by its full path, `command kill`, `fuser -k`, `systemctl --user` and `loginctl`
all go around it. So does the `kill` built into `sh`: a bash that is started by that
name does not read `BASH_ENV`. So does a shell that replaces PATH, for `pkill` and `killall`.
The prompt of every session therefore also says it in words
(`config.BOT_CONTEXT_TAIL`): stop only the pid you started, never a parent.

One visible change: an error of the `kill` built into bash ("No such process")
now names `env.bash` where it used to name the shell.

## Looked at and not chosen

Landlock can forbid a process to signal anything outside its own domain
(`LANDLOCK_SCOPE_SIGNAL`, ABI 6). That would cover every program. It needs
`no_new_privs` (landlock_restrict_self(2), without `CAP_SYS_ADMIN`), and that
makes set-user-ID bits and file capabilities do nothing
(PR_SET_NO_NEW_PRIVS(2const)). `sudo` is set-user-ID, and rootless podman needs
the capabilities on `newuidmap`, so both would stop working in every session.

## Measured (28 December 2026, CLI 2.1.354)

In the CLI's own Bash tool with its snapshot, in a separate process namespace and
with stand-ins: a `kill` of the manager and of the CLI, `ps -o ppid= | xargs kill`
on an orphan, and a `pkill -f` that matched the manager were all refused, and a
`kill $!` of an own process worked. Do this again when the CLI changes how it
starts its shell.

Not explained: a one-line probe on a busy machine once got a bash without the function
from a `BASH_ENV` file. The same probe then went well 4000 times, and `env.bash` itself
3000 times. When that happens the kill simply goes through, as with any broken guard.
