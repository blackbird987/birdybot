# Interrupting a session (Kill / Steer)

A kill is only rendered as a quiet tombstone if `RunResult.killed_intentionally`
gets set, and that needs **both** halves:

- The caller must announce intent — `kill_and_wait(..., reason="kill")` (Kill
  button, `/kill`) or `reason="steer"`. The bare `kill()` defaults to
  `intentional=False` and produces a red FAILED card.
- The exit code must corroborate it (`runner.is_kill_shape`). Two shapes count:
  a **negative** returncode (kernel killed a process that ignored the signal)
  and **128+N** (the process handled the signal and exited cleanly). The Claude
  CLI does the second — `terminate()` on it returns **143**, never -15 — and
  accepting only the negative shape once made every Kill and Steer read as a
  crash. Windows can't be told apart at all (`terminate()` always yields 1), so
  it is a blanket True there.

Getting this wrong is not just cosmetic: a killed run has no output and no
turns, which is the account-failover branch's exact signature for "this account
fell over instantly", so an unrecognised kill can be restarted on the backup
subscription. The guard is the `if result.killed_intentionally: return result`
early-return in `_run_impl`, which must stay **above** that branch.

Both the Kill button and typed `/kill` go through one function,
`commands.perform_kill(ctx, inst, source_msg_id)` — they were near-copies, and
the drift between them is what let the button be fixed while the command kept
producing red cards. `source_msg_id` is the message the button sat on: present
means "I will rewrite this card myself", which is passed down as
`kill_and_wait(..., owns_card=True)` and lands on `RunResult.kill_owns_card`.
That flag — **not** the reason string — is what makes `lifecycle.run_instance`
skip its terminal edit of the progress message. `/kill` posts a separate
message and leaves it False, so lifecycle resolves the card to `⏹ stopped`
instead of stranding it on "thinking...". `steered` is reserved for
`reason="steer"`, where a replacement run really is starting.

The own app's Stop comes in through `inbound.run_action` and `handle_callback` like the
Kill button, but without a `source_msg_id`: there is no card it sat on, so lifecycle
resolves the live one, as with `/kill` (`docs/design/app-server.md`).

**A stop of the bot is neither a Kill nor a Steer.** `kill_all` at the end of a shutdown
goes through the same `kill()`, so it writes down which runs it ended
(`core._shutdown_kills`). Those, and runs that die with a kill shape while the stop is
certain, come back as `interrupted` and go on after the start
(`docs/design/drain-queue.md`). An announced Kill or Steer is looked at first, so a Kill in
the same moment stays a Kill and its run does not come back.

## Steering

What can be done about a message that waits behind a busy thread is one module,
`bot/engine/steering.py`: send it now, cancel it, change it, and stop what runs to make
room. Discord's Steer and Cancel call it and so does the own app. Neither has a rule of
its own.

**The coroutine that waits is the one that runs the message.** Until 2026-12-30 Steer
rebuilt a context from the entry, started that one as a second waiter and dropped the
first. It then queued behind whatever else waited, and it had to be told again who was
speaking. Now a tap only changes the entry, and the waiter reads it once the thread is its
own. So nothing can run a message twice, and its identity, guest access and note are those
it came with. What it takes from the thread as it is by then: session id, mode, effort and
model (`ctx.catch_up`).

- **An entry exists before the first await** after seeing the lock taken. The card in
  Discord comes later and may fail: the message waits with or without it.
- **Changed, cancelled and started exclude each other.** The lock starts an entry in the
  same step in which it hands itself over (`TurnLock`, `bot/engine/turn_lock.py`). From
  then on every tap gets `started` back and never touches the turn the message has become.
- **The lock is first come first served, except for what was sent now.** The latest "now"
  is first. It is handed over directly: `locked()` is never false between two turns,
  because `inbound.py` and `still_to_come.py` read it to decide whether a thread works.
- **An entry whose words are being changed is `held`.** It keeps its place and others go by.
  It is `held` from before the door reads the new words until they are in, so neither the
  old nor the new ones can start meanwhile. A `held` entry is saved as one: after a restart
  nothing of it runs, and the thread gives the words back.
- **The copies in Discord follow afterwards** (`bot/discord/copies.py`), and only those the
  bot posted itself. What was typed in Discord cannot be edited, so one line gives the new
  words. A copy that could not be edited or deleted is named in the thread.
- **The interrupt mark belongs to the turn that has the lock** and is gone with it, so it
  can never hit the next one. It is there for the moments in which a chain has no process:
  the step loop, the phase loop, `spawn_from` and right after `begin_task` look at it.
- **A chain that makes room has an outcome of its own, `interrupted`**
  (`chain_runner._makes_room`): its state is cleared, there is no "Chain blocked" ping, and
  one quiet line says where it ended. A step that was done just before still counts as
  done, but no next one starts. A stopped triage or judge ends the chain as well, also
  after a plain Stop: before, the chain went on to build with the old review, or kept a
  hold that nobody had decided.
- **`may_interrupt` refuses a release and a merge** (also a merge resolver and a branch in
  flight) and says why. For everything else it names what ends with it: a chain, a child
  another session waits for, a check of a timer.
- **Words the session never heard are not lost.** When the turn that makes room was
  stopped before its first event, its message goes along in front of the one that
  interrupts (`keep_unheard`). Only for a steer and only for what a person sent.
- **What runs is looked up by thread first** (`runs_in`), because a judge, a plan check and
  a build can have sessions of their own. The instance id in an entry is for an older
  version of the bot and is not trusted.
- `FORCE_CLEARED` means the process is gone but its ending never ran. Then the thread's
  marks are cleared here, and when the turn still does not let go the thread says so.

A turn that was stopped on purpose also keeps its session: a first turn is bound with
`backfill_thread_session`, or the message that follows would start from nothing. And it is
not nudged about a promise it did not get to keep.

Harness: `python scripts/test_steering.py` (scripted runs of a stand-in command).

## See also

What a session may end with `kill` in its own shell is another subject:
`docs/design/kill-guard.md`.

Harness: `python scripts/test_kill_shape.py` (add `--live` to terminate the real
CLI and check the returncode it actually produces).
