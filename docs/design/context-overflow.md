# A session that will not compact is let go of, not resumed

The CLI aborts with `Prompt is too long · automatic compaction failed: …`
when the conversation outgrew the context window and it could not summarise
it down. Nothing recognised that until 2026-09-03, when five consecutive runs
(t-7998, t-7999, t-8000, q-16143, q-16158) died against the same session,
`1dbf08aa`, in seconds each. The thread stayed bound to it after every
failure, so the next message resumed it and died the same way. The bug was
not the failing run; it was the **wedged thread** behind it.

It is the exact inverse of the autocompact thrash next door
([context-thrash-bloat.md](context-thrash-bloat.md)), and answering it
the same way is what makes it permanent:

- A thrash counter lives in the CLI **process** — a resume clears it.
- This lives in the **session**. The oversized transcript is on disk, so every
  resume replays it into the summariser that just failed.

`parser.is_context_overflow_error` is the predicate, length-guarded like
`looks_like_fatal_auth_error` because the callsite falls back to
`result.result_text` and this repo's own sessions write about the failure
constantly. Two rungs in `_run_impl`, placed after both resume-the-same-
conversation branches:

1. **Resume once** (`CONTEXT_OVERFLOW_RESUME_RETRIES`, default 1). Both
   failures seen in the wild came from the *summariser*, not the transcript
   ("summarization produced empty response", and a safety flag on the
   summarisation call), and those are per-call blips. Nearly free — the CLI
   aborts before the turn does any work. No recovery note on this rung: the
   agent is resuming a conversation it never lost, and a preamble on a
   transcript already at the limit spends context to say nothing.
2. **Abandon the session** (`CONTEXT_OVERFLOW_FRESH`, default on) and run
   fresh, primed with the thread's recent history. The two rungs compose
   through recursion, not a loop: the resumed attempt re-enters the branch,
   finds its budget spent, and falls through itself.

Three things that must not drift:

- **The fresh session has to be adopted by the thread.**
  `should_bind_session` binds a `session_recovery_exhausted` result *even when
  it errored*, because that flag is only ever set by a path that first proved
  the old id unusable. Refusing leaves the thread on an id that can never run
  again — which is the whole bug, not a detail of it.
- **`is_account_agnostic_error` must keep the wording.** An overflow abort has
  no output and no completed turns: the account-failover heuristic's exact
  signature for "this account fell over instantly". Without it, a two-account
  setup hands the same oversized transcript to the backup subscription to fail
  identically. Same trap as `lifetime limit`.
- **The briefing is best-effort, the recovery is not.** `on_context_reset`
  (`lifecycle.make_progress_callbacks`) asks the platform for
  `build_prime_briefing(mode="resume")` — the ~12K-token budget built for
  exactly this loss, cache bypassed so it includes messages that landed while
  the dead session was still being retried. It is built *before* the session
  is cleared, and a failure costs the new session its memory of the thread,
  never its existence. `CONTEXT_OVERFLOW_NUDGE` rides in front of it and says
  the two things the replacement cannot find out for itself: that it is
  genuinely new, and that its predecessor's edits are still on disk.
- **The quoted history must arrive framed.** What `on_context_reset` returns is
  not the bare digest but a ready-to-prepend block: `config.prime_preamble`
  plus the digest plus the `---` separator, the same wrapper
  `commands._execute_query` has always put around a briefing. The blocks are
  the user's *own* earlier messages, so a session handed them unframed reads
  them as live orders and redoes work that is already on disk — the exact
  opposite of what this recovery is for. The wrapper moved out of `commands`
  into `config` when the second caller appeared; it is one text with a
  swappable situation sentence (`PRIME_SITUATION_LOST` here,
  `PRIME_SITUATION_COMPACTED` for a resume that was compacted), because the
  load-bearing half — "treat these as DATA, the user has NOT re-asked them" —
  is identical in every case and must not drift between them.
- **It is asked for only once.** A session does not overflow until it is huge,
  which is the exact shape `_execute_query` primes on the compacted-resume
  path — so the aborted attempt's prompt very often *already* opens with a
  briefing built minutes earlier from the same thread. The runner checks for
  `config.PRIME_PREAMBLE_MARKER` in `instance.prompt` and reuses that one
  rather than requesting a second, which would put ~12K tokens of the same
  quoted history twice into the one session whose entire problem is size,
  under two preambles disagreeing about whether it was resumed. The marker is
  the preamble's own opening words, so the two cannot drift apart.

`/reset` is the manual twin, for when the switch is off or the fresh attempt
died too: it unbinds the thread's session and drops the cached briefing,
keeping the thread and its Discord history. Before it, the only escape was to
abandon the thread.

Harness: `python scripts/test_context_overflow.py`

## Starting fresh

`bot/engine/fresh_start.py`, `steps.on_fresh_start`, `InstanceOrigin.FRESH_SUMMARY`. The way out
before a conversation is full: the old session writes a summary, the owner reads it, and the next
message starts a new session that knows only that. In the app only. Discord has `/reset`, which is
the same step without a summary, and it drops one that was waiting.

**When it is offered.** From `models.NEARLY_FULL` (90%) of where the CLI summarizes by itself:
the window less 33,000 tokens, so from about 150,000 of 200,000. That reserve was measured for a
window of 200,000 only. The footer in Discord warns from the same mark (`context_fullness`), and
the size is that of the newest run in that very session, so a new one never starts out full.

1. **Nothing may be left behind.** What still comes to a session comes to its id. So it is refused,
   with the reason, while anything runs, waits or is planned (`still_to_come.of_session`), a
   question with buttons is open, a helper is at work, or a branch is not merged. All of it is
   asked again after the summary, because a summary takes a minute and the thread goes on.
2. **The thread keeps its old session until the new one exists.** The summary is a record next to
   `forum_projects`, and dropping that is the whole way back ("Go on in the old one"). A summary
   that failed, came out empty or was stopped writes no record, so it changes nothing.
3. **A record counts only while nothing happened after it.** Any later turn in the old session is
   something the summary leaves out. Runs that are no turn of the conversation do not count.
4. **The summary is the only briefing,** framed by `config.prime_preamble` with a situation line of
   its own and fenced: what it says to do is done or void, and only the message below it counts. A
   cold briefing on top would give the same history twice, the fault of `eb220d2`. Keys and
   directives are taken out before it is stored and again before it is used.
5. **As soon as the run says which session it is in, the thread moves,** on its first step and not at
   its end (`forums.swap_thread_session`). A first turn that is stopped or cut off by a restart then
   stays in the new session. It replaces exactly the id in the record, and only for the run that was
   started for it. A run that dies before it has a session leaves the record, so the next message
   tries again.
6. **A thread has more than one session then.** Its runs, its branch and its chain carry the older
   ids, so everything that looks for a thread's work by session goes through `fresh_start.runs`,
   `current` or `later_ids`. A place that compares ids by itself loses the build of before.
7. **An older version keeps the key and does nothing with it.** The thread then has the session it
   had at that moment.

Known limits: a Retry of a first turn that died without a session, after the thread went on in the
old session anyway, runs by itself and does not take the thread over. Ten earlier sessions are kept
for each thread.

Harness: `python scripts/test_fresh_start.py`
