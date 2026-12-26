# Restart queue: what waits through a reboot is never lost

While the bot drains for a reboot it starts no new session. A typed message or a
button press that arrives then is saved and runs after the restart.

Until 2026-12-22 it was saved in `data/drain_queue.json`. Boot read that file,
deleted it, and then awaited each replay in turn. A second restart, or Discord not
being ready within a minute, lost everything not yet started, and a failed reboot
threw the file away on purpose. On 2026-11-16 seven messages were waiting and the
third started ten minutes after the first, because the two before it were long.
The usage queue had the same fault and was fixed on 2026-12-07 (cb26f39), so the
reboot entries moved into that queue instead of getting a second copy of the fix.

## One file, one releaser

Everything is in `config.USAGE_QUEUE_FILE`. An entry with `lane: "drain"` is from a
reboot, one with `lane: "brake"` is an unattended start the weekly brake holds
(`docs/design/weekly-brake.md`), one without a lane is from the usage gate. `bot/replay_queue.py` owns the file
format, `UsageGateMixin._fire_due_entries` is the only thing that starts an entry.

- **An entry leaves the file at the moment it is released**, never earlier. A
  restart before that finds it where it was.
- **Nothing is released while Discord is not ready or a drain is on**
  (`_queue_may_release`), asked again under the lock right before the entry is taken.
  Before the forum map is loaded no thread can be found, and the entry would be gone.
- **One release clock.** A reboot entry goes 20 s after the last release
  (`DRAIN_REPLAY_STAGGER_SECS`), a usage entry 180 s after it, both only while a
  run slot is free. Reboot entries go first, then usage entries, then the brake
  lane, on the usage entries' interval.
- **What the weekly brake decides on is not looked at while it holds**
  (`waits_for_brake`): its own lane, and an unattended turn a reboot left waiting. So a
  held entry never blocks a typed message in its thread.
- **Order within a thread.** An entry whose thread is busy stays on disk, and so do
  the later ones of that thread. Busy is the thread's lock, or a replay that was
  released and has not ended (`_replaying_channels`): a replay edits its card and
  wakes the forum before it reaches the lock. Other threads and usage entries go on.
- **The module has no await.** The runner appends without `_usage_queue_lock`, which
  is safe only while no holder of that lock awaits between its read and its write.
- **A damaged file is moved to `<name>.corrupt-<time>`** with an error in the log. It
  used to be read as empty and then overwritten.

## Who is speaking

An entry keeps the `source` of the request that was refused. A wake replays as a wake
and keeps its unattended treatment. A typed message or a tapped choice replays as
`replay`, and so does an entry without a source (`replay_source`): by then the text is the
composed prompt, so counting it as the person's words would put it in the event log as
theirs (`docs/design/event-log.md`) and reset the spawn-wave cap a second time. Because a
`replay` can be a tapped label, it never takes the repo-command shortcut in `on_text`: a
label like "Create repo foo" must reach the session that offered it.

A brake entry keeps its `source` the same way, so its turn stays unattended. Run now on
one makes the turn attended without changing the source.

## Boot

`import_restart_entries` runs before the Discord task starts, because from then on an entry
can be released, and the first new message to wait behind a busy thread overwrites
`data/pending_prompts.json`. It brings in, in this order:

1. `data/drain_queue.json`, which only a version before this one writes.
2. Messages that were waiting behind a busy thread. They are newer than what the same
   thread had already queued, because the thread's lock is first come first served.

The queue is written before the two files are removed. A crash in between leaves
duplicates, which the next boot drops by id, and never a loss.

**Waiting button presses are not imported.** A queued button makes boot recovery skip
that thread's interrupted chain, because the button replays the step. One waiting press
would then cost a whole chain. Their cards say to tap again.

The threads with a queued button are read right after the import, before the releaser
can take one. A set read later would miss it and resume the chain a second time.

**What needs Discord waits for it without a limit** (`_wait_for_ready`): interrupted
chains, the resume prompt of a reboot, the "Queued" cards, the verify prompts of a deploy,
the first release of this queue, and the merge, account and resource checks. Each is
started once per process, so giving up is losing it. It gave up after a minute until
2026-12-26, with two different causes behind it:

- 2026-12-26: a slow start. Discord limited the adding of people to pinned threads for
  over a minute, and the bot only counts as ready after the forum reconcile, which ended
  with that. Three chains and a resume prompt were dropped. `on_ready` now starts
  `_auto_follow_pinned` after the reconcile, in the background and once per process.
  Nothing that can take minutes belongs in `reconcile_forums`.
- 2026-12-06 and 2026-12-19: the Discord connection crashed at login. Nothing in that
  process connects again, so there the wait never ends and the next process does the
  work. That is accepted.

A wait of a minute gives one warning, and one line when it goes on. Shutdown cancels it.

**The reboot note stays on disk until its resume is dispatched** (`data/reboot_message.json`,
`dispatch_resume`). `announce_reboot` used to delete it right after starting the wait, so
the prompt was gone when that process never got ready. It goes just before the prompt is
sent, so a prompt is never sent twice, and only when it is still the same note: a reboot
ordered during the wait has already written its own. A note with no thread to resume is
removed when it is announced. After a start that never gets ready, "back online" can be
said a second time.

**A resume looks at the chain again once it has the thread's lock.** The usage-limit retry
does not wait for Discord, so on a slow start it can hold the thread first and carry the
chain on. A chain it moved, ended or paused is not resumed.

## Shutdown

`clear_reboots()` ends the drain, which is right when a reboot failed: the messages run in
the same process. When it succeeded, `hold_new_work()` follows with no await between, and
again after `stop_event.wait()` for a signal or an update. Without it a message in the last
seconds started a session that was killed with the process.

## Known limits

- A message sent in the seconds when no bot process is connected is not seen at all.
  Nothing reads the thread's history back at boot.
- A message for a thread whose interrupted chain resumed at boot waits until that chain
  ends, because the chain holds the thread for its whole length. It stays on disk.
- A new message typed while an older one for that thread still waits in the queue runs
  first.
- An entry already released when the process dies is treated like any interrupted run.
- A released message that a second drain refuses is queued again, behind later ones of
  its thread.
- There is one reboot note. A reboot ordered while the resume prompt of the last one is
  still undelivered overwrites it. If Discord gets ready before that process ends, the
  older prompt is still sent, otherwise only the newer one is.
- A message that could not be saved is not retried. The sender is told to send it again.

Harness: `python scripts/test_drain_queue.py`. The usage lane is covered by
`python scripts/test_usage_gate.py`, the brake lane by `python scripts/test_usage_brake.py`,
the wait and the reboot note by `python scripts/test_boot_modules.py`, following threads
after ready by `python scripts/test_reconcile_forums.py`.
