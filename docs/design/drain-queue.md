# Restart queue: what waits through a reboot is never lost

While the bot drains for a reboot it starts nothing by itself, and once it is stopping it
starts nothing at all. A typed message or a button press it cannot start is saved and runs
after the restart. What still starts while a reboot only waits is under "What starts while
a restart waits".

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
- **Nothing is released before the forum map is loaded or while a drain is on**
  (`_queue_may_release`), asked again under the lock right before the entry is taken.
  Without the map no thread can be found, and the entry would be gone. The map comes from
  the state file at the start. While Discord is away an entry waits 2 minutes for it and
  then goes ahead, only when Claude can be reached (`discord-away.md`, "Who waits for what").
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
   One that was sent now (`docs/design/kill-steer.md`, "Steering") goes before the others
   of its thread. An entry carries its pictures and the person's own words along.
   One whose words were being changed is not brought in: neither the old nor the new text
   is known to be wanted, so its thread says so and offers the words back
   (`boot_recovery._give_back`). On disk its prompt is empty, so an older version of the
   bot does not send it either.

The queue is written before the two files are removed. A crash in between leaves
duplicates, which the next boot drops by id, and never a loss.

**Waiting button presses are not imported.** A queued button makes boot recovery skip
that thread's interrupted chain, because the button replays the step. One waiting press
would then cost a whole chain. Their cards say to tap again.

The threads with a queued button are read right after the import, before the releaser
can take one. A set read later would miss it and resume the chain a second time.

**What needs Discord waits for it without a limit** (`_wait_for_ready`): the "Queued"
cards, and the merge, account and resource checks. Each is started once per process, so
giving up is losing it. Interrupted chains, the resume prompt of a reboot, the verify
prompts of a deploy and the first release of this queue wait the same way for as long as
nothing can be done, and go ahead without Discord after 2 minutes (`by_itself.wait`). That
is not giving up: the work is done, and Discord gets its copy later. It gave up after a
minute until 2026-12-26, with two different causes behind it:

- 2026-12-26: a slow start. Discord limited the adding of people to pinned threads for
  over a minute, and the bot only counts as ready after the forum reconcile, which ended
  with that. Three chains and a resume prompt were dropped. `on_ready` now starts
  `_auto_follow_pinned` after the reconcile, in the background and once per process.
  Nothing that can take minutes belongs in `reconcile_forums`.
- 2026-12-06 and 2026-12-19: the Discord connection crashed at login. Nothing in that
  process connected again, so the wait never ended and the next process did the work. That
  was accepted until 2027-01-01. Now the login is tried again for as long as it takes.

A wait of a minute gives one warning, and one line when it goes on. Shutdown cancels it.

**The reboot note stays on disk until its resume is dispatched** (`data/reboot_message.json`,
`dispatch_resume`). `announce_reboot` used to delete it right after starting the wait, so
the prompt was gone when that process never got ready. It goes just before the prompt is
sent, so a prompt is never sent twice. The note holds a prompt per thread and goes with the
last of them, and a reboot ordered during the wait takes along what was not sent yet. A
note with no thread to resume is removed when it is announced. After a start that never gets ready, "back online" can be
said a second time.

**A resume looks at the chain again once it has the thread's lock.** The usage-limit retry
can come first, so on a slow start it can hold the thread first and carry the
chain on. A chain it moved, ended or paused is not resumed.

## Whose request a reboot is

A session asks for a reboot by writing a small file with a reason and a prompt for
afterwards. All of them used to write the same one, and the first turn that ended took it:
a session that asked while another one finished lost its prompt to that other thread.

**Each run has a request file of its own** (`bot/reboot_requests.py`), named after the run,
and finds the path in `$BOT_REBOOT_REQUEST`. `lifecycle.check_reboot_request` runs at the
end of a turn and takes the file of that turn. It leaves the file of a run that is still
going, because that session is not done. A file whose writer has ended belongs to that
writer's thread all the same. Nothing is read from what a session prints or runs: here
sessions often grep for that very file name, and a script that writes it would be missed.

- The thread comes from the run, never from the file. Only the old fixed
  `data/reboot_request.json` can name a thread itself. It keeps working, for a script or a
  session that knows no other way.
- A confined session, a guest and a reviewer without a shell get no path, not even one the
  bot inherited. `bot/vault.py` keeps the name from being used for a stored key.
- One request can be for several threads. The deferred file, the runner's queue and the
  reboot note carry `requests`, one entry per thread, and after the start each thread gets
  its own prompt. The fields next to it are those of the last asker with all prompts
  joined, for an older version that is started on the note.
- Each asker is told once, in its own thread, that the reboot waits.

Harness: `python scripts/test_reboot_requests.py`.

## Shutdown

`clear_reboots()` ends the drain, which is right when a reboot failed: the messages run in
the same process. When it succeeded, `hold_new_work()` follows with no await between, and
again after `stop_event.wait()` for a signal or an update. Without it a message in the last
seconds started a session that was killed with the process.

`hold_new_work()` also says that the stop is certain (`runner.is_stopping`). `is_draining`
does not: it is true as well while a reboot waits for running work, which can be cancelled.
What a run does with its own death goes by `is_stopping` only.

## What starts while a restart waits

A reboot a session asks for waits 15 minutes for a quiet moment (`REBOOT_DEFER_GRACE_SECS`)
and then begins to hold new work, a soft drain. Until 2026-12-30 it held everything, for as
long as the longest run took. The owner's own messages stood in a queue for hours.

`runner.holds(by_person)` is the one question, and `check_spawn_allowed(by_person)` asks it
for a session. What a person starts goes ahead while the reboot waits
(`ctx.started_by_person`: typed, a tapped choice or button in Discord, the app, `/bg` and
the like). It cannot hold the reboot up, because the wait has an end. A guest is a person
too. Work that starts by itself is held. A **forced** reboot (`/reboot`, the Reboot button)
holds both, as before, and once the bot is stopping nothing starts, whoever asks.

"Restart when idle" in the app is a reboot like one of a session, without a thread to go back
to and never forced. `runner.restart_wait()` says what a waiting one is at: put off, holding what
starts by itself, or going, with since when and by when at the latest.

A reboot that was put off is looked at again when a run ends. Until 2026-12-31 that was in
`lifecycle` only, which a scheduled run does not go through: when one was the last thing the
reboot waited for, it stood until its 15 minutes were over. `runner.end_task` does it too now.

Every place that asks, and what it decides:

- **Goes by who started it**: `query.on_text`, both starts in `step_spawn`, the plan check
  and its apply turn, a step-back, an end card, `cut_off.goes_on`.
- **Counts as a person**: Run now on a held entry (`taps._run_held`), Run once on a question
  from the other machine (`peer_turns`).
- **Always held**: due schedules and wakes (they stay due), the delivery of an answer from
  the other machine, the judge, and the releaser of this queue. What waits in the queue
  already waits for something else, and it is safe there through the start.
- **Goes by `is_stopping`**: retries and rescue steps inside a run, admission, and settling
  a released entry.
- **Its own rule**: a deploy the owner taps forces its reboot, so it only refuses when one is
  already in progress.

**A chain the owner taps starts its first step.** After that step the chain goes on by
itself (`ctx.chain_goes_on`), so the next one is held and `resume_interrupted_chains` runs it
after the start. `cut_off.goes_on` reads a refused step as "the next start runs it", with the
same question, so the two cannot disagree.

## A waiting restart has an end

`REBOOT_HOLD_MAX_SECS` (45 minutes) after new work was first held, everything that still
runs is stopped and goes on after the start, also what started in that time. Nothing moves
that moment: not a new run, not a second request, not a forced reboot late in the wait. The
earlier rule, "running work is never killed", came from a time when a killed run was lost.
Since v0.102.68 a run that is cut off goes on by itself, so the wait buys only convenience.

**Longer, up to `BACKGROUND_TIMEOUT_MAX_SECS` (2 hours) from that same moment**, while a stop
would lose something (`runner._would_be_lost`, looked at every 30 seconds):

- A run has a background job. The CLI starts it as its own child, so it dies with the
  session, and nothing starts it again. Two hours is the longest such a job may take.
- A commit, done, release or resolve-merge step is going on, or git work holds a repo's lock.
  Half a release needs somebody to look at it.

A `/watch` needs no extra time. It only looks at a process that lives outside the session,
it is stored, and the next bot goes on looking.

If that question itself fails the answer is "nothing", so an error cannot make the wait
endless. Both kinds of drain end what runs through one method, `runner._stop_for_reboot`: it
marks the stop as planned, sets "stopping", ends the runs, gives them a moment to be written
down as cut off, and only then clears what is left and fires the reboot.

**Nobody's run is ended for a version that does not start.** Under the launcher
`_stop_for_reboot` first asks the start check, and `app._execute_pending_reboots` asks it
again (it remembers a pass). A no clears the requests, which ends the drain: what was held
starts, and the askers hear why. Once "stopping" is set there is no way back, so from there on
neither the check nor an error in the note keeps the restart from coming (`way-back.md`).

## What a stop cuts off

On 2026-12-28 every session on the machine was stopped in the same moment as the bot. Not
one went on by itself: the bot, still waiting for running work, took each "Exit code 143"
for an ordinary failure, and a failed step clears its chain. Boot recovery relies on that
chain state and found nothing. A turn outside a chain was never resumed at all. Since then a run that a stop ends is its own ending, not a failure.

**The dying bot writes down facts, the next one decides.** `core._cut_off_by_stop` marks
the result `interrupted`. That takes a kill shape, or the bot's own `kill_all`, with the
stop certain. A kill shape nobody can explain waits up to `STOP_SIGNAL_GRACE_SECS` for the
stop first, because systemd can be quicker with the sessions than with the bot. These win
over it: a Kill or Steer, also one that lands in that wait, a reap, and both memory
endings with their wording. A turn that was finished when the signal came is finished.

**Nothing starts a run once the stop is certain.** Every retry and rescue step asks
`_stopped_before_spawning`. A run cut off before its first word has no turns, which is
what a broken account looks like, so with two accounts it would have been started again
by a bot that was about to be killed.

**`Instance.cut_off`** is empty, or `waiting` (the next start carries it on), `went_on`,
or `stopped`. After a hard crash `mark_orphans` sets it for whatever was still running,
so the two take the same way from there. `cut_off.plan` decides once per start, before
Discord starts:

- **A step of a running chain** gets no entry. The chain state still names the step, and
  `resume_interrupted_chains` runs it again.
- **Every other run** gets one entry in the drain lane, with the run's id in `continues`
  and in its `qid`, so a second start before it is released adds nothing. A direct turn is
  a `text` entry: "carry on" (`config.CUT_OFF_NOTE`) when its session holds a
  conversation, and otherwise the message itself, because there is nothing to carry on.
  A step a button, `/bg` or a retry started is a `step` entry and starts through the same
  function as that button did. It is never a `callback` entry: one of those makes boot
  recovery skip the thread's chain.
- A newer message by the same person that waits for the same thread takes "carry on" along
  and they run as one turn.
- Older than 48 hours, a thread that is gone, or a scheduled job (it has its own next
  time): it stays stopped, and the card says so.
- Read-only helpers (end card, TL;DR, judge, step-back, prompt review, peer answers) do
  not go on. The plan check belongs to its chain and starts fresh there.

Source, unattended, the weekly brake and a guest's limits come from the run, as with a
message that never started.

**At most once in a row.** A run that carries on another has `continues` set
(`cut_off.carry`). Cut off as well, it stays `stopped` and the thread says why: it may be
what stops the bot, as it was on 2026-12-28. **The bot's own restart does not count**
(`runner.stop_is_planned`): a long build would otherwise be over after the second reboot any
session asks for. `Instance.crash_cut` remembers whether an ending in the line was not
planned, and only a second such ending stops it. A signal from outside counts as unplanned,
because a session can have sent it. The rule also holds for a message that was sent
again in full. Later steps of a chain are new work and have their own turn. A phase and a
release that needs a look stay paused with Continue, any other step ends its chain, as a
failed step does.

**`waiting` always ends.** The card, the own app and a parent of a spawn wave all wait for
it, so a run left in it looks busy for good. Besides being picked up (`went_on`):

- Its turn came and nothing started, also because of an error on the way: `stopped`
  (`settle_released`, in a `finally`). Not while the bot stops, then the next start decides.
- The owner cancelled the held entry: `stopped`, and the card says that.
- Git shows that its work was done (a release with its tag, a conflict that was already
  committed): `COMPLETED` (`was_finished`). `went_on` would be wrong here, no newer run
  ever ends it.

**A run started again by a person before its turn** (Retry) leaves its entry with nothing
to carry on. `still_due` drops that entry when it comes up, and asks once more after the
thread's lock is taken. When a newer message had taken "carry on" along, only that message
runs. In the same way a later run of one request, like the fresh build after a branch that
was gone, is queued as ordinary work when a drain refuses it (`still_owed`). Named as the
cut-off run it would be dropped as already picked up.

**The same half-done work.** `chain_git._find_cut_off_build` finds the cut-off build of a
session while git still has its branch and worktree. The chain's build step, the phase loop
and `on_build` all ask it and pass it on as `chain_from`, so the build goes on over its own
uncommitted files. Without a branch or worktree it starts fresh and the thread says that.
The guard against an empty build measures such a build from where its branch left the main
branch, so commits from before the cut count. Everything that writes keeps the rule that
two runs never share a worktree.

**Phases.** A moved HEAD counts as a finished phase only when that phase's own run is
COMPLETED. Otherwise the phase runs again from its old `pre_phase_head`. The worktree and
the id of the first build are on disk from the moment the worktree exists, on the run
itself, and the phase loop takes them from there.

**Release.** The step commits a version and the tag comes later, from the merge (in
`/release` right after the run). So a second run can cut a second version, or stop on its
own half. `chain_git.read_cut_off_release` lets git decide before anything starts:

- commit and tag are there: the step is done, the next one starts;
- a commit without its tag: the chain stops and names the version, and Continue goes on
  to the merge, which sets the tag;
- uncommitted changes, or git cannot answer: it stops, and Continue runs the step again;
- clean and no release commit since the step began: it runs again.

`scan_orphan_release_commits` looks for a version without its tag at every start. It used
to look at running runs only, and `mark_orphans` had just made failures of those, so it
never found one. It now takes runs that stay stopped, and leaves the rest to the step.
Which of the two is first makes no difference.

A Done on its own runs again in every state: committing what is there is its first job,
and after a finished release commit [Unreleased] is empty, so it cuts no second version.

**Merge.** The clean-up at a start merges finished Done runs of the last day by itself. It
leaves a branch alone whose chain still runs, or both would take it. Discord dropping the
line runs that clean-up again, so this holds in the middle of a chain too: on 2026-12-29 it
took the branch between a chain's last two steps, and the release had no folder left
(`reconnect_leaves_a_running_chain_its_branch`). A merge that had
landed when the bot died is recognised by its merge commit and finished (tag, push,
clean-up) instead of merged twice. A cut-off conflict resolver goes on over the open merge
in its worktree.

**What the owner sees.** The card says that a restart cut it off and that it goes on by
itself, the own app shows it as resting ("After the restart"), and it is in none of the
lists of failures. A parent of a spawn wave does not hear of it (`waiting` and `went_on`
count as running). A resumed chain mentions whoever started it when it ends, like any
other.

## What a usage limit stops

Nothing is wrong with the work then, there was only no room for it. Until 2026-12-29 a chain
took it for a failed step and cleared its stored steps. When the limit was over the run came
back as a bare prompt whose answer nobody read, and the review, the final check and the merge
were gone. That happened to all five builds a limit stopped between 2026-12-08 and 2026-12-28.
It had worked before: `e337cf6` made a chain go on after a limit, and a later change that
folded all exits of the runner into one helper took that away without a word about it. So the
rule has a test of its own now, for whatever step the runner knows
(`scripts/test_autopilot_chain.py`): **a run with a planned retry never clears the chain.**

**The chain is only paused** (`limit_wait.hold`), at every place that asks for a cut-off run
and before anything reads the run as an answer. The steps that are left are stored already,
the one it stopped at included. The chain's meta (`bot/store/chains.py`) says the rest:
`source`, the run the step was started from, written when a step starts; `stopped_run`, the
run whose planned retry it waits for; `tries`, how many of the three automatic retries this
step has used, the planned one included; and `reason`. A pause and a restart keep them, the
next step starts with its own source and no tries. Nothing is posted, because the limit card
already names the time. An account that is signed out for a while plans the same retry, so no
text here says "usage limit" where it can be either.

**The step runs again, not its prompt.** The retry loop asks `store.chain_waiting_for(run)`
and lets the chain runner run the step (`bot/chain_again.py`), which reads what it comes back
with and goes on with the rest, also when it was the last step. A restart uses the same
function. Two things it must keep:

- **By run, never by session.** A reviewer has a session of its own. And a message typed in
  the build's session can hit the same limit, and is released first: it must not take over
  the chain and skip the step that waits.
- **From the source the meta names.** The newest finished run of the session, which a restart
  used to take, can be a message the owner typed during the wait. It has no branch and no
  folder, later steps copy theirs from the source, and all of them would run in the main
  checkout. Only a chain stored before 2026-12-29 still falls back to it.

**The stopped run is handed over as after a restart** (`ctx.cut_off_id`, `cut_off.carry`, the
branch and folder of the stopped build, git asked before a release runs again), with words of
its own (`config.LIMIT_STOPPED_NOTE`). `continues` stays empty. It means "was cut off before",
and a run that goes on after a limit must still go on after a later restart.

**Three tries for a step** (`MAX_COOLDOWN_RETRIES`), not for a run, because the plan check is
two runs. After the third the chain waits for the owner. Only the plan check fails open then,
see `docs/design/plan-check.md`.

**A planned retry that ends without a run leaves no silent chain.** Cancelled, no tries left,
an error on the way, no thread (`LIMIT_OVER`): the chain stays paused, and its thread says at
which step it waits, with a Continue button. Continue runs the step again and first takes away
a retry that is still planned, so nothing runs twice. A retry by hand goes the same way.

**What happens during the wait.** A typed message is an ordinary turn and the chain stays at
its step. Done, Merge, Discard and a new chain end it. The planned retry goes with it, in the
store's own clearing of a chain and where a new one overwrites it (`_drop_retry_waited_for`), so
no path can forget it: its prompt would run later in a branch that is gone. A planned retry of
a run only a chain can read is dropped when none waits for it (`limit_wait.drop_orphan`).

**A planned retry outlives the clean-up**, with a chain or without. It lives only on its run,
and of the finished runs only the newest 250 are kept, which was 23 hours' worth on
2026-12-29. After a weekly limit it is days away. `state._needed_by_open_work` keeps every run
with a planned retry, the runs a stored chain names, and the first build of a build in phases,
whose branch and folder the later phases take.

**A restart in between changes nothing.** Boot recovery leaves a paused chain alone, and the
retry is on the run. When the bot stops right after the limit, before the chain was paused,
the next start does that (`limit_wait.stopped_meanwhile`).

**What the owner sees.** While the retry is planned "Needs you" shows neither the chain nor
its run, and the own app shows a wait for a limit with its time and no Continue. Without one
the chain is listed with its reason (`waiting.CHAIN_REASONS`), and the app offers Continue. The
run it stands still at has failed as well, but a "Try again" there is not what the thread says
(`offers._next_step`). The parent of a spawn wave hears of it when it is over, and its clocks
stand still until then (`docs/design/spawn-wave-join.md`).

## Known limits

- A message sent in the seconds when no bot process is connected is not seen at all.
  Nothing reads the thread's history back at boot.
- A message for a thread whose interrupted chain resumed at boot waits until that chain
  ends, because the chain holds the thread for its whole length. It stays on disk.
- A new message typed while an older one for that thread still waits in the queue runs
  first.
- An entry already released when the process dies goes on like any cut-off run. The
  second time it does not.
- A message typed after the start, before the "carry on" of its thread is released, runs
  first, and "carry on" follows as a turn of its own.
- A message that was read, but whose run was not yet written down, is lost in a crash.
  So is a `/chain` whose first step had not begun.
- An automatic fix goes on, but the deploy that would follow it is lost with the process.
  Its thread says so.
- A judge that is cut off makes the whole verify step run again.
- The run that finds the only account signed out (a 401) plans no retry, so a chain it
  stops still loses its steps.
- A later phase whose worktree is gone stops the chain. It does not start over.
- What a merge set aside in the stash before a hard crash stays in the stash list.
- A logout is seen only as far as systemd does its part, see the stop order in
  `docs/design/oomd-session-scopes.md`. No real logout was tried.
- A released message that a second drain refuses is queued again, behind later ones of
  its thread.
- A run that asked for a reboot and is then cut off leaves its request on disk. The next
  turn that ends takes it, so the bot can restart once more than needed.
- A message that could not be saved is not retried. The sender is told to send it again.

Harness: `python scripts/test_drain_queue.py`. Work that was cut off is in
`python scripts/test_cut_off.py` (single turns and steps) and
`python scripts/test_cut_off_chains.py` (chains), which end a bot in every way with a
stand-in CLI (`scripts/_cut_off_world.py`) and look at what the next one starts. A limit at
every step of a chain is in `python scripts/test_limit_chains.py`, on the same small bot.
The usage lane is covered by
`python scripts/test_usage_gate.py`, the brake lane by `python scripts/test_usage_brake.py`,
the wait and the reboot note by `python scripts/test_boot_modules.py`, following threads
after ready by `python scripts/test_reconcile_forums.py`.
