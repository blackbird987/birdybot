# Watches — event-triggered self-wake (`bot/engine/watches.py`)

A self-wake is a timer; a **watch** is the same wake with an *event* as its
trigger. A session that starts a long detached job arms one instead of guessing
a delay, and the thread stays visibly busy until the job actually ends.

- Directive (parsed post-turn, same rules as `/wake` and `/spawn`):
  ```
  [BOT_CMD: /watch pid=959988 log="artifacts/run.log" label="sculpt fit" progress="(\d+)/(\d+) frames" every=120 timeout=6h]
  ~~~watch
  The sculpt fit finished. Read the tail of artifacts/run.log, ...
  ~~~
  ```
  Capture the pid when launching: `setsid nohup ./job.sh > run.log 2>&1 < /dev/null & echo $!`
- Triggers: `pid=` (process gone) or `done=` (regex appears in the log tail).
  At least one is required, plus a non-empty body — otherwise nothing is armed.
  `timeout=` is a safety net, never the plan.
- **A timer may be days long.** Both ceilings — `/wake delay=` and `/watch
  timeout=` — are 30 days, not the 24h they were until 2026-09-08. Nothing else
  in the path had to change for that: a wake is an ordinary one-shot schedule,
  polled on the same 30s tick, persisted and never pruned, so its distance out
  was only ever the clamp's business. It is still bounded because a wake firing
  weeks later resumes a session whose CLI transcript may have been cleaned up by
  then — the runner recovers from "No conversation found" by running fresh, but
  the thread loses its history.
  Both directives share **one** duration grammar (`45s`/`90m`/`6h`/`3d`/`2w`, a
  compound such as `2h30m` or `1d 6h`, or a bare number of seconds), and so
  does the chip that renders them back. It
  lives in `bot/textutil.py` rather than next to `/watch`, because the chip
  renderer is in `bot.platform`, upstream of `bot.engine`, and a leaf module is
  the only home all three can import without closing a cycle. It is anchored, so
  `3days` falls back to the caller's default instead of parsing as its `3d`
  prefix. Before it was shared, `delay=3d` hit an `int(float(...))` and became
  the 180-second fallback in silence — the failure any new spelling here must
  not reintroduce.
  A compound takes whole numbers, each unit at most once, largest first
  (`30m2h`, `2h2h`, `2h30` and `1.5h30m` are unreadable). Read a duration key
  with `textutil.directive_duration`, never from `directive_kv`: that ends an
  unquoted value at the first space, so `delay=2h 30m` became 2h and `delay=2
  hours` became two seconds.
- **A duration that could not be read is said out loud.** The directive still
  arms with the default, and the one confirmation message names the value as
  typed and what is used instead (`textutil.unreadable_duration_note`). A key
  that was not written gets no notice. This covers `/wake delay=` and `/watch
  timeout=`/`every=`. `/schedule` and `scripts/schedule.py` read the same
  grammar without spaces, require a unit, and refuse what they cannot read.
  `/schedule every` also refuses seconds and anything under a minute.
- **Only an explicit directive arms a watch.** Heuristic wake-arming was ripped
  out twice for firing on prose that merely *discussed* a job — don't reintroduce
  it here.
- PID reuse is defended by capturing field 22 of `/proc/<pid>/stat` (start time)
  at arm time; a mismatched token reads as "gone", not "still running". Zombie
  (`Z`) also counts as finished.
- Firing does **not** add a second resume path: the poller calls
  `store.add_wake(..., next_run_at=now)`, so a tripped watch becomes an ordinary
  due wake and inherits the runaway cap, busy re-arm and unattended-turn nudge.
- One thing per thread: `add_watch` supersedes an existing watch, arming a watch
  calls `cancel_wakes`, and arming a `/wake` deletes an armed watch.
- **`cancel_wakes` leaves a nudge alone.** A nudge from `config/nudges.json` is a planned
  start of the same thread, but nobody armed it from there. Until 2026-12-28 arming a watch
  deleted it until the next restart.
- **`needs=you` on `/wake` and `/watch`** says that only the owner can end this wait, a
  login for example. It is saved as `asks_owner`, and the own app then keeps the session in
  the owner's list and not under "Waiting". Any other value counts as not written, and
  nothing is read from prose.
- **The own app can start a wait early or end it** (`watches.start_now`, `stop_waiting`).
  The app names the wake or the watch it showed, so a tap on one that was replaced does
  nothing. An early start goes through the scheduler's next tick like any other, says in
  the prompt that the time was not reached, and counts as the owner's own start
  (`owner_started`), so the weekly brake lets it through. Ending a watch does not touch the
  job. A nudge is not a wait, so it offers neither.
- Busy indication while it waits: the `active` forum tag is retained
  (`bot/discord/tags.py`), the 💤 idle prefix is suppressed (`bot/discord/idle.py`),
  and one heartbeat message **edits itself in place** (never re-posts — thread
  name edits are rate-limited, message edits are not) with a progress bar,
  elapsed time, log path, last log line and a "Stop watching" button
  (`watch_stop` in `bot/discord/interactions.py`).
- Persisted in `data/state.json` under `watches` / `watch_counter`, so a watch
  survives a bot restart. Polled by `Scheduler._check_watches` each 30s tick.
- Knobs: `WATCH_*` in `bot/config.py`. Harness:
  `python scripts/test_watch.py`

## Every due row on its own (`bot/scheduler.py`)

Until 2026-12-30 the scheduler awaited the whole turn of a wake or a schedule before it
looked at the next one, and at no watch in that time either. It was a stated tradeoff: a
turn that is still going cannot be started twice that way. On 30 December the wake of one
project's night work ran for hours, and two wakes of other threads, due since 05:44 and
05:54, waited for it.

- **Each due row is a task.** `_in_flight` names the rows on their way, from before the
  task runs until the row is settled, so no look starts one twice. `store.firing_wakes`
  stays what the rest of the bot reads: this wake's turn is going on.
- **Asked again before each start**: a waiting restart, the weekly brake, a free slot
  (`usage_slot_free`), and at the very end, with no await after it, whether the row is
  still there and still due. A row that has to wait stays due, there is no second list.
  The owner's "Start now" skips the brake and the slot, as a tap does everywhere.
- **5 seconds between two starts** (`SCHEDULE_START_STAGGER_SECS`), not the 180 of the
  retries after a usage limit: those spread a whole backlog over a fresh window, this only
  keeps a handful of rows from spawning in the same second.
- **A row is settled as it is now, not as it was at the start.** The state file is read
  again at every look, so writing the old object back would undo an edit or bring back a
  schedule that was deleted during its run.
- **A thread that is taken answers "busy"**, and the wake tries again a minute later
  (`app._self_wake`). Taken is a running turn, the thread's lock (a chain between two
  steps holds only that), or another wake that has not reached the lock yet.
- **A plain schedule counts as a task**, so a restart waits for one that still waits for
  its slot. One whose run raises is settled as failed. It used to stay due and start
  again at every look.
- **A stop starts nothing more and cancels nothing.** The shutdown waits for these turns
  like for any other and then ends them as cut off. Cancelling would settle a wake whose
  turn had not begun, and it would be gone. A plain schedule that is cut off stays due.

Harness: `python scripts/test_scheduler_tasks.py`

## The owner's schedules

What the page Settings shows and changes (`bot/engine/schedules.py`, the taps in
`bot/discord/app_schedules.py`). Only rows without a `label` and without a `resume_thread`:
a nudge is put back out of `config/nudges.json` at every start, so it can only be seen, and a
wake belongs to its session.

- **What an earlier version does not know is in a key of its own** (`schedules`, next to
  `forum_projects`), by the id of the row: a pause, a clock time, how the last run went, which
  device made it. A field on the row would be dropped by an older version.
- **A pause switches the row off in the store as well**, so an older version leaves it alone
  too. Going on counts from now and never catches up. One that was meant for one moment, and
  that moment is over, asks for a new one.
- **A clock time is a row of a day or a week**, `is_recurring` with 86400 or 604800, so an older
  version falls back to an interval. The next time is worked out from the weekdays and the
  wall clock in the owner's zone, never by adding 24 hours: that walks an hour with summer
  time. The record is what counts, and at every start it sets the row right.
  `recalculate_next_runs` leaves these rows alone.
- **A time that was missed because the bot was away** runs once when that was less than 12 hours
  ago, and else waits for the next one. A row the brake holds stays due.
- **Run now** is something the owner asked for: the brake does not hold it, it always tells
  how it went, and while a restart waits it follows `runner.holds` like any tap. It leaves
  the times of the row alone, except that a row that was due already is settled by it, or the
  same work would run twice. Two at once is refused.
- **A run now that a restart cut off** is said in the list and does not start by itself.
- **"Run again" on the notice of a failed one is the same call.** It is offered as long as the
  row exists, also for a paused one, and the notice goes when a run went well and not at the tap.
- **The text goes past the secret door before it is kept**, and one with something like a key in
  it is refused whole.
- **Read only means the edit tools are closed.** The shell stays open for the owner, as in every
  session in explore mode, so the app says "It may read, not change files" and no more.
- `/schedule` keeps taking the active project, and its `at` stays UTC.

Harness: `python scripts/test_schedules.py`, `python scripts/test_app_schedules.py`

### A job on this machine: one background call first, a watch for the rest

A job started with the Bash tool's `run_in_background` needs no watch. Measured
on CLI 2.1.354: it goes on after the turn's first `result`, the CLI stays alive,
and when the job ends the model is woken in the same session and a second
`result` follows. The runner waits for that (`docs/design/orphan-safety-net.md`).

- With no `timeout` the CLI stops the job after exactly 10 minutes. An explicit
  one may be up to 7200000 ms, two hours. The runner's own wait follows that
  limit, so nothing else cuts it short.
- A watch is for what that cannot cover: longer than two hours, or a job that
  must outlive the session. `/watch` and `/wake` stay refused in a worktree
  build, so there the background call is the only way.
- What is not a way to wait: a `sleep` or `until` loop, `tail --pid`, or a look
  at the log every few minutes. In the 30 days to 2026-12-25 there were 239
  chains of three or more such waits, about 250 hours of sessions sitting on a
  job. In about half of them the job was already a background call that would
  have woken the session, in the other half it was detached with `nohup` or
  `setsid`. The instructions still said that a background job dies with the
  turn, which stopped being true on 2026-11-04. They say the above since
  2026-12-25.
- Wording alone does not finish this. In the replays it took the loops from
  every run to one in five on the cases it was written on, and only to nine in
  ten on two it had not seen
  (`study/findings/2026-12-25-new-waiting-instructions-helped-where-tuned-hardly-elsewhere.md`).
- `UNATTENDED_TURN_PROTOCOL` and the promise nudge still say that the process
  exits with the turn. They were not part of the measurement and were left.
- `scripts/replay_ab/points.py` measures how often a session does this, by
  replaying the moment. Run it before and after touching the wording of
  `WAKE_GUIDANCE`, "Continuing after your turn" or build rule 4 in
  `bot/config.py`.

### A promise to report back is nudged, never auto-armed

`lifecycle.check_wake_request` is where a finished turn is judged, and a turn
that armed nothing has three possible endings:

- **Unattended dead-end** (a cooldown retry or self-wake fire with no
  `[TURN_COMPLETE]`) → `_nudge_or_stop` re-invokes it.
- **A false claim** ("Self-wake queued (~4 min)") with no directive parsed →
  notice only, `claims_self_wake`.
- **A bare promise** ("I'll report back when the tests finish") → since
  2026-08-31, `promises_continuation` + `_promise_nudge` re-invoke the session
  once with `_PROMISE_NUDGE_PROMPT`. Before that it fell through to "ended
  cleanly" and the thread died holding a promise nothing could keep.

It **nudges rather than arms** on purpose. `WAKE_PROMISE_RE` is the name a
deleted predecessor held: it *scheduled* a 3-minute wake off this same prose
and fired phantom re-checks on text that merely discussed a build. Re-invoking
the session keeps "only an explicit directive arms anything" true, and puts
the decision where the pid, the log path and the real duration are known. A
false positive therefore costs one turn that answers `[TURN_COMPLETE]`.

The detector has to survive this repo describing itself. Every guard in
`WAKE_PROMISE_RE` exists because a sentence in these docs, a review report or
a result file tripped it: a bare participle needs "in the background", that
participle needs a first-person subject or a clause start (so "the scheduler
is polling in the background" is prose, not a promise), a subjectless wait is
rejected after "is/are/was/were/to", and the first-person contractions require
their apostrophe — optional, and "id", "ill" and "im" read as "I'd", "I'll"
and "I'm". Any new alternative must be checked the same way, against the
archived result files rather than against invented examples.

The nudge stands down whenever the thread already has something to resume it
(an armed watch, a pending wake — which is how a tripped watch looks —, a
worktree build, a context-exhausted session), shares `MAX_CONSEC_NUDGES` and
one body (`_nudge_once`) with the unattended nudge so the two can't ping-pong
or drift, and loses to the claim notice when both would fire.

"Pending" means armed for *later*. `Scheduler._execute_wake` awaits the
resumed turn and deletes the row in its `finally`, so during a wake-sourced
turn the wake still in the store is the one being consumed —
`_thread_has_pending_wake` discounts it. Counting it would silence the nudge
for the likeliest case there is: a watch trips, the job is still running, and
the resumed turn promises to report back again. `eval._check_unarmed_promise` counts recurrences and
attributes them to `WAKE_GUIDANCE`, so `/evals` names the block that was
supposed to prevent it.
Harness: `python scripts/test_wake_promise_nudge.py`

### Images and pages that did not post reach the session

`images.deliver_images` posts a turn's `[BOT_CMD: /image]` pictures after the
turn has ended, so a refused or failed upload used to reach only Discord: the
session's reply said the picture was there, and its next turn believed it
(2026-11-18, several GIFs and "batch upload limit reached"). Two changes:

- The batch limit is gone as a reason to drop anything. `pack_messages` splits
  the images across messages under `MAX_MESSAGE_BYTES` and `MAX_FILES_PER_MESSAGE`;
  only a file over `MAX_IMAGE_BYTES` on its own is refused for size.
- `deliver_images` returns its failures and both callers hand them to
  `check_wake_request(troubles=)`. The note (`images.trouble_note`) rides
  on whatever resumes the thread next, so it never takes the one wake slot from
  something already armed: this turn's watch or wake, else a watch or wake an
  earlier turn armed (folded into its prompt). Only when nothing would resume
  the thread (a watch this turn wrote but the bot refused counts as nothing)
  is the session re-invoked, through `_nudge_once`, so it shares
  `MAX_CONSEC_NUDGES` with the other nudges and a file that keeps failing stops
  after the cap. A promise or an unattended dead-end in the same turn is
  answered in that same nudge. The one path that drops the note is the
  runaway cap, which stops the thread on purpose. A worktree build is never re-invoked; the user
  gets a notice instead.

`pages.deliver_pages` (`/page`) takes the same road, and both share one note. A page can also
arrive with something to say about it: the filter hid something in it, its picture is not
with it, or it loads something from elsewhere. That names the place and never the value. It
comes once: a turn that was itself started by such a note hears only of what did not arrive.

Harnesses: `python scripts/test_image_directive.py`, `python scripts/test_page_directive.py`,
`python scripts/test_wake_promise_nudge.py`.

### Nothing new is not news (`bot/engine/nothing_new.py`)

A wake or watch that looks and finds nothing used to put its session back at the top of
the owner's list, over the question that was still open there. Now the run says so itself,
with `[NOTHING_NEW]` on a line of its own at the end, in place of `[TURN_COMPLETE]`. Only a
new `/wake` or `/watch` may come after it.

- **By the mark, never by what the text means.** An answer with nothing but
  `[TURN_COMPLETE]` counts as the mark. Reading prose to arm or drop something has misfired
  before (above).
- **In doubt it is news.** It counts only when nobody was waiting for the run
  (`Instance.woken` and `Instance.unattended`), it completed, and it has no question,
  choice, image, other directive, `needs=you` or decision in it. A wake the owner started
  early, the first turn of a spawned child, a reply of a parent and a wave that comes back
  are always news.
- **One verdict, once**: in `lifecycle.finalize_run`, before the run is saved. It is kept as
  `Instance.nothing_new`, and every reader skips such a run (`newest_with_news`) instead of
  judging for itself. Tries that a usage limit or a restart ended are part of the same check
  and get the same verdict.
- **Such a run changes nothing in any list.** The time of the last turn, the tag, an open
  question, a choice, a failure with its Retry, a snooze and the end card stay as they were.
  So a choice is closed at the end of such a turn, when it turned out to be news, and not at
  its start. A later good check does not clear an old failure: that is on purpose, because
  the check was not about the failure.
- A thread the owner had closed is archived again (`recap.close_again`), without a word.
- In Discord it is one line of small print without buttons, and nothing at all when the run
  said nothing. In the own app several in a row fold to one line.
- A spawned child that ends with such a check is finished, and its parent is told once, with
  the last answer that had news.

Harness: `python scripts/test_nothing_new.py`.

### A directive inside another session's block belongs to that session

A body routinely contains a directive meant for its reader: a /spawn brief
telling the child to end with a /wake, a ~~~plan saying what the build should
arm, a ~~~reply handing a child the /watch it should use. On 2026-09-27
(q-18729) exactly that armed a 30-day wake on the *parent*, and cut the
child's brief off at the nested ~~~wake's closer, because every body parser
was a flat `~~~tag\n(.*?)\n~~~` and every directive scan read the text flat.

`bot/textutil.py` owns the fix, and every parser goes through it:

- **`find_tilde_block` finds a body by depth.** An opener is a line of `~~~`
  plus a tag, a closer is a line of exactly `~~~`; a nested block neither ends
  the outer one nor is found as a top-level block. An unclosed block has no
  body, so its directive reports "no body" instead of guessing an end.
- **`mask_tilde_bodies` hides bodies from directive scans.** Scans run on a
  copy with every top-level body blanked to spaces, newlines kept, so offsets
  index the original and the line-based quoted-example guards see the same
  lines. An unclosed block is masked to the end of the text, as an unclosed
  Markdown fence renders.
- **Mask before you scan, read the body from the original.** Wake, watch,
  spawn, chain, reply, /repo and /image all do this, and so do the promise,
  claim and `[TURN_COMPLETE]` scans: "I'll report back" in a child's brief is
  the child's promise, not this turn's. `eval._check_unarmed_promise` inherits
  it by calling the runtime predicates rather than re-parsing. A new directive
  parser that scans the raw text reintroduces the bug.

Harness: `python scripts/test_nested_directives.py` (replays the real
q-18729 result file when the installed bot still has it).
