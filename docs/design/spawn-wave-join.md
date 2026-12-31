# Spawn-Wave Join (`bot/discord/orchestrator.py`)

When a session fans work out with `/spawn`, the bot joins the whole wave back to the
parent instead of making the user do it.

**A child is finished when nothing of its own is still to come.** Its last answer being
there is not enough. Until 2026-12-29 a wave read only the newest run of a child, and the
parent was told before the directives of that answer were read. A child that ended its first
answer with `/chain` therefore counted as completed while its build had not begun: 22 of 51
children in the week before, a median of 86 minutes too early
(`study/findings/2026-12-29-a-usage-limit-cost-a-chain-its-steps-and-a-wave.md`).

## The wave

- The roster is `Instance.spawn_dispatched_thread_ids`, sealed with `spawn_wave_sealed` when
  the dispatch loop ends. **A wave is not joinable before it is sealed**, otherwise a
  fast-failing first child closes the wave while its siblings are still being created.
- A child's callback resolves the wave whose roster **contains that child**, not the newest
  wave. A parent can have two waves open at once (wave 1 resumes it, it dispatches wave 2).
- Full wave: the parent resumes by itself (`ORCH_AUTO_RESUME`, default on), bounded by the
  existing 12-wave cap since `wave_resume` does not reset it. Partial release: a "Resume
  parent" button and no wake. That tap is `callback_resume`, the owner's own act, and the
  weekly brake never holds it.

## The state of a child

Derived on every look, never stored. `_child_state` asks in this order:

1. `gone`: the bot no longer knows the thread.
2. `held`: its turn waits for the weekly brake (`docs/design/weekly-brake.md`).
3. Its last turn is over: `still_to_come.of_session` says what is ahead. Something that goes
   on by itself makes it `running`, with what it is and until when. When only the owner can end
   the wait (a phase gate, a question in a step, a release claim that did not check out, a
   question to the other machine) it is `paused`, "WAITING FOR THE OWNER". A child without a
   turn stays `pending` and gets the same note.
4. A turn or a chain of its thread is in hand in this process: `running`. An answer is saved
   before its directives are read, so a turn is only over once it lets go of the thread. A
   thread learns its session when its first turn ends, so until then nothing else says that
   the child has begun.
5. What its records say: `completed`, `failed`, `killed`, `blocked` (it asked a question),
   `running`, `pending`. A cut-off run that goes on after the restart is `running`
   (`docs/design/drain-queue.md`): the queue or its chain always ends that, it runs again or it
   counts as failed. Cancelling a held child stamps `held_cancelled_at` and makes it `killed`,
   because it leaves no record of its own.

A last turn that found nothing new (`watches.md`) is over like any other, but the state and the
answer come from the last turn that had news.

`completed`, `failed`, `killed` and `gone` are settled. `blocked` wakes the parent, which can
answer. `paused` does not: there is nothing in it for the parent to answer.

## What is still to come (`bot/engine/still_to_come.py`)

- One list for every reader: the chain (queued, being prepared, at a step, waiting for a usage
  limit or for the owner), planned retries, entries in the restart queue, a restart of the bot
  it asked for with something to do afterwards, its watches, its timers with the nudge of
  `check_wake_request`, and an open question to the other machine.
- **Read from where each thing lives, never stored and never from prose.** A second record
  could say something else than the thing itself, and reading prose to arm something has
  misfired before (`docs/design/watches.md`).
- A timer that is going off right now (`store.firing_wakes`) is its turn and no longer to
  come. A restart request without work to do afterwards is not to come either.
- `bot/app_server/capture.py` and `resting.py` answer a near question for the own app, from a
  copy. They stay apart from this and must give the same answer.
- `scripts/instances.py children` reads the same from the files on disk, without importing
  the bot (`docs/design/instance-registry.md`).

## The clocks

The sweep in `autonomy_loop` runs every ~5 minutes. It partial-releases a wave past
`ORCH_WAVE_TIMEOUT_MIN` (45; `0` waits forever), closes a fully settled wave whose last child
never called back, and silently *retires* a wave older than `_WAVE_ABANDON_HOURS` (12), which
also absorbs waves from before the join existed.

- **The timeout is for a child that is gone, not one that is slow.** It does not fire while a
  child that is still out is live (`_child_is_live`), up to `ORCH_WAVE_MAX_MIN` (6 hours; `0`
  is no ceiling). Age-only, it cut off the conductor's 3h bench children at 45 minutes on
  every wave.
- **Work is asked from memory, never from a stored status.** The runner has a process for it,
  or its thread or its chain is in hand here: a chain has no process between two of its steps.
  A stored "running" outlives the process that wrote it and would switch the timeout off for
  the very case it exists for. What waits for a moment that is sure to come is live as well,
  because its own mechanism always ends it: a cut-off run, a turn in the restart queue, work
  after a restart it asked for, and a timer or watch that is not due. Not when only the owner
  can end it.
- **One stored "running" counts, while the bot is on its way to a restart.** A chain that is
  between two steps then stops there and stays stored as "running" for the next bot, so nobody
  has it in hand (`still_to_come.waits_for_restart`, `runner.is_draining`). A two-hour wait on
  2026-12-30 released a wave whose child was only waiting. Asked at every look: a "running" that
  a crash left behind, or a restart that was called off, runs the clocks as before, and one that
  is merely put off stops no chain. The own app asks the same function and shows "after the
  restart".
- **A wait for room stops all three clocks.** That is a turn the weekly brake holds, a planned
  retry after a usage limit, and a due timer the brake keeps back, of a child or of the parent.
  It can last days and says nothing about the child. When it is over the clocks count from
  `ThreadInfo.brake_released_at`. The name is older than its use: whoever lets the turn go
  stamps it, which is the queue's releaser (`usage_gate._release_usage_entry`), the retry loop
  for every planned retry (`app.py`), the scheduler for a timer that was kept back
  (`on_released`) and the owner's own "start it now" (`taps.py`).
- **A child that waits for the owner stops no clock.** After 45 minutes the parent's thread
  says which child waits for the owner and at which step, and its report follows when it ends.

## When the parent is told

- **Last, once everything the answer asked for is in hand** (`lifecycle.parent_told_last`,
  around the end of both ways a turn finishes: `run_instance` and `query._execute_query`). Also
  when a directive raises. Not when a stop of the bot cancels the turn: that run is only cut
  off.
- **And when a chain ends or stands still**, in one line at the end of the chain runner's own
  `finally` (`chain_runner._look_at_the_wave`), not one per exit. A merge has no run of its
  own, so without it nothing would call. Not while the bot stops.
- `post_parent_callback` only says "look again". Whoever calls it still holds the child's
  thread, so the look waits until the thread is let go of (`_look_when_free`, one per child).
- **A chain that ends outside the runner calls nobody**: Done by hand, Merge, Discard, a chain
  that is given up at a restart. The sweep sees those within five minutes, in an open wave as
  well as after a release. So a path nobody thought of costs five minutes and not the report.
- The progress line ("2/3 children back") is posted only when the child that calls is settled
  itself. Otherwise every step of its chain would post one.

## After a release

- **A report that lands after its wave closed is still delivered**, once
  (`_deliver_late_child`, `Instance.spawn_late_reported_thread_ids`). No deadline is right for
  every child, and this makes a wrong release recoverable instead of lossy. It wakes the parent
  only when it was the last one out. A wave older than 12 hours gets the post and no wake.
- **It looks before it marks.** A child that has more to come has not used up its one report.
- **Only a child the release could not account for may be reported late**
  (`spawn_wave_unresolved_thread_ids`). Without that gate every later turn in a child's thread
  reads as a straggler and wakes the parent, also a chain the owner starts there by hand.
  "The release was partial" is the tempting wrong gate: a child that had failed closes its wave
  as complete, and the report of a retry that does work must still arrive.
- **What a release leaves behind is written down** (`spawn_wave_left`: child and state, for
  every child that was not settled). `release_wave` is the only writer, in the same await-free
  block as the released flag. The sweep goes over exactly those
  (`Instance.late_reports_owed`, for `LATE_REPORT_OWED_FOR`, 14 days). A child that had already
  failed is not in it and is not reported twice, and a wave from before this record has none
  and starts no turn.

## What the parent reads

- The resume prompt carries **file paths** of the full reports, not excerpts. The post for the
  owner gets the excerpts.
- **How the whole chain ended, not how its last step went** (`bot/engine/how_it_ended.py`):
  merged and as which commit, discarded, the branch waits for the owner's Merge or Discard, the
  merge failed, stopped at which step. With it the text of the end card and the reports that
  matter: first answer, build, final check. Read from the runs, the end cards, open merges and
  git. When git gives no answer it says that, and guesses nothing. The branch name on a run can
  be out of date, because a session can merge or delete a branch by hand, so git is asked first
  whether the branch is still there. A branch that is gone never "waits for the owner". On
  2026-12-29 one that a session had deleted was still named on four runs of a real thread.
- **Helper runs are nobody's turn.** `types.NOT_A_TURN` (reviewers, the end card, the judge and
  so on) keeps them out of a child's state and result. `lifecycle._NOT_A_TURN_ORIGINS` is
  shorter on purpose: those also run without holding the thread.
- A child's runs are found by its thread as well as by its session (`StateStore.work_runs`),
  because a context reset or a reviewer gives a thread more than one session.
- **The clean-up keeps what the message will name** (`state._needed_by_open_work`): the wave's
  own run and per child the first answer, the build, its final check, the newest run and the
  one that wrote the end card, while the wave is open or owes a late report. 250 newer runs can
  be there within a day.
- `_parent_reachable` wakes a parent that Discord archived by itself. One the owner closed
  stays closed.

## Questions of a child

- Blocked-child wake-ups are budgeted at `_MAX_BLOCKED_RESUMES` (4) per wave
  (`Instance.spawn_blocked_resumes`): the parent answers, the child asks again, repeat.
- `[BOT_CMD: /reply thread=<id>]` with a `~~~reply` body lets a parent answer its own blocked
  child. The target must be in this session's own dispatched ids.

## Harnesses

- `python scripts/test_orchestrator_join.py`: states, clocks, releases, late reports.
- `python scripts/test_wave_chains.py`: the real chain runner, retry loop, queue and wave
  together, with a stand-in CLI: a chain, a timer, a limit, a restart, a merge by hand.
- `python scripts/test_parent_notify.py`: when the parent is told.
