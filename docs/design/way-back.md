# The way back: a version that does not start

Since 30 December 2026 the bot goes back to its last good version by itself. Before that,
systemd started the same broken code again every ten seconds without end, and the
bot, Discord, the own app and the session that would repair it were all gone.

Three parts, each there for when the one before it misses something:

1. **The start check** (`bot/start_check.py`, `bot/restart_check.py`). Before a
   planned restart the new version is started beside the running bot, against a copy
   of the state. If it fails there is no restart.
2. **The launcher** (`scripts/way_back.py`) in front of the bot. It counts failed
   starts and goes back after three in a row.
3. **The bot's own notes** (`bot/way_back.py`). Only the bot knows whether a stop was
   meant, whether Discord is to blame, and whether a version is good.

All of it works only under the systemd unit from `scripts/claude-bot.service`.
Without it (`start.sh`, Windows, the unit from before) there is no record of the
process, `way_back.active()` is False, and everything goes as it did. The one thing
that holds everywhere is exit status 5 when no platform could be started; it was 0.

## Why a launcher and not systemd's own limit

The first idea was `StartLimitBurst` with `OnFailure=` and a small rescue unit. It
does not fit here:

- A failed `ExecStartPre` counts toward that limit. That is the wait for a disk that
  mounts late, the very reason the limit was switched off (1c3cf35).
- Exit 3 (another copy already runs) with `RestartPreventExitStatus=3` ends the unit
  as "failed", and would set off `OnFailure`.
- A second unit would have to stop, change and start the first through `systemctl`.
- A limit gives up. This has to keep trying for ever.

One launcher does it all, so there is no rescue unit.

## The launcher

- **A copy outside the checkout**, `~/.local/share/claude-bot/way_back.py`, so that no
  merge can break it. `scripts/install_unit.py` puts it there. A merge does not update
  it either: a changed launcher needs `--install` again.
- **As small as it can be, standard library only, nothing from `bot`.** The bot loads
  this file for the format of the records, never the other way round.
- **It becomes the bot by `exec`.** Same pid, so the watchdog, `NotifyAccess=main` and
  exit 3 work as without it.
- **Any error in it starts the checkout.** A launcher that is missing, empty or does not
  run is caught one step earlier: the unit asks `way_back.py ok` and starts the bot
  itself unless the answer is the word `ok`. The status alone is not enough, an empty
  file exits with 0 too.

Records are in `<checkout>/data/way-back/`, always there, whatever `DATA_DIR` says (the
install script refuses a `DATA_DIR` elsewhere):

- `attempt.json`: the start that runs now or ran last. Version, which copy, pid, boot
  id, how far it got (`started`, `ready`, `good`), planned or not, an outside cause, how
  it ended.
- `failures.json`: failed starts in a row, of one version.
- `good.json` and `<sha>/`: the last good version and its code.
- `bad.json`: the version that did not start. As long as it is there, the good one runs.
- `state-before.json`, `aside-*/`: copies of the state, see below.
- `notice.json`, `asked.json`: what the owner still has to hear, and who asked for the
  restart. A notice that could not be sent before the repair is sent after it, and says so.

By hand: `way_back.py status <checkout>` shows them, `way_back.py forget <checkout>`
makes the next start take the checkout again.

### What a version is

The commit, plus a hash of `git diff HEAD -- bot scripts pyproject.toml`. An uncommitted
edit in a doc or `TODO.md` is not another version. A commit that touches only docs is,
which costs nothing but ten new minutes. When git does not answer within ten seconds the
checkout is started and nothing is counted. If the old version is running by then, it
stays: git being slow is no repair.

### What counts as a failed start

Every end that nobody planned, of a version that is not good yet: a crash, any signal, out
of memory, the watchdog, an exit by itself. **However long it took.** A hang that the
watchdog ends takes over ten minutes, so "failed within ten minutes" would miss it every
time. Three in a row of the same version and the launcher goes back.

Not counted:

- **`ExecStartPre` failed.** The launcher never ran. `ExecStopPost` runs even then, so
  `stopped` only closes an attempt that is open.
- **Exit 3**, another copy already runs.
- **A planned stop.** The bot writes that itself, right before it goes. `data/stop_requested`
  cannot say it: systemd runs `ExecStop` after a crash too. An end by SIGTERM counts as
  planned as well, a stop can come before the bot listens for one. A frozen bot does not
  end by SIGTERM, it is killed later. A planned stop leaves the count as it is.
- **An outside cause**: no connection to Discord, a 5xx, no network. The bot writes it
  down and takes it away when it is over. It no longer ends because of one
  (`discord-away.md`), so this is now about an end for another reason in such a time. A wrong token is not one.
- **A power cut**, seen by another boot id.

### Good

Ten minutes after "Bot ready", with Discord connected. The code of that commit is then
put in `data/way-back/<sha>/` with `git archive`, and the export before it goes. Never with
uncommitted changes in the code: that could not be exported from git. Such a version stays
"not good yet", but ten good minutes set its count of failed starts back to zero, so three
crashes spread over weeks are not three in a row. A planned restart
within the ten minutes makes a version neither good nor bad.

### Once it is back

The good copy runs as long as the checkout still has the version that failed. Its own
crashes start it again, for ever. The checkout gets another chance only after a **planned**
stop and with a different version in it.

It never touches the checkout: no commit, no uncommitted change, no branch. Without a good
version on record there is nothing to go back to and the checkout is started for ever, as
before.

## Which checkout is meant

The old copy runs from `<checkout>/data/way-back/<sha>/`, with the checkout as its working
directory: `<venv>/python3 -P -m bot` and `PYTHONPATH` on the export. `-P` keeps the
working directory out of the import path. `bot/__main__.py` takes `PYTHONPATH` out of the
environment at once, or every session would import the old code.

`config.CHECKOUT_ROOT` is the checkout, also from an export; `procutil.checkout_root` reads
that from the place of the file. `.env`, `roots.json`, the default data folder,
auto-update, the deploy baselines, the merge code and the hook paths written into worktrees
come from it. `_PROJECT_ROOT` is the folder of the running code. **New code that means "the
main checkout" takes `CHECKOUT_ROOT`.** Git run inside an export acts on the repo around
it, and a hook path in an export is gone after the next good version, which blocks every
Bash call in that worktree.

## The state

- After the last save before a planned stop, a good version puts `state.json` aside as
  `state-before.json`. One that is not good yet does not: it would replace the copy from
  before it came.
- Going back copies the current files to `aside-<time>/` first, always, and nothing is
  changed before that copy is on the disk. Nothing is ever deleted there.
- The old version starts with the **current** state. Only when it cannot read that does it
  get `state-before.json`, and the message says so.
- What it left out while loading is reported by `state_notice` (`state-saves.md`).

**Exit 4, the state cannot be read** (`STATE_UNREADABLE_EXIT_CODE`): the last good version
gets to read a scratch copy of the same files (`bot.start_check --read-state`). It can: the
new version is at fault, go back at once. It cannot either: the disk or the file is, and
going back would only hide that. Then the checkout is tried for ever, as before.

## A start that never gets ready

- Since 2027-01-01 a bot without Discord is a working bot, so `StartDeadline` leaves it
  alone. The launcher did not change: such a time is still neither good nor bad.
- An own error in `on_ready` used to reach only a log line, and the bot stayed: connected
  and deaf. Now it ends the process. Discord or the network in the way is tried again after
  30 seconds.
- A loop that is alive in a bot that never gets ready: `sd_watchdog.StartDeadline` withholds
  the pings after `START_DEADLINE_SECS` (300), not counting time in which Discord cannot be
  reached. See `sd-watchdog.md`.

## The start check

`python -B -P -m bot.start_check` in a process of its own, on the code in the checkout. It
imports every module, looks up every `from bot... import name` inside functions too, loads a
copy of the state and the forum map, builds the runner and the Discord bot, and stops before
connecting. It has to find at least the projects, sessions and threads the running bot holds.

When: before any run is stopped for a restart (`runner._stop_for_reboot`), and as the first
thing in `app._execute_pending_reboots`. A pass holds for 15 minutes for the same version, so
mostly it runs once. In `_execute_pending_reboots` the requests are read **after** it, with no
await from there to the stop: one that joins during the check is taken along. When something
started meanwhile, the restart goes back to waiting. Once runs have been stopped the check can
no longer say no, and neither can an error in writing the note: those runs go on after a start.

Three outcomes:

- **Fails.** No restart. What was held starts, The Ark and the asking threads hear why, and
  the asking session gets one turn with the reason and what it had left for itself. Once per
  version, so it cannot go round in circles.
- **Could not run** (no disk space, killed from outside, the scratch folder is not in force).
  The restart goes ahead and says so: the launcher is behind it.
- **Too long** (120 seconds). The last good version does the same check. It passes: the new
  one hangs, so it fails. It takes too long as well, or there is none: could not run.

`systemctl --user restart claude-bot` skips the check on purpose. It is the way around it.

### The scratch folder, and why the working directory is not enough

The first plan was "run it in a scratch folder". That would have opened the real state. `.env`
holds `DATA_DIR=data` and is loaded with `override=True`, so an environment variable loses. An
unset value falls back to the live folder. And `config` makes its folders while it is being
imported, before any check could look.

So `BOT_SCRATCH_DATA_DIR` is read inside `config`, after both `.env` files and before
`DATA_DIR`, and wins over a relative, an absolute and a missing value. `python -m bot` refuses
to start with it set. Two locks stand behind it:

- An audit hook, in place before the first import of the bot, refuses every connection, every
  process and every write outside the scratch folder.
- The check stops before the state unless `config.DATA_DIR` lies in the scratch folder.

What either one stops is "could not run" and never "this version is bad".

## Bringing it in, and undoing it

A merge brings the code and changes nothing about how the bot is started. In the main
checkout, after the merge:

1. Try the version by hand, on a copy of the state. `exit 0` and the counts are good:

   ```bash
   repo=$PWD; d=$(mktemp -d); cp data/state.json "$d/"
   (cd "$d" && BOT_SCRATCH_DATA_DIR=$d PYTHONPATH=$repo "$repo/.venv/bin/python3" -B -P -m bot.start_check; echo "exit $?")
   rm -r "$d"
   ```

2. `python3 scripts/install_unit.py` shows the difference, `--install` writes it.
3. `systemctl --user daemon-reload`. The bot keeps running.
4. A planned restart, the usual way. The code that runs until then does this one, so it has
   neither a check nor a way back.
5. `systemctl --user show claude-bot -p ExecStart,ExecStopPost,Restart,StartLimitIntervalUSec,WatchdogUSec,NeedDaemonReload`
   and `python3 scripts/way_back.py status "$PWD"`: the attempt says `started`, then `ready`,
   and after ten minutes `good` with a last good version.

Undo: `python3 scripts/install_unit.py --undo`, `systemctl --user daemon-reload`, a planned
restart.

## What it cannot do

- **The installed packages are shared.** Both versions run in the one `.venv`. A version that
  came with an update of discord.py goes back in code only. The versions are written down with
  each good one, and the message names what differs.
- **There is no way back until one version has been good**, so not for the restart that brings
  this in.
- A version that gets ready, runs for ten minutes and is broken in some other way is good.
- What the new version already did in its short life stays done.
- The start check does not connect. An error in what Discord is asked at the start is the
  launcher's to catch.
- The start check looks up every name that is imported (`from bot.x import name`), not one that
  is only reached through its module (`x.name`). That one fails when the line runs.
- A state that both versions can read and that is wrong in what it says is not seen.

## Harnesses

`python scripts/test_way_back.py` (the unit's own command lines, with a stand-in for systemd
in `scripts/_unit_world.py`), `python scripts/test_start_check.py` (the real process against a
copy of this tree), `python scripts/test_install_unit.py`. None of them talks to systemd or
touches a real data folder. Never try it out on the live unit.
