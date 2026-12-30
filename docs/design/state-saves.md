# State saves

How `data/state.json` is written and read, so that a power cut, a crash or a
damaged file costs at most the last moment and never the whole state. Code:
`bot/store/state.py`, the helpers in `bot/fsutil.py`, the message in
`bot/boot_recovery.py` (`post_state_notice`).

## What was wrong

- A save wrote a temp file and renamed it, but never forced it to the disk. After
  a power cut the new name can stand on an empty file.
- The loader met a file it could not read by starting with nothing, and the first
  save wrote that nothing over the real one. The backup was there and nobody read it.
- One value an older version does not know (a status, an origin) counted as "the
  file does not read", so going back a version could cost everything as well.
- Reading a changed file filled the fields one by one, so a failure halfway left
  half of each in memory.

## Reading at the start

`StateStore._load`, in this order:

1. `state.json`, strictly: every record has to read.
2. `state.bak`, strictly.
3. The newest of the two that parses, without the records that do not read.
4. None of these: `StateUnreadable`, and the bot does not start.

**Strict first**, because what a record that does not read stood for is a guess.
An older whole copy is a state the bot really was in. Leaving records out only
comes up when both copies have a bad one, which is what going back a version
looks like.

No file at all, neither of the two, is a first start and gives an empty state.
`state.json` missing with a `state.bak` next to it is not a first start. A file
with no repos and no sessions key (`{}`) was not written by the bot: `state.json`
like that counts as damaged as soon as there is a `state.bak`, and a `state.bak`
like that is never used.

- **All of it is read before anything in memory changes** (`_read_fields`, then
  `_adopt`). The same goes for `reload_if_changed`: an outside edit that does not
  read leaves memory as it was.
- **The damaged file is kept** as `state.json.corrupt-<time>`. It is only moved
  away when the backup takes its place, so a crash in between finds
  `state.json` missing with a copy, and heals. When `state.json` itself is used
  without its bad records it is linked and not moved. If the damaged file cannot
  be kept, the bot does not start.
- **Counters jump by 1000** after going back to the backup. Numbers given out
  after the copy was made are in branch names and threads already.
- **The Ark is told once**: which copy, how old, what was left out, what the
  damaged file is called. The notice is in the state itself (`state_notice`) and
  goes only after the message landed, so a start without Discord does not lose it.
  The 60 second loop tries again, and gives a send 30 seconds: it is also the loop
  that saves.

### Not starting

One critical line in `bot.log` says which file has what wrong with it, nothing on
disk is changed, and the process ends with status 4. That status is not in the
unit's `RestartPreventExitStatus`, so systemd tries again every ten seconds and the
bot is back by itself once a readable file is there. Moving both files away starts
with nothing, which is a decision for a person and never the bot's.

When the version that cannot read the state is a new one, the launcher first lets the last
good version look at a copy of it. That one can read it: it runs instead, with the same
files. It cannot either: everything stays as described here (`way-back.md`, "The state").

## Writing

Temp file, `fsync`, rename, `fsync` of the folder. A failure at any point leaves
the old file, removes the temp file and marks the store dirty, so the next tick
tries again.

**The backup** is a hard link to the file about to be replaced. It is refreshed by
the 60 second loop only, and only from a file this store wrote or read
(time and inode are compared). A file somebody else put there may be the damage
the backup is for.

**One thread writes** (`state-writer`), from just before Discord starts until the
shutdown. Its rules:

- The snapshot is made on the event loop, so it is one moment and never a mix.
  Only the disk part is in the thread. All of the disk part: writing on the loop
  and forcing in the thread still held the loop for up to half a second.
- Only the newest waiting snapshot counts, an older one is dropped. One that owed a
  backup hands that on.
- Snapshots are numbered, and an older one never lands on a newer one.
- The locks can be taken again by the thread that holds them, because the
  Ctrl+Break handler saves on top of whatever the main thread was doing.
- A save that waits gives the one before it 10 seconds, then gives up and leaves the
  store dirty. Its own write takes as long as the disk does. The shutdown waits
  those 10 seconds off the loop, and if the thread is still busy then, later saves
  give up at once.
- Before the thread starts and after it ended, a save is written by its caller. So
  scripts and tests that make a store have no thread.

## Who waits

`save()` returns before the disk has it. `wait=True` returns after the attempt: a
write that failed is logged and tried again at the next tick, and the caller goes on,
because a full disk must not stop the bot from answering. It is for a caller whose next step cannot be taken back and would happen twice, or be lost,
without this save:

- `put_app_send` and `put_snooze`: the app gets its answer after it. A close from the app
  is in that same save, with all its marks, and so are several sessions put off at once,
  a pin, or a name with the title it replaces
- `AppClosing.undo_close`: the app says it is undone, and without the save a restart would
  close it after all
- `cut_off.carry` and `taken_over`, `limit_wait.take_up`, the planned retry in
  `app.py`: a run would start a second time
- a run in `query.py` that no person started just now: a message that waited in a
  queue file or a wake has left that file already
- `orchestrator.release_wave` and `_deliver_late_child`: a parent would be told twice
- `peer_questions.mark_running`: a question would run twice
- the worktree path in `runner/core.py`: says where a cut-off build goes on
- the two saves of the Ctrl+Break handler, the last save of the shutdown, the save
  after going back to a copy, and clearing the notice

`critical=True` still means "now and not at the next tick", without waiting. A new
caller that waits stands still on the event loop for as long as the disk takes, so
it needs a reason like the ones above.

**What a hard kill or a power cut can lose** is a save that is still on its way:
usually some tens of milliseconds, about a second and a half on a very busy disk.
What only marks the store dirty can lose up to 60 seconds, as before. A normal stop
or restart loses nothing.

## The numbers

Measured on one nvme disk with btrfs, a made-up state of 4 MB, in milliseconds as
usual / 95th percentile / worst. Again with `scripts/bench_state_save.py` (scratch
folder, about a minute). The finding is
`study/findings/2026-12-30-forcing-the-state-to-disk-costs-tens-of.md`.

- What a save holds the loop for with the thread: 17 / 27 / 33 idle, 14 / 18 / 20
  busy. That is making the JSON.
- The same without the thread: 30 / 46 / 65 idle, 38 / 71 / 72 busy, and up to 337
  in an earlier run.
- `wait=True`: 35 / 47 / 53 idle, 31 / 61 / 66 busy.
- On disk after the caller went on: 55 / 251 / 266 idle, 33 / 71 / 357 busy, and up
  to about 1400 in an earlier run.

## Other files

`atomic_write_text` and `atomic_write_json` force to the disk as well, which covers
the queue files, the waiting prompts, the paired devices and the rest that goes
through them. A `pending_prompts.json` that is valid JSON but not a list is set
aside like one that is not JSON. `scripts/schedule.py` writes through the same
helper and refuses a state it cannot read.

Left as they are:

- `bot/claude/sandbox.py` (`_replace_file`): git's own pointers. Git does not force
  the loose objects they lead to either, so forcing only the pointer gains nothing.
- `runner/session_files.py`: a copy, the source stays.
- `bot/test_webhook_gate.py`, `hooks/test_mutex.py`: worth minutes at most.
- `bot/store/picture_store.py`: a picture and not state.
- `lifecycle.py`: renames a note.
- `bot/vault.py`, `bot/claude/session_index.py`: force to the disk already.
- `scripts/migrate_to_linux.py`: ran once.
- `app._write_reboot_msg_and_relaunch`: writes the reboot note with a plain write. A
  power cut there loses the "I am back" message and nothing else.
- `history.clear_branch` rewrites the history on the loop. A thread would race with
  the lines being added. Forcing it costs about 10 to 20 ms on 27 MB.

## Harnesses

`scripts/test_state_recovery.py` (every damaged start, the thread, the kill in
between), `scripts/test_state_backup.py`, `scripts/test_state_reload.py`,
`scripts/test_state_roundtrip.py` (a new field has to be in it),
`scripts/test_fsutil.py`.
