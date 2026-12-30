# End card: one card where a session used to end in noise

The owner runs about eight threads at once and comes back to one after hours.
A finished chain used to end in up to seven messages: the Done card and the
release card (each with its changelog, cost, tokens and turns), the step
"done" lines, "Couldn't be verified automatically", "Verified, but not
everything asked for was delivered", "Merged into master", and a separate
"Chain complete on branch" message whose buttons repeated the release card's.
None of them said what the thread was about. They had to scroll up to their
own last request to find out.

Now the end is one card:

    Login no longer drops the session                      (title)
    Shipped v1.4.0, merged into master · 4 files, +120 -8 · 2 open
    You asked   Fix the login that kept logging people out
    Before      • Users were logged out after every deploy
    Now         • Sessions survive a deploy
    Decided     • A failed refresh logs out. Rejected: retrying, it could loop
    For you     • Log in once on a real phone
    Next        1. **Add the expiry test**: Write a test that ...
    Notes       • 2 review leftovers filed in TODO.md
    Look at     Your name is still in the corner after the deploy
    (the picture the final check made of it)
    bot · 1h 12m · Opus · abc1234                          (footer)
    [Add the expiry test] [Clean old sessions] [Do all]
    [Close]
    [Missed]

The shape is the same for every kind of work (a fix, a feature, research, a
decision, a refactor): what was asked, how things stood, how they stand now,
which calls the session made along the way, what is the owner's to do, what
could come next. It does not sort work into
"problem" and "research", because a lot of it is neither.

Code: `bot/engine/recap.py`. Prompt: `config.RECAP_PROMPT` (with
`PLAIN_LANGUAGE_RULES`). Card: `platform.base.CardSpec`,
`Messenger.send_card`, `discord/adapter.send_card`. Harness:
`scripts/test_session_recap.py`.

## Where the words come from

- **Facts from the bot, not the model.** The status line, the version, the
  commit, the size (`git diff --shortstat target...branch`, three dots, so the
  whole branch and nothing master did meanwhile), the elapsed time and the
  model come from git and the instance records (`gather_facts`, `git_facts`).
  The version is read from the release commit's subject
  (`git_release._RELEASE_COMMIT_RE`), and a commit hash the session wrote is
  used only once `git log -1` confirms it exists. "Check by hand" and "Not
  delivered" come from the chain's own instances (`needs_manual_verification`,
  `verify_not_done`), walked through `parent_id` and `chained_from`.
- **The prose from the session itself.** A read-only recap turn
  (`InstanceOrigin.RECAP`) resumes the session with those facts and the
  owner's own messages, and answers in a ```recap block: HEADLINE, ASKED,
  BEFORE, NOW, DECIDED, FOR_YOU, NEXT (`label | full instruction`), IMAGE. It runs on
  the light model, at the read-only floor with Bash closed, posts nothing of
  its own (its status line is deleted), dispatches no directives and writes no
  history. The last block on the masked text wins.
- **The fallback is the facts alone.** No session, a missing repo, a reboot
  drain (`check_spawn_allowed`), another run holding the thread, a spent
  budget, a failed spawn or an unparseable answer gives a card built from the
  commit subject, the owner's first real message and the changelog. Each of
  those is checked before the spawn, so the thread never gets spawn_from's
  own refusal text in place of a card. `prepare` never raises.
- **"Decided" is the session's judgment calls, each with what it
  rejected and why.** Only calls the owner could have an opinion on without
  the code open: behaviour, scope, trade-offs, things deliberately left out.
  Never how the code is built (data structures, module layout, naming). The
  owner's corrections come from knowledge a fresh reviewer does not have
  (`study/findings/2026-11-04-a-fresh-judge-did-not-catch-what-the-owner.md`),
  so the card puts the calls in front of the one reader who can catch a
  wrong one. Up to three bullets; none when nothing qualifies.
- **"What you asked" skips the go-ahead.** The owner's last messages are
  read newest first and a bare approval ("go", "sgo", "yes do it") is
  skipped by vocabulary (`_approval_only`), not by length: "fix login" is
  short and a real request.
- **"Nothing" is not an item.** A FOR_YOU, NEXT or DECIDED line that says
  there is nothing ("none", "no follow-ups needed", "no decisions", "nothing
  for you right now") is dropped (`_NONE_RE`), because an item that says
  "none" would hold the thread open for nothing, and a Decided field saying
  "none" is noise.
- **Secrets are redacted before anything is clipped**, in the recap block and
  in git's own merge lines, so a clip cannot cut a token in half and slip it
  past the redactor.

## Where the picture comes from

A finished build shows itself: one picture of it working, or a short GIF when
movement is the point, with one line on what to look at. The card used to take
a picture only when one happened to exist, which was 32 of 61 finished builds
(`study/findings/2026-12-28-do-more-finished-builds-show-a-picture-once-the.md`).
Now `prepare` takes the first of these that can be used:

1. **The one the newest final check made.** `VERIFY_PROMPT` ("Show it") has the
   check make it while the app still runs, save it in `.shots/` (a folder that
   ignores itself, so git never sees it and the worktree can still be removed)
   and name it in its report as PICTURE (the full path, because the check may
   be working in a subfolder) and LOOK_AT.
   `step_parse._verify_picture` reads them from the last report, and
   `on_verify` keeps them on the instance (`verify_picture`, `verify_look_at`,
   `verify_no_picture`), after a pass or a manual only.
2. **The one the recap turn names** (IMAGE): a picture the work left behind.
   That turn never makes one, and is told to write none once the first is in.
3. **None.** When the check said why, the card says so in its Notes: "No
   picture: only the log changed".

What keeps it the right picture:

- **The newest check decides, also when it made none or was skipped**
  (`newest_check`, by start time). An older check's picture shows the work as
  it was before the last change.
- **Only a check on the same branch.** `lineage` walks back through every
  earlier chain in the thread, and an earlier chain's picture shows other work.
  A merge or discard clears the branch of every step on it, so a run without a
  branch matches nothing.
- **Only a file in that check's own worktree** (`keep_image(own_folder=True)`),
  with links followed first. `/image` also looks in the main folder, where
  another session may have left a `.shots/result.png` of its own.
- **Copied before the merge, and apart from the recap turn.** The merge takes
  the worktree away, and a recap turn that fails or never starts costs the
  words, not the picture. The copy is made several steps after the check, so
  the check is told to leave the file where it is.
- **One log line per card** says which of the three it was, and why it was not
  the check's (`End card: picture for ...`).

Two limits. A change made after the last final check on that branch is not in
its picture. And only `on_verify` reads a check's report: one that a retry ran
again, or that stopped to ask something and was finished in the answer, is
still the newest check, but its picture and line are not kept. The card then
takes the picture the recap names, without a line.

## Things that must not drift

- **Anything open keeps the thread open.** "For you" lines, Next items, a
  failed tag push and a held branch all count. Every bot-initiated close goes
  through `recap.close_thread`, which refuses while the thread's card has open
  items or its held branch still exists. "Still exists" is read from the
  branch instance (`_holds_branch`), not the record, so a branch merged or
  discarded some other way (a typed /merge, fleet ship) releases the gate
  too, and a pruned instance holds nothing. The harness fails any
  `.close_conversation(` outside `recap.py`. The
  card's Close button (`recap_close:`) is the owner overriding exactly this, so
  it calls the messenger directly. Notes (leftovers, the "merged on my own"
  line, deploy lines) are information, not open items.
- **Decided is information, never an open item.** Like Notes, it stays out
  of `Card.open_items`: it never counts toward "N open", never turns the
  card gold, never pings, never holds the thread and never reaches Needs
  you. A decision that still needs the owner belongs in FOR_YOU, and the
  prompt says so. A card with no DECIDED key (an older session, the
  facts-only fallback) renders exactly as before.
- **"Look at" and "No picture" are information too.** Neither is an open item,
  and a missing picture never fails a check. "Look at" is the last field, so it
  stands right above the picture, and only above the check's own, never the
  recap's.
- **"Look at" never stands without its picture.** The card names it as the
  field about the picture (`CardSpec.image_field`), and every way out that
  cannot show the picture sends `without_image()`: a card sent as text, a file
  that is gone or too big, a picture Discord refuses.
- **The recap block's cap is 1300 characters, in the prompt only.** It was
  900 before Decided; three Decided bullets (about 400 characters) do not
  fit in 900 next to the other keys. The parser does not enforce it: each
  bullet is clipped on its own (`BULLET_CHARS`). The TL;DR keeps its own
  900.
- **Facts are read before the merge.** The branch is gone after it, so the
  chain and the standalone Done call `prepare` first and then
  `_finalize_merge(skip_close=True, report=...)`. The merge line goes into the
  card instead of its own message; the STOPPED warnings still post, because
  they are what stops the chain. A merge that fails still gets its card
  ("The merge did not land"), above the conflict banner it points at, and a
  merge that stops (`kind="merge_stopped"`: it landed on a tree that must not
  ship) gets one under the warning it points at. Neither closes the thread.
- **The step cards it replaces stay suppressed, only when a card follows.**
  `lifecycle._end_card_follows` skips the result card for a completed Done or
  release only inside a caller that posts the end card: the chain runner,
  `on_done` and `on_amend_done` set `recap.card_follows()` (a context
  variable, so a run they await directly sees it). Their status line names
  the version or commit instead (`finalize_status`). A retry of the same step
  (/retry, a cooldown or pay-per-use retry) runs outside that context and
  keeps its own result card and Merge/Discard buttons, because nothing will
  post a card after it. A Done or release that asks a question is never
  suppressed, and nothing is closed on it. A suppressed turn is marked
  (`Instance.card_left_out`): its last message is then its status line, and
  resolving its branch must not hang buttons on that line.
- **Next buttons send the full instruction.** The label is short; a tap sends
  `PICK_UP_PREFIX + label + ". " + message` (`choices.open_offer(messages=)`,
  `choices.tap_text`) through `on_text` like typed text. "Do all" (two or more
  items) sends one numbered list. The offer is closed by the next turn like any
  other choice row, and the recap turn itself keeps it
  (`_KEEPS_CHOICE_OFFER_ORIGINS`).
- **A held branch's buttons live on the card.** Merge / Discard / Diff point at
  the branch instance. Tapping one strips that row and moves the progress and
  outcome into a message of their own, so the card stays readable;
  `branch_resolved` then lets the gate close the thread if nothing else is
  open, unless the merge landed on a tree that must not ship. It writes
  nothing: the gate reads the branch from its instance, and a merge or
  discard clears every build stacked on that branch.
  A merge or discard from the own app was not tapped on a card, so
  `branch_message_id` looks up this one and it ends the same way
  (`docs/design/app-server.md`).
- **The record is per thread and small.** `recaps` in state.json holds one
  record per channel (message id, time, repo, headline, open items, held,
  instance id, branch instance id, and the ids of the thread's last ten
  earlier cards). A newer card replaces it, but carries a branch an earlier
  card still holds, so the newer card cannot close the thread past it: it
  says so in its Notes and gets a Close, while the branch row stays on the
  earlier card. That earlier card is still a card (`card_record` matches its
  id), so a tap on its branch row gets the card's handling. A card holding a
  branch of its own does not carry an earlier one: builds in one thread
  stack on one branch, so it is the same branch.
  Records older than 30 days are pruned on the next write.
  That is also how long the gate holds: Needs you stops listing a thread once
  someone writes in it, but the gate keeps refusing until a newer card, Close
  or the prune.
- **One Close per thread.** A newer card takes the Close row off the card
  before it, so the only Close is on the newest card, whose record it
  empties. Close acts on the thread, not on one card. The own app offers it too, also in a
  thread without a card, through the same function (`recap.on_close_tap`), and shows what
  would be left undone before it asks. It presses it after the minute for Undo, with the
  moment of the tap (`app-server.md`, "Closing with Undo").
- **Close empties the record, it does not drop it.** The open items and the
  hold are cleared and the thread is archived, but the card is still known as
  the card: Close takes only its own row off (it sits alone for that reason,
  because a tap strips a whole row), Missed and a held branch's row stay, and
  a later Merge on that row still gets the card's handling instead of a
  progress line written over the card.
- **A card that cannot be posted closes nothing.** `post` tries the embed,
  then the same card as a result message with its buttons, then bare text.
  When nothing reaches the thread there is no record and no close, so the
  thread is left as it was rather than archived with no word of why. A card
  that posted but could not be recorded does not close either.
- **Needs you lists open items** (`waiting` kind `open_items`) until someone
  writes in that thread, and for at most 7 days. One item per thread, like the
  other kinds.
- **Pings follow attention.** The card pings when something is open or held,
  or when the entry point asked for a loud end (Autopilot). A clean ship is
  silent, and the close after it never pings again (`skip_mention=True`). A
  merge that failed or stopped (`_TROUBLE_KINDS`) never pings from the card:
  the conflict banner, the stop warning or the chain's exit mention next to it
  pings, so one event is one ping.
- **Discord limits.** Title 256, each field 1024, at most 25 fields, the whole
  embed under 6000 (`_fit_embed` shrinks the longest field first), at most 5
  button rows. A picture goes through `images.resolve_image` (the final check's
  from its own worktree only, the recap's by what `sandbox.instance_confined`
  says), then is copied to `DATA_DIR/recap_images` so it outlives the worktree;
  the adapter sends the card without it on an upload error rather than losing
  the card. Copies older than a week are deleted on the next keep
  (`prune_images`).

- **Only the owner's close is a mark** (`owner_marks.closed_at`): Close, or a Merge or
  Discard they tapped with nothing else open (`owner_finished`). It takes the session off
  their list (`needs-you.md`, "Closed by the owner"). `close_thread`, the bot's own, never
  writes it, and neither does a guest's Close.

## What this does not do

It does not judge whether the work was good: that is review, verify and the
judge. It does not resume anything on its own: a Next item runs only when the
owner taps it. The recap turn costs one light-model turn per ending; a chain
that ends in a failure before the merge still ends the old way (the exit
mention and its buttons), since that is a question, not an ending. Its Done
and release cards stay suppressed all the same, so until the resumed chain
finishes and posts the card, their status lines ("done: v1.4.0", "done:
committed abc1234") are where the version or commit shows.
