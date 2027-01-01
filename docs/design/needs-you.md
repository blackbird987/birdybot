# Needs you: one list of what is waiting on the owner

The Ark's description, every Control Room's "Needs you" field and
`/list attention` all render one list, built by `bot/engine/waiting.py`
(`collect`). Nothing else decides what "needs you" means. Harness:
`scripts/test_waiting.py` (`--live` reads the real state, read-only).

## Why it replaced Needs Attention

The old Ark stacked Needs Attention, Idle, Failed Recently, a counts row,
Projects, Last Activity, Uptime and Orphans. Commit 7185f50 added the sections
that grew into noise; ae10dfa then hid failures after 30 minutes, because
nothing ever marked one dealt with. Records piled up: 21 failed-merge records
and 11 paused-chain records whose branches, threads or instances were long
gone stayed in state.json. This list closes each item on a real event
instead, and filters old records when it reads them.

## Kinds, most urgent first

The order is the priority. One item per thread, and the highest kind on a
thread wins. A thread whose session is running shows nothing.

1. `secret_request`: a `/secret request` card not yet answered
   (`vault.pending_requests`, needs `created_at`, 3 days).
2. `update_ready`: the carded bot update, while git says the carded sha is not
   in `HEAD` (`auto_update.carded_sha` and `carded_at`, 7 days).
3. `peer_run_once`: a question from the other machine, carded and not yet run
   or declined (`peer_questions.MAX_AGE_SECS`), linked to its card thread.
4. `deploy`: a repo with a deploy config whose merges have not been deployed
   (`needs_reboot` with pending changes), "approve deploy" when the config was
   never approved. The count is the merges since the last deploy
   (`pending_sessions`); `pending_changes` is capped changelog lines, not a
   count. Linked to the repo's Control Room, where the Deploy button is.
5. `account`: an unresolved alert for an account in rotation, and login expiry
   warnings.
6. `choice_pick`: an open `/choices` offer, with its labels. Read only through
   `choices.open_offers`, which applies `OFFER_TTL_SECONDS` via `offer_live`.
7. `question`: the thread's last real turn asked (`needs_input`), 3 days.
8. `chain_paused`: a paused chain, with the reason the runner stored, 7 days,
   only when its session still has an instance to resume from. Not while it
   waits for a usage limit with its retry planned (`store.waits_for_limit`):
   then it goes on by itself, and the run it waits for is no failure either.
9. `resume_parent`: a parent waiting on a "Resume parent" tap, until the tap
   or the owner speaks in that thread. Only payloads that carry `thread_id`.
10. `merge_failed`: a failed merge, while git says its branch exists and is
    not in its target, 3 days.
11. `merge_held`: an auto-merge countdown the owner held.
12. `failed_run`: the thread's last real turn failed, 3 days. Judge, plan
    check, TL;DR and similar runs are not turns and never shadow or show.
13. `manual_recovery`: a run that left work needing a hand, 3 days.
14. `ready_to_merge`: built work ahead of its base, not merged
    (`chain_git.ship_candidates`, shared with fleet ship), 7 days.
15. `decided_away`: a quiet hours turn listed calls it made under "Decided
    while you were away" (`Instance.decided_away`), until anyone writes in the
    thread, 48h (`quiet-hours.md`).
16. `your_turn`: the bot answered last in the past 48h and nobody has written
    there since (`ThreadInfo.last_turn_at` and `last_human_at`).

Child threads (spawned by another session) never show a question or a
failure: their parent's wave answers for them. Manual recovery still shows.

## Rules that must not drift

- **Filter at read, never delete.** No reader removes or rewrites a stored
  record. A record that cannot be resolved (no timestamp, no branch on record,
  a pruned instance) is hidden.
- **A read that cannot answer hides the item.** `GitReader` maps any rc other
  than 0 and 1, a timeout or an exception to None, and None hides. A kind
  whose reader raises hides itself only. If the whole list cannot be built,
  the refresher pass leaves The Ark and the rooms as they are.
- **No relative times in text.** Every time is `<t:EPOCH:R>`, which the client
  keeps current, so an unchanged state renders the same digest and the
  refresher's skip holds. Uptime is in the Status field, not the footer
  (footers do not render the markup).
- **Computed once per pass.** The refresher snapshots the thread index on the
  loop, runs `collect` in a thread, and hands each room its slice
  (`by_repo`). Git answers are cached 60s with a 5s timeout.
- **Hidden repos' items still show**, marked "(hidden)", in The Ark. Their
  rooms are not redrawn by the refresher (`repo-hide.md`).
- **"Your turn" is a count line** (`YOUR_TURN_AS_COUNT`). The live check on
  2026-11-15 estimated 22 such threads across 9 repos, more than the whole
  15-line budget, and mostly finished research. Lists stay for every other
  kind.

## In the own app

The app reads the same items through its server and shows them in one list, for 2 days
each. Four things differ, all in `bot/app_server/` and none of them here:

- It adds items this list does not have: a held start that asks when to go
  (`start_pick`), a wait that is past its time (`late_wait`) and one only the owner can
  end (`owner_wait`), from `resting.py`.
- It has the notices ("Notices" below), as the kinds `notice_ask`, `notice_wrong` and
  `notice_news`.
- What goes on by itself is its group "Waiting" (`app-server.md`, "What a session's state
  is").
- What can be done about an item comes from `offers.py`. An item is found again by its
  `key`, so **a key names one thing and changes when that thing is replaced**: a deploy's
  has the commit, an update's the sha, a pick's the message. A new kind needs a key like
  that, or a late tap lands on something nobody was shown.

### What is new

The app pings about what is new in the inbox (`app-server.md`, "Pings"), and a key does not
tell that: `turn:<thread>` is the same for every turn. `World.places` in
`bot/app_server/model.py` is the one rule for what stands there, session by session, and since
when.

- **The time of a place is the newest `since` of everything open in it**, not only of the item
  that is shown. `collect` hands those out in `every`. Else a new answer behind an older held
  merge would be no news, and that merge would be when it is dealt with.
- **Every item needs a `since` that stays the same while nothing happens**, and never the time
  of the look. A new reader gets a case in `KINDS` of `scripts/test_app_pings.py`, which fails
  without one. A deploy has none, and its key changes at every merge: its place is its project.

## Notices: what the bot itself has to say

`bot/engine/notices.py`. A schedule that failed, a new device, a deploy that broke: not about
a session, and until 2026-12-31 only in Discord. They stand in the app above the Inbox
("From the bot") and ping. The Ark, the Control Rooms and `/list attention` do not show them,
because Discord has the message itself: they come in through `also=`.

1. **Every sender calls `notices.tell`** (or `keep` right before a send that can't be handed
   over). It keeps the notice first, with no await and before anybody asks for a lobby, and then
   does the send as it was. `scripts/test_notices.py` finds a new way into The Ark in the code
   and fails until it has a notice or a line in `ALLOWED` with the reason.
2. **A key is the kind and the subject.** The same again raises the count. `since`, which pings
   go by, moves only when it got worse or after "Got it". A state that ends and comes back
   within 6 hours keeps its old moment, so what flaps pings once.
3. **A happening told twice is one**: a sender that tries again until Discord took it gives an id.
4. **A state goes by itself, an event with "Got it" or after 14 days.** A state is looked at
   again at every start (`look_again`), because an older version or a stop can have skipped the
   end of it. `protection` waits for its own check, a minute after the start.
5. **At most 50 stand.** The oldest events that ask nothing go first, then the oldest that
   do. A state never goes for its age.
6. **"Got it" carries what was shown** (`stamp`). For an event that includes the count, so one
   that happened again meanwhile stays.
7. **Not by the device it is about.** `device` can't be cleared by the device that came in, nor
   by the one whose code let it in: a lost phone would silence its own alarm. With only one phone
   paired that leaves `/app devices` in Discord, which counts as seen, or the 14 days.
8. **Texts are a stranger's**: plain, one line, redacted before they are cut. A ping has fixed
   words for the kind and the name of the project or monitor, never the text: a locked phone
   shows it.
9. **Losing them by going back a version is fine**, losing anything else is not. So it is an extra
   key next to `forum_projects` (finding `2026-12-30-an-older-version-drops-what-it-does-not-know`).

"asks" is amber, "wrong" has a red icon, "news" is neutral.

| Kind | Who says it | Group | Sort | Pings | Goes also by |
|---|---|---|---|---|---|
| `protection` | `resource_alerts.check_and_report` | asks | state | always | all three checks are measured and well |
| `guest` | `bot._apply_guest_role` | asks | event | always, also in quiet hours |  |
| `guest_open` | the same, without the role | asks | event | always, also in quiet hours | the guest has the role |
| `code` | `AppServer._code_made` | asks | event | always | the device that came in with it |
| `device` | `AppServer._paired` | asks | event | always, also in quiet hours | that device is forgotten, or `/app devices` in Discord |
| `login_not_held` | `AppAccounts._not_held`, a minute after signing in from the app | wrong | event | always | the next login that is made there |
| `schedule_failed` | `app._tell_schedule_result` | wrong | event | always | its next good run, or a delete. "Run again" does not clear it, and a paused one keeps it (`watches.md`, "The owner's schedules") |
| `update_failed` | `auto_update_loop` | wrong | state | always | an update that worked, or nothing to update |
| `restart_refused` | `RestartCheck._tell` | wrong | state | always | the next check that passes, or any start |
| `older_version` | `post_way_back_notice` | wrong | state | always | a start of the version in the checkout |
| `state_copy` | `post_state_notice` | wrong | event | always |  |
| `monitor_down` | `MonitorService._refresh_one` | wrong | state | always | its next good look, or the monitor goes |
| `monitor_level` | the same, attention went up | wrong | state | always | attention goes down, or the monitor goes |
| `not_delivered` | `orchestrator._notify_ark_undelivered` | wrong | event | always |  |
| `hold_dropped` | `secret_door.keep_unasked_holds`, for a question that Discord never got | wrong | event | always |  |
| `out_of_memory` | `post_oom_notice` | wrong | event | always |  |
| `log_finding` | `log_triage._post_finding`, from medium up | wrong | event | always |  |
| `key_seen` | `secret_scan`, for a run without a thread | wrong | event | always |  |
| `test_message` | `bot._report_unarmed_test_webhook` | wrong | event | always |  |
| `deploy_failed` | `execute_deploy` and the check after it | wrong | event | always | the next good deploy |
| `fix_gave_up` | `auto_fix.spawn_fix_session`, no tries left | wrong | event | always |  |
| `schedule_news` | `app._tell_schedule_result` | news | event | if the device wants all |  |
| `was_away` | `boot_recovery.tell_was_away` | news | event | if the device wants all |  |
| `updated` | `auto_update.finish_update` | news | event | if the device wants all |  |
| `brake_on` | `usage_brake.tick` | news | state | if the device wants all | the brake ends |
| `brake_off` | `usage_brake.tick` | news | event | if the device wants all | the brake starts again |
| `fix_held` | `auto_fix.spawn_fix_session` | news | event | if the device wants all |  |
| `login_back` | `auth_sync.tell_restored` | news | event | if the device wants all |  |
| `prompt_review` | `prompt_review._post_outcome`, only with a proposal | news | event | if the device wants all | your yes or no in Discord |

Not in the table: what has an item of its own (an update to approve, an account to sign in,
a question from the other machine), and a restart that was asked for. `was_away` and the last
word of an auto-fix (`fix_gave_up`) are in the app only: Discord has cards for the same.

## Snooze: rules that must not drift

The owner can put a session off until later, from the own app. One record per
thread in `state.json` (`snoozes`), one reader (`bot/engine/snooze.py`,
asked by `collect`), so The Ark, the Control Rooms, `/list attention` and the app
leave out the same sessions.

- **It ends by itself, without a write**: when its time comes, when a turn ends or
  the owner writes in the thread, and when an item turns up that is newer than the
  snooze. That is decided per thread over all its items, before one item per
  thread is picked, so a new item brings the others back with it. An item without
  a time does not count as new.
- **What comes back shows for its full age again.** Several kinds drop out by age,
  so a session put off until tomorrow could run out while nobody saw it. Every
  reader with an age limit asks `_Ctx.fresh`, which counts from the end of the
  snooze when the item was still young enough at the moment it was put off. A new
  reader with a maximum age must ask it too. The item carries that moment as
  `back_at`, and it sorts by it.
- **Taking it back** within 60 seconds is a slip and puts everything as it was.
  Later it ends the snooze now, so what is old by then still comes back.
- **At most 14 days.** Old records go when a new one is written.
- **"When my list is short"** is a record with the longest `until` there is and an extra key,
  `short`. A version that does not know the key keeps it and brings the session back after the
  14 days. The tick in `app_closing.py` sets `until` to now for one of them when the inbox
  holds 3 units or fewer (`snooze.SHORT_LIST`), the one that waited longest first. One at a
  time: the next comes only when the last one that came back is dealt with. It goes one way,
  so it cannot flap and a restart brings nothing back twice. It pings nobody. How long the
  inbox is comes from the app server's model (`World.places`), so without the app only the 14
  days count.
- **`quiet` on the record** says that a tap or the short list ended it, and not its own time.
  The app pings about what comes back on its own time and not about these two. Another extra
  key, which a version from before it keeps and reads past.
- **It is not a word of the owner.** It leaves `last_human_at` alone.
- `/list attention` ends with one line that says how many are put off and when the
  first is back, or that some come back when the list is short and at the latest when. The
  Ark and the rooms do not mention them. Setting one and taking
  it back redraws (`notify_changed`), one that runs out is seen by the 5-minute
  sweep.
- **A question with one-tap answers expires after 7 days** (`choices.expire_stale`),
  put off or not. Then the thread comes back as "your turn" and the answer has to
  be typed.

## A check that found nothing new

A run with `Instance.nothing_new` is skipped by everything that asks for the last run of a
session, so the list, the tags and the app look at the last one that had news. What was open
stays open, at its own time. The rules are in `watches.md`, "Nothing new is not news".

## Closed by the owner: rules that must not drift

The owner closing a session says that everything in it is dealt with, so it leaves the
list at once, whatever kind it was: a question, a failure, an answer nobody replied to.

- **The mark is the moment of the tap** (`closed_at`, `bot/engine/owner_marks.py`), with
  or without an end card. `collect` drops every item of that thread with no `since`, or
  one up to that moment, before it looks at snoozes. Anything later brings the session
  back, and only that.
- **Only the owner's**: Close, or a Merge or Discard they tapped when the branch is really
  gone and nothing else is open (`recap.owner_finished`: open items, a held branch, a
  question or a choice that stands). Never the bot's own close, a chain's merge or a
  guest's tap.
- **From the own app the mark comes first**, and Discord's Close a minute later, because
  the app has an Undo (`app-server.md`, "Closing with Undo"). Undo puts the earlier mark
  back, or none.
- **An unmerged branch does not get lost with it.** Close still warns about one first, and
  the project page still lists it.
- **A turn ends when its run ended** (`forums.note_turn_finished`), not when the thread is
  tidied up a few seconds later. The card with Close is up before that, so a stamp of
  "now" would bring a session back that was closed quickly.
- **The marks are not fields of a thread.** They are a key of their own next to the forum
  map, `platform_state["discord"]["owner_marks"]`, because the bot can go back to an
  earlier version by itself and that version drops a thread field it does not know. A key
  there it keeps (`scripts/test_owner_marks.py` runs the release before on such a state).

## What closes an item, and when the list hears about it

Every finished turn redraws (`_after_turn` stamps the thread and requests a
pass). Off a turn, `waiting.notify_changed()` asks for a pass at: a key
request posted, Allow or Deny; the update card going out; a peer card, Run
once and Decline; a chain pausing; a merge failing; a merge held; a scheduled
merge finishing; the Resume parent tap. The listener is set in `startup.py`
and is thread-safe.

Left to the 5-minute sweep: account alerts and login expiry, a failed merge
resolved outside a turn (a branch merged or deleted by hand), and every
time-based expiry.

## Layout

The Ark: title "The Ark", description "**Needs you (N)**" and the grouped
lines (at most 15, then "and N more: ..." by kind, under 4096; titles shrink
first, then items fold into the "and N more" line so its count stays true), or "Nothing is waiting on you.". Fields: Status
("Running N", an account warning, "Up since"), then Usage. Footer: version and
PC name. Buttons: Refresh and Stop All, then New Repo, Claude Login, Provider.
The orphan count left The Ark; `/branches` prints it.

## What this does not establish

The harness pins each kind's show and hide rules against fakes, and `--live`
showed 0 of the 21 stored failed merges and 0 of the 11 stored paused chains
(all older than their window, one with its instances pruned). It does not show
that every close event redraws within seconds on the running bot; that is
checked after a restart. The your-turn number is an estimate from instances,
because thread stamps only start with this change, so it is an upper bound
that counts a turn as answered only when a newer run started. Whether the
stale deploy items (a repo whose deploys the owner never approved) belong in
the list is a judgement left to use.
