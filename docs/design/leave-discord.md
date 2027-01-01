# Plan: the own app does everything the owner does in Discord today

Written 2026-12-29, revised the same day after a critical read, after a look at T3 Code (last section), and after reading
its videos and release notes once more next to the finished plan.
Status: running since 2026-12-30, on the owner's go for the whole plan. **Discord stays on during the whole run and after it**, until the owner says they
have worked from the app for a while. Nothing here switches Discord off.

This file is the plan and the only copy of it. Thread ids, usage figures and other private notes for the run are in
`data/mockups/leave-discord/run-notes.md` (not in git). When a build is live, write its date behind its title here.

A small build first and then eleven, one after the other. Each runs in a thread of its own, spawned from the app's
thread, as `/chain preset=ship` (plan check, build, review, final check, release, merge). Then, from the app's thread: one
restart, a check on the live bot, a report, the next build.

Common to every build
- Read first: `CLAUDE.md`, `app-server.md`, `own-app.md` section 11, `app/README.md` and the design note of whatever is
  touched. Update those in the same commit, plus CHANGELOG under [Unreleased].
- Every new power for a paired device is written down in `app-server.md` under "What a lost phone can do".
- Every offer comes from live state, by the function that is asked again at the tap, with the id of what was shown.
- State shape changes: `scripts/test_state_roundtrip.py`. Answer shape changes: `npm run schema` and
  `scripts/test_app_server.py --write`. Sample ids start with 90000000. The repo is public: nothing private.
- Never test against the live bot, its ports or the real user manager.
- Screens are checked at phone size and desktop size, 44 px targets, screen reader, reduced motion.

Before this run, done in a thread of its own: v0.102.69 of 2026-12-29. A usage limit only pauses a chain, and a session is
called finished only when nothing of its own is still coming. It has to be live before build 0 starts (one restart),
because the run leans on both.

Round 2 of the plan that came out of the video about goals (notifications, and a way in without Discord) covers the same
ground. It has started in a thread of its own, with the phone half of build 0, since 2026-12-30. The owner knows and wants it
left there. So this run builds around it: that half is not started again, that thread puts it live and asks the owner for
the two answers from the phone, and build 3 here starts from those. The rest of round 2 is builds 3, 6 (point 4) and 11
here. Round 3 (picking inside an answer, deciding by itself, a page with goals, a Play button) changes the same screens
and comes after this run.

## Build 0. Saves that survive a power cut, and: can the phone be pinged and shared to? (small)

**First the saving. Status: built 2026-12-30** (v0.102.71, `state-saves.md`). On 2026-12-29 at 22:22 the whole PC froze,
and three small state files of another project came back empty. They were saved the way the bot saves its own: write a new
file, put it in the place of the old one, and never ask the disk to finish. The bot was lucky.
- Force the new file to disk before it takes the old one's place, in both writers (`state._write_payload` and
  `fsutil.atomic_write_text`: waiting messages, paired devices). `fsutil`'s own text says `state.json` has this already; it
  does not. Measure what it costs per save, since the bot saves on its own loop, and move it off the loop if it is felt.
- A `state.json` that is empty or cannot be read never means "starting fresh" (`_load`). Today the bot comes up with no
  projects and no sessions, and its next save writes that over the real file. One unknown status value is enough. It
  has to keep the bad file next to it, take the last copy that does read (`state.bak`, written today and read by
  nothing) and tell the owner how old it is. When no copy reads either: do not start, and leave the files alone.

**Then the phone. Status: built 2026-12-30. The test ping shows on the owner's phone since that day; whether the app is in
the share menu is still open** (`app-server.md`, "Pings" and "The share address"). Two answers only the owner's phone can give, and build 3 depends on them, so they come early. No
public page that sends a real test push could be found.
1. The road for a ping, complete, without any rule about when: keys and encryption with the library that is already there
   (`cryptography`; RFC 8291 and 8292), sent with httpx. The browser's push service (Google's for Chrome) only sees an
   encrypted block, its size and the time. One key pair for the bot, stored 0600 next to the device list.
2. The subscription belongs to the paired device and dies with it on every path (forget, replaced, gone at the push
   service: 404 or 410). Never logged, never in the devices answer.
3. A service worker with push, click and the one address of point 5, nothing else, so it cannot serve an old version of the
   app.
4. In the app: "Turn on notifications" and "Send a test".
5. The manifest gets a share target with one address. The app cannot read whether Chrome made a real app or a shortcut
   (finding `2026-12-28-the-own-app-installs-from-chrome-on-a-phone-that`), so the owner looks: take the app off the phone,
   install it again, tap "Send a test", and see whether the app is in the phone's share menu. What arrives there is
   only shown back, not sent.
Done when: an empty, a cut-off and an unknown `state.json` each start with the last good copy, in a scratch folder; a
scripted push service receives and decrypts the test ping. Then the owner's two answers.

## Build 1. A run that cannot get stuck (bot only, no screens)

Status: built 2026-12-30 (v0.102.72), live the same day.

1. **A way back.** Nothing goes back today when a new version does not start: systemd starts the same broken code again
   every 10 seconds without end, and the bot, Discord, the app and the session that would repair it are all gone. No
   release since 12 November failed that way, but this run does twelve, unattended.
   - Before a restart, in `_execute_pending_reboots` because every kind of planned restart ends there: the merged version
     is started once against a copy of `state.json`, without network, and has to read as many projects, sessions and
     threads as the live bot holds. If it fails there is no restart, and the owner is told.
   - The last version known to be good is remembered, with a copy of `state.json` from before the restart. A version is
     good after ten minutes up. A planned restart inside those ten minutes and an outage of Discord do not count as a
     failed start.
   - Going back is done from outside the bot's own code. First choice: systemd's own limit (`StartLimitBurst` and
     `OnFailure=`, switched off today with `StartLimitIntervalSec=0`) that starts a small rescue unit. A hang counts too,
     through the watchdog. If a wrapper is used after all it has to exec the bot (the watchdog looks at the pid) and
     pass exit code 3 through.
   - The old version needs the real data folder: `DATA_DIR=data` in `.env` is taken from the working directory and `.env`
     wins over the environment, so a copy in another folder would come up empty.
   - It never throws away a commit or an uncommitted change in the main checkout, and master stays checked out.
   - The bot that comes up tells the owner, and the run stops there.
2. **One wake holds up every other.** The scheduler waits for the whole turn of a wake or schedule before it looks at the next
   one (`scheduler._check_schedules` awaits `_execute_schedule`, that awaits `_replay_to_thread`, and that the turn), and it
   looks at no watch in that time either. Seen on 30 December at 07:00: the wake of one project's night work ran, and two
   wakes of other threads, due since 05:44 and 05:54, waited for it to finish. Each due wake starts on its own, never twice
   (`firing_wakes` knows which are on their way), and a normal limit on what runs at once stays. Worst case today: a wake that
   comes due between two steps of a chain waits on the channel lock until that chain ends, because `app.on_self_wake` only
   looks at a running instance. It has to answer "busy" when the lock is held, like `app_actions._on_offer` does.
3. **A first post to Discord that fails** leaves the run marked as working for ever (`query.py` around 466,
   `step_spawn.py` around 322 and 420). The run goes on, or ends as failed, but never stays.
4. **A restart request belongs to the thread that wrote it.** `lifecycle.check_reboot_request` gives it the thread of
   whichever session ends first after the file is there. On 30 December the note of this run came back in another
   project's thread that way. Until this is in, the one who asks writes `channel_id` and `platform` into the file itself,
   which the bot keeps.
5. **A restart does not hold everything for hours.** On 30 December new work was held from 01:03 to 04:01 for one long
   build. Six other chains stood still between two steps and a message the owner typed waited 23 minutes. While a long run
   is still going, what the owner types is answered as usual. After about 45 minutes of holding, what still runs is
   stopped and goes on by itself after the start, the way a cut-off run does since v0.102.68. A run whose own job in the
   background would be lost with it is the hard case: decide it in the build. Going on worked for all eight that the
   freeze of 29 December cut off (four single runs from the restart queue, 20 seconds apart, and four chains that went on
   at their step). Until this is in: as few restarts as possible, one for builds that land close together.

Done when: a version that crashes, one that hangs and one that cannot read the state each end with the old version up and
the state file whole, in a scratch folder with a stand-in for systemd's part. Then once by hand on the live unit, only
its settings read back, no crash provoked. A request written while another session ends first comes back to its writer, and a
run that outlasts the wait goes on after the start without a word from the owner.

**As built (30 December), where it differs from the above:**
- **No `StartLimitBurst`, no `OnFailure=`, no rescue unit.** A disk that mounts late would use that limit up, exit 3 would
  set `OnFailure` off, and a limit gives up while this has to keep trying. One small launcher in front of the bot does it,
  from a copy outside the checkout (`way-back.md`).
- "Ten minutes up" says when a version is good, not when a failed start counts: a hang takes longer than that to be ended.
- The start check also runs before anything is stopped for a restart, and it needed a scratch data folder of its own.
- A restart holds only what starts by itself, for 45 minutes at most, or two hours while a background job or a
  half-finished release or merge would be lost (`drain-queue.md`).
- The unit is not installed by the merge. `scripts/install_unit.py` does that, and there is no way back until a version
  has run well for ten minutes under it.

## Build 2. A list that's right, and quick to work through

Status: built 2026-12-30 (v0.102.73), live the same day.

Cause of "closed sessions stay": the list shows any thread whose last answer is newer than the owner's last message
(`waiting._your_turn`). Close changes neither, and only marks the thread when it has an end card.
1. **Close.** Store the moment the OWNER closed a thread, also without an end card (`recap.on_close_tap` and the app's
   close; never `recap.close_thread`, which the bot itself calls). `collect()` drops every item of that thread that is not
   newer than the close, in the same place as a snooze (`_put_off`). In `model._what_was_said` "closed" wins over
   `your_turn`, failed and killed when it is newer. Something new brings the session back. Merge and Discard count as the
   owner's answer unless something else is open. An unmerged branch is still warned about before closing and still listed
   on the project's page (finding `2026-11-20-held-branches-were-never-discarded`).
2. **Undo after closing**, in the same note where Later has it. A close empties the end card's open items, takes its buttons
   away and archives the thread (`recap.py`), and none of that can be put back. So the session
   leaves the list at once and the rest happens when the time for Undo is over. A restart in between carries the close
   out, it does not lose it.
3. **Closing the head of a family** offers "and the 4 sessions it started that are finished", by name and project. Only
   sessions it spawned, never what the owner branched off (`_find_families` counts those too), and none with an unmerged
   branch, or that works, waits, failed or was stopped.
4. **On to the next one.** After sending, closing or putting off, the note that says so gets "Next: <title>", the
   first of the Inbox. Going back to the list stays what it is.
5. **Later** gets an own time, at most 14 days away as now. "Until something new happens" is what Close does from this build
   on, so it is not a second choice there. And **"when my list is short"**: such a session comes back when three or fewer
   stand in the Inbox, one at a time, the longest away first, and after 14 days in any case. It pings nobody, since
   nothing happened in it. Today a put-off session only knows a time (`bot/engine/snooze.py`), so this is a second kind
   of record there, decided by the bot and not by each device.
6. **Nothing new is not news.** A check that runs by itself and finds nothing says so with a mark of its own at the end of its
   answer. Such an answer folds to one line and does not count as an answer: today every finished turn stamps
   `last_turn_at`, and that puts the session in the Inbox, ends a Later and brings a closed session back. So the
   decision "is this news" comes once, before that stamp. Half of it exists: a turn that says only `[TURN_COMPLETE]`
   posts no card, but is stamped. The mark counts only on turns the bot started itself, never the wording, and no mark
   means news. A failed check is always news. (135 answers of this kind in a week, after 35 of them the owner did
   something.)
7. **Rename a session.** The app has no way to do it, and a rename in Discord never reaches the app. The bot's own name comes
   first (`topic`) and is kept from the automatic title; then Discord's, in the background and through the code that
   keeps the family mark and the sleep mark, because Discord allows two renames in ten minutes and none on an archived
   thread.
8. **Projects.** Home gets a switch: Inbox | Projects. Projects lists every project; a row folds open in place and shows its
   five latest sessions plus whatever is active, with "All sessions" below. Order frozen while a row is open. Open rows
   remembered on the device. Quiet and hidden projects behind one line at the bottom. No polling per project. The desktop
   sidebar stays as it is.
9. **Pins.** Pin or unpin any session from its menu; pinned ones stand on top of Projects and in the group the app already
   draws. Stored by the bot, same on every device, never in Discord's pin slot. A pinned session stays in that group
   while it works or waits, with its state on the row: today the group only holds pinned sessions in which nothing goes
   on (`lib/sessions.ts`), so one that starts working drops into the folded line.
10. **Several at once.** Hold a row to pick it, tap others, then Close or Later for all of them, with one Undo. What cannot be
    closed just like that (an unmerged branch, work that runs) stays and is named.

Tests: `test_waiting`, `test_app_server`, `test_app_actions`, `test_session_recap`, `test_state_roundtrip`, app tests.
Done when: closing a session with and without an end card, on a copy of real state, removes it and a new answer brings it
back; undo within its time leaves everything as it was; a check with the mark changes nothing in any list and one without it
does; five random projects open with the right sessions; a pin and a name
survive a restart.

**As built (30 December), where it differs from the above:**
- **What the owner decided about a session is not a field on the thread**, but next to the forum map
  (`bot/engine/owner_marks.py`). An older version drops a field it does not know, and the bot can go back a version by
  itself since build 1 (finding `2026-12-30-an-older-version-drops-what-it-does-not-know`).
- **A question that is still open keeps a session in the list after Merge or Discard**, and so does an open choice. A merge
  the bot does by itself is no word of the owner's.
- **A later good check does not clear an old failure.** A check without news changes nothing, so the failure and its Retry
  stay until the owner does something with it.
- **Discord follows a close one to two minutes later**, with the save loop. Undo in the app takes a minute, the note with it
  stays 10 seconds.
- "When my list is short" is offered for one session only while the list is longer than three without it.
- **One count for all name edits in Discord**, two per ten minutes for each thread: sleep and wake marks, titles and renames.
- Home on a computer has no switch, because the inbox stands next to the page there.
- Only what asks for the owner, or is pinned and quiet, can be picked. "Close anyway" is only for one session at a time.

## Build 3. Pings, and sharing to the app

Status: built 2026-12-30 (v0.102.74), live the same day. Points 4 and 5 wait for the owner's answer about the share menu and
go in the first build after it. The phone said yes to pings, so point 1 is not needed.

1. The phone said no to the test of build 0: this build becomes a count on the app's icon and a sound while the app is open,
   if the phone allows those, and pings stay with Discord until there is another road. No answer yet: go on.
2. **What pings:** exactly what lands in the Inbox, through the same rule (`waitingGroup` / `asks_for_owner`), once per item
   key. Not what works or waits by itself, not a check that found nothing new, not the session that is open on that device
   at that moment. Each ping: project, session, first line. A tap opens that session. Reading or answering it anywhere
   takes the ping away. A setting per device: everything in the Inbox (the start), or only what asks for an answer or a
   decision, without finished turns.
3. **Quiet hours** hold pings; at the end of them one ping says how many came in.
4. **Share to the app** from another app on the phone: a link, text or pictures. It opens a small screen: which project or
   session, and a line to add. (19 of the owner's messages in a week carried a link, 15 began with one.) Only after a yes
   from the phone. No answer: it moves to the first build after the answer.
   - The service worker takes the shared thing in on its one address (a POST), so it never stands in an address or a log.
     It keeps it in a store of its own, because a worker cannot reach where drafts live and the app clears unknown
     pictures at its start (`outbox.ts`, sweep). It answers with a redirect.
   - When the worker is not there yet the request reaches the server: that keeps nothing and sends the phone to the app,
     which says to share it again.
   - All of that is there since build 0, and the screen that shows it back (`app/src/screens/share.tsx`). New here is
     sending it.
   - Any website can make the browser send something to that address, and the worker cannot tell that from the share menu.
     So nothing that arrives is ever sent, opened or acted on by itself: the owner picks where it goes and taps Send, and
     sees the whole text before that.
   - Android often puts a link in the text field and leaves the link field empty: look in both.
5. Long-press on the icon: "New session" and "Speak". Same condition as 4.
6. The desktop app (Electron) is left out: it has no push service of its own. Chrome on the PC works like the phone.
7. A tap only opens the session when Tailscale is on on the phone. The ping itself says enough to know what it is about.
   Discord's notifications stay on until the owner mutes them there, so both ping at first: say so in the report.

Design: `waiting.set_listener` holds one listener and it is taken; finished turns bypass it. So the push looks at the list
itself, in the server's own loop, with a compare against the keys already sent (stored, so a restart does not ping
everything again), and at most one look per few seconds.
Done when: a scripted push service receives and decrypts every kind of ping and none for a check with nothing new; a shared
text arrives in the message field in a test browser. The phone itself is the owner's tap. If its policy blocks something:
no way around the policy.

**As built (30 December), where it differs from the above** (`app-server.md`, "Which pings, and when" and "On the device"):
- **New goes by a moment and not by the item's key.** The key of a finished turn is the same for every turn, so a second
  answer would never ping. And the list shows one item per session, so a new answer behind an older merge that waits would
  not either. The bot looks at all of them and keeps one moment per session and device.
- **Reading it on another device does not take a ping away**, only answering, closing or putting it off does. The bot sees which
  session a device last asked for, not whether somebody reads it: a tab left open on the PC would silence the phone.
- **An answered one leaves the phone at the next ping or when the app opens there.** A push that only cleans up is not
  possible: Chrome shows a line of its own for a push that shows nothing.
- Notices ping too (a signed-out account, an update, a deploy that waits), also with "only what asks something".
- More than three at once are one ping with how many. After quiet hours there is one that says how many of what
  came in are still in the Inbox, and when that is exactly one it comes as itself.
- Something put off pings when its time is over, not when it comes back because the list is short or by the owner's hand.
- **No `Topic`** (finding `2026-12-30-google-keeps-four-pings-with-a-topic-and-a-push`), and the push service keeps a ping 12 hours.

## Build 4. Steering a session that is at work

Status: built 2026-12-30 (v0.102.76), live since 2026-12-31 00:14.

1. While a session works, the message field offers two ways: "Send after this" (today's behaviour) and "Interrupt now" (what
   Steer does in Discord, 35 times since 12 November). Steer's code moves out of the Discord layer into one function both
   call.
2. Messages that wait are shown under the conversation as waiting. Each can be changed, sent now after all, or cancelled.
   Today the app only says "Sent". `bot/engine/pending.py` holds them, with these limits: what it holds can have a tweet's
   text or a note of the bot added, so the owner's own words are kept next to it and only those are shown and changed; a
   change goes through the secret door again and into the event log as a new event, since that log is never rewritten;
   and after a restart a waiting message goes out by itself (`drain-queue.md`), so then there is nothing left to change.
3. The headline, step and time of a working session are at the bottom now. They stay in sight at the top while reading
   back.
4. Build & ship, and a short version (TL;DR) of a long answer, as offers on an answer.
5. Continue anyway, and "this got past everything" (`/missed`), in the same menu.
6. Files other than pictures, both ways. The app sends pictures and voice only; Discord also takes PDF, Word, text and code
   files, and a session's own file shows as a name that cannot be opened. Use `attachments.py`'s families and limits, one
   road for both. A file a session shows opens or downloads by thread, event and place, never by a path.
7. The test `own-app.md` section 6 asks for: it fails when Discord has a button or directive the app has no answer to, with
   a written list of what is left out on purpose.

Done when: scripted runs show interrupt, wait, change, cancel and both orders of a race (the run ends as the owner taps).

**As built (30 December), where it differs from the above** (`kill-steer.md`, and `app-server.md`, "What a lost phone can do"):
- **"Send now" on one that waits interrupts too**, and that one goes first, whatever waited before it. The others keep
  their order behind it.
- **No interrupt in a release or a merge.** Those are not stopped halfway: the message waits and the session says why. An
  interrupt in any other step of a chain ends that chain, with a line in the conversation and no ping.
- **Words the session had not heard yet stay in front.** When a run is stopped before it read what started it, those words
  go along with the next message. In Discord too.
- A waiting message of a guest is shown and cannot be changed.
- Only the latest answer offers Build & ship and the short version, and the short version only when the answer did not
  fit on its card in Discord. "This got past everything" is on every finished one.
- **Discord takes code files and diffs as well now**, because there is one list of kinds for both. Files over Discord's own
  size limit and `.env` files reach the session and are only named in Discord.
- A file a session sent is copied as it goes out, 27 MB each and 2 GB together at most, for 90 days. Pages (HTML, SVG) can
  only be saved and never open in the app. The installed apps cannot save a file, only show a text.
- The list of point 7 is in `scripts/test_app_parity.py`; `--list` prints what the app does not have. It has a part of
  its own, `NO_PLAN`, for **what no build here takes**: Done, the whole log, a branch's changes, the names of stored keys,
  `/fleet`, sessions from the PC, `/context`. Read that before Discord goes, and after build 5 when the real use is counted.

## Build 5. Answers written for the app, and answering in fewer taps

Status: built 2026-12-31 (v0.102.77), live since 2026-12-31 06:11, all seven points and the fix for a spawn wave that
was released early.

Why: of 614 typed messages in a week 142 were five words or fewer, 49 of them a plain "go" or "yes".
1. **A suggested reply**, grey in the empty message field. One tap puts it in, it can be changed, and it is never sent by
   itself. The answering session writes it, in a directive parsed like `/choices` (masked before scanning, not next to
   `/chain` or `/spawn`, `origin_is_sandboxed` asked), gone after any later turn. No extra model call. Stored apart from the
   `/choices` offers: each of those counts as something that waits and a thread has only one, so sharing the place would
   put every answer in the Inbox and wipe the end card's Next row. The same labels are refused as in `/choices`. Sent
   unchanged it goes with a source of its own, so text a session wrote never works as one of the quick repo commands. Not
   for anything that deletes, publishes, pays or sends: those are asked in words and answered in words.
2. **Reply to a piece.** Tap a paragraph or a numbered point of an answer and write or speak a remark on it. Several remarks go
   out as one message, each with the piece it belongs to. Text only. Picking between pictures and versions is step 3 of the
   plan about results and goals. That plan put it right after notifications; it changes the same screens, so it now comes
   after this run and builds on this.
3. **"Where are we?"** next to the short version: what is done, what runs, what waits for the owner. Same road as the TL;DR:
   read-only, its own card, nothing in the session changes.
4. **How full the conversation is**, only when it starts to matter, with "Start fresh with a summary". The server knows the
   figure only while a session works; a resting one needs it from the last run. `/reset` is not enough for this: it cuts
   the session loose and hands over recent messages, not a summary, and Retry and "ready to merge" look the session up
   by the id that is then gone. So: a function of its own that first asks the old session for a summary (read-only, the
   TL;DR's road), and says no while something runs or a branch is not merged.
5. **A message without a connection goes by itself** when the connection is back and the app is open (the login lives in the
   page, so not while it is closed; the app says that). Today it stays with "Try again". Only when it is not known whether
   it arrived, never when the bot refused it; one at a time, in order. The bot knows the id of a message it already has,
   so nothing goes out twice. After an hour it asks first: the conversation may have moved on.
6. **Links between sessions** in an answer open that session in the app. Today they are a bare number (20 answers in a week).
7. **Answers written for the app.** Every session is still told to write for Discord: no tables, no lists inside lists, under
   1,200 characters (`WORKING_CONTEXT` and the communication rules in `bot/config.py`). So the app, which draws tables
   already, never gets one: of 1,551 answers since 22 December none has a table, and 942 were longer than 1,200
   characters anyway.
   - The new rule: the first lines stand on their own, the detail follows under headings. Tables and lists inside lists are
     allowed. As short as the subject allows, without a number.
   - The app folds what stands under a heading in a long answer, and shows the first lines and the headings.
   - Marked blocks for a result, a warning and a decision, in the notation GitHub uses (`> [!WARNING]`), drawn in the colours
     of `own-app.md` section 11: amber only for what needs the owner. Code gets colours too (approved in section 8, never
     built).
   - Discord's copy stays readable: tables are rewritten there when they are sent (`apply_discord_safety`). Lists inside
     lists and marked blocks get the same, in that one place.
   - The rule about text that is meant to be copied stays as it is.

Done when: each works in a browser at phone size against a scripted bot; a suggested reply is gone after any later turn;
a message written offline arrives exactly once, also when the answer to the first try was lost; one answer with a table, a
list inside a list and each marked block reads well in the app and in Discord's copy.

**As built (31 December), where it differs from the above** (`choices.md`, `tldr.md`, `context-overflow.md`, and
`app-server.md`, "A message without a connection"):
- **An answer folds from 1,500 characters.** A line that is bold as a whole counts as a heading, because that is how sessions
  wrote them until now. A part with a warning or a decision in it stays open, and so does the first part of an answer that
  starts with a heading. Counted on 1,785 real answers: 191 fold.
- **Choices win.** An answer with both buttons and a suggestion keeps only the buttons.
- What the owner writes gets no marked blocks: "decision" and "warning" are a session's to say.
- **A session's number is a link only when the server says it is one** (`linked`). Messages from before the event log have none.
- **Remarks stay on the device until they are sent.** A message with remarks that waits can be cancelled or sent now, and
  not changed.
- **A message that goes by itself never interrupts,** also when the owner wrote it with "Interrupt now" and also when they tap
  "Try again" later: that was about what ran then.
- "Where are we?" has a command in Discord and no button there, and is never answered later than asked.
- **The line about a full conversation comes at 90% of where the CLI summarizes by itself,** about 150,000 tokens. Measured for a
  window of 200,000 only. Starting fresh is refused for more than the plan above names: anything still to come, an open
  question, a helper at work. The new session replaces the old one when it exists, so there is a way back until then.
  In the app only; Discord keeps `/reset`.
- Discord's copy is split between parts and no longer through a table, a list or a block of code that fits in one message.

**After this build: look at real use.** Count what the owner still does in Discord and why, and put the rest in that
order. A build that would not move that number can wait.

## Build 6. What only Discord tells the owner, or lets them fix

Status: built 2026-12-31 (v0.102.78), live since 2026-12-31 10:56, all five points.

1. **When the PC can't be reached, the app says so.** A ping comes in through the browser's push service, also when the
   phone is not on the tailnet, and then nothing behind it opens and nothing says why. That looks like a broken app, and it
   sends the owner back to Discord. So: a page of our own instead of the browser's, the same words in the open app, one
   line in a ping for a device that is off the tailnet, and a word on how a phone keeps Tailscale on.
2. Alerts that only exist in Discord become notices in the app and ping: failed or changed schedule, update failed, back
   after out-of-memory, monitor alert, protection missing, weekly brake, auto-fix held, undeliverable report, log finding,
   login of an account, new device, guest joined. They do not share one way out today (`NotificationService` covers a part;
   `account_alerts`, `resource_alerts` and `autonomy` post by themselves), so: list every sender, one function they all
   call. Stored briefly, "Got it" clears one. Which there are, and which ping: `needs-you.md`, "Notices".
3. Deploy or restart a project whenever the owner wants, not only when one waits for approval.
4. A pairing code from the PC, without Discord. A paired device can already make one (`web.add_device`); only the PC road is
   new. Every paired device is told.
5. Sign in to a Claude account again from the app (the Auth panel).

Done when: every sender in the list reaches the app in a test; a login is walked through with a scripted CLI.

**As built (31 December), where it differs from the above:**
- **The Inbox keeps its name.** "From the bot" stands above it, and the word "Inbox" shows as a heading only then.
- **Only the app hears** that the bot was away without being asked to restart, and that an auto-fix has no tries left. Discord
  has cards that say the same.
- **What flaps pings once in six hours.** A state that ends and comes back within that time keeps its old moment.
- A failed schedule has no "Run again" yet: nothing starts one in one call. It comes with the schedules (Build 7).
- Reading `/app devices` in Discord counts as having seen the notices about codes and devices.
- **A deploy that waits stays at the top of the project's page.** The part "Deploy" further down only points to it.
- How the last deploy went is kept in memory, for a day. After a restart only the notice of a failed one is left.
- The bot's own project has no restart there. "Restart when idle" is in Build 7.
- **The code from the PC needs the running bot.** `scripts/app_pair.py` asks it over a socket that only the same user reaches,
  and nobody in a sandbox. A session without a sandbox is that same user, so every device hears of every code.
- **No copy of the old login is kept "until the new one has answered once".** The new one proves itself first, in a folder of
  its own, and only then takes the place of the old one. A copy could be dead by then, and putting it back would look like
  a new login (`multi-account.md`, "Signing in from the app").
- **Fetching a login from the other machine is not in the app**: its message does not say whose login it is. In Discord it
  now takes only messages that a bot of ours wrote.
- "Wait with this" on an account takes it off the lists in Discord too, for a week.
- Giving the real CLI a code was never tried, only a stand-in. The first real sign-in from the phone is the test.

## Build 7. Projects and settings

Status: built 2026-12-31 (v0.102.79), live since 2026-12-31 15:14, all three points and the two ends of Build 6 ("Run again" and "Restart when idle").

1. Add a project: from a folder that is already there or new, with name check, the similar-name warning, and GitHub repo off
   by default. Hide and bring back a project; edit its line of description. All of it exists in
   `bot/engine/repo_cmds.py`: call it, do not copy it.
2. A settings page: schedules (see, pause, run now, delete, add in plain words), quiet hours, the weekly brake, version with
   restart when idle.
3. Usage per account with a forecast in words: "at this pace the week is full on Thursday". The bot keeps only its latest
   reading, so this is a straight line from the week's start to now. In the first day of a week it says "too early to
   tell".

Done when: each works against a throwaway repo folder and a scripted bot; nothing outside the workspace folders can be
picked.

**As built (31 December), where it differs from the above** (`app-server.md`, "Settings of the bot", `watches.md`, "The owner's
schedules"):
- **Settings stands on Home where "Devices and apps" was**, and that is one tap further now.
- **A folder is picked from a list the bot makes, never typed as a path.** The home folder itself is not offered unless
  `WORKSPACE_ROOTS` names it, and a folder that is a link is never offered. A folder that is there already is added as it
  is, without `git init`, as `/repo add` does.
- **`/repo remove` stays in Discord.** Hiding is what the owner needs from day to day, and it can be undone.
- A taken name is refused in Discord too now, and a name may not start with a hyphen. A GitHub repo for an empty new folder is
  made without a push, which always failed before. A project whose forum Discord refused gets it with its first session.
- **A restart that waits can't be called off**, there or anywhere else. The page says until when it waits at the most.
- **"In plain words" is what the form reads back, not what it takes.** The owner picks the days and the time and reads one
  sentence before anything is kept. No model guesses a time out of a text.
- **Schedules by clock time are new**, for `/schedule` only had intervals and one moment in UTC. The zone is that of the quiet
  hours. A time missed while the bot was away runs once when that was less than 12 hours ago.
- A new schedule may only read unless the owner turns on that it may change files. The nudges from `config/nudges.json` can be
  seen and not changed, for the file puts them back at every start.
- **A schedule goes on after the phone was forgotten**, so forgetting a device names the ones made on it. The device that
  forgets itself is out at once and does not see that list.
- **The forecast is given only for a week of which the reading is current.** With several accounts the brake counts as near by the
  one with the most left, for that is where a run would go.
- Turning the brake off from the app holds until the week starts again, by the last reading. Picking an amount while it is off
  turns it on, as `/brake N` does.
- `gh` and the forums of new projects were only tried with stand-ins. The first real project from the phone is the test.

## Build 8. The old conversations

Status: built and live 2026-12-31 (v0.102.80, live since 20:40 Dutch time). The copy ran that day from 17:27 to 18:17. Of
3,977 threads in the bot's list 3,961 are complete and 16 are gone from Discord, none failed: 159,161 messages. Two
comparisons with Discord of 20 random threads each (271 and 2,594 messages) found no difference.

1. A copier reads all threads from before the event log (22 December, about 4,000) out of Discord once, slowly (at most 2
   requests a second, steps aside when the bot itself is limited), and can stop and go on. State per thread: complete,
   gone, failed. Pictures (about 7 GB) are not copied now: the app shows them from Discord as it does today, and the copier
   fetches them in the step before Discord goes.
2. Own file (`data/older.db`). Never into the event log (finding
   `2026-12-31-the-older-conversations-are-copied-once-into-a`). Keys are filtered before writing and again on reading. The
   purge by secret name reaches it.
3. The app reads old messages from this copy first, and from Discord only for a thread that is not complete.
4. Run once live after the merge, in the background, with a count at the end: complete, gone, failed, and 20 random threads
   compared message by message with Discord.

Done when: that count is reported and the comparison has no differences that are not explained.

**As built (31 December), where it differs from the above** (`older-copy.md`):
- **It is a script run by hand, not a task in the bot**, and it goes on where it was when it is run again.
- **It doesn't look at whether the bot itself is being limited.** The bot's log has mostly limits on edits, which say nothing
  about reading, and a limit over everything hits the copier's own next request. Then it waits what Discord says and a minute,
  doubled each time in a row, and stops by itself after five.
- **A thread that Discord refuses is only written down as gone or failed after another thread did answer.** Otherwise a line
  that is down would mark thousands.
- **What is kept is Discord's message made smaller**, and what the app shows is worked out when it is read. So a later change of
  those rules works on old conversations too.
- A copy that covers a thread up to where its events begin is used too, whatever the state of a later try says.
- **113 old threads are not copied**, about 4,500 messages: control rooms, archives and monitor posts. They are not in the
  bot's list and the app can't open them. The report on leaving Discord decides about them.
- **A message that is deleted in Discord stays in the copy.** `event_log_purge.py --message ID` empties one, also for a key in a
  picture, which no search by name finds.
- The purge by a secret's name does the event log and this copy in one run.
- **The page border in an old conversation is right on both roads now.** A long answer that Discord holds in pieces was shown
  in two parts, or as loose notes, when a page began in the middle of it.
- Before Discord goes, `run --again` has to be run once more: it takes in what came since in threads without events.

## Build 9. Search

Status: built and live since 1 January 2027 at 00:53. The first index took about 95 s and is 87 MB, with 89,464 texts of
4,122 sessions. Of 440 random sentences, 436 were found on the real data. The other four were one fault, repaired with
build 10: an old answer was read again without the messages around it, which say that it is one. Over the whole copy that
hid 1,302 of the 3,726 texts that are in more than one message, and 10,163 more were found under the bot's name.

1. One search over everything: names of sessions, messages from both stores, all projects or one. SQLite's own full-text
   search, in its own file that can be thrown away and rebuilt; a purge rebuilds it.
2. A result shows project, session, date and the line, and opens the session at that place. Opening at a place does not exist
   yet: a route with an event or message id, a page of messages around it, and the way back to the newest.
3. Accents and half words work, for Dutch and English.

Done when: 20 known sentences are found and open at the right place, and a purged one is not found.

**As built (31 December), where it differs from the above** (`search.md`, and `app-server.md` for the page around a place):
- **The index holds no text and is only a hint.** Every find is read again from its own store, as it stands now, and goes
  through the filter for keys again. So what was edited, deleted or purged is not shown, also while the index is behind.
- **A purge takes the index away and does not make it again itself.** The bot does that at its next start with a device
  paired. A purge that stops halfway leaves none.
- **The index is not kept up all the time.** It catches up when the app's server opens, when the search page opens and at a
  question. No clock looks for work.
- **No totals and no order by how well something fits**: newest first, at most three from a session at a time.
- **Words of one or two letters on their own are only looked for in names.** Next to a longer word they count in full.
- **One new message in an old conversation no longer sends it back to Discord.** The copy is believed up to the first event
  when it was made at least an hour after the log began and was read to its end. Where that can't be shown, Discord is asked,
  and else the app says that messages may be missing there.
- **The first page of older messages comes without a tap**, only out of the copy.
- **Text the bot wrote for a session itself, status cards and progress are not searched.** Neither is what is inside a picture
  or a file, only the names of files.
- **Two of the fourteen kinds of question measured are over the wish of 200 ms**, on a busy machine: a very seldom word
  (about 250) and a seldom word in one project (about 205). The figures are in the finding.

## Build 10. Pages a session makes

Status: built, and live since 1 January 2027 at 06:43 (v0.102.82). The page that tries to get out gets nowhere, in the four browsers of this
machine. Not tried on a real phone.

As built, where it differs:

- **The sandbox and the content policy were not enough.** They let WebRTC and the lookup of a name through. A newer header,
  `Connection-Allowlist`, closes both, and only Chromium has it, from version 152 on. So the scripts of a page run only
  there. Every other browser shows the page without its moving parts, and the app says so.
- **Nothing opens in a tab.** The address answers only to a frame, so opening it in a tab gives one line of text.
- **Only over https.** A browser tells a server what a request is for only on a secure address, and the point above needs that.
- Where that header does nothing, `<link>` and `<iframe>` are taken out of the page too: without any script they still called out.
- A page of a session that is confined, or that a guest had a part in, never gets scripts.
- The browser's Back goes through the steps a page made before it closes the page. Close closes it at once, and so does Escape while the app has the keyboard.
- At most three pages in an answer, 5 MB each. Search finds one by its title.

A session can put a page in its answer that Discord could never show: designs side by side, a chart that can be tapped, a
report with folds.
1. One self-contained HTML file, handed over like a picture (`/image`'s rules for where it may lie, a size limit, a copy
   kept by the bot). It opens full screen from a card in the answer.
2. **Picking stays outside the page:** "Pick this one" are the app's own buttons (`/choices`) under it. The page itself can send
   nothing back.
3. `live-page.md` turned down pages of a project inside the app: foreign code next to the owner's login, a different look
   per project, a web server per project. The last two do not count for one file in one answer (nothing runs on the PC for
   it). The first one does, and is the condition for this build:
   - The page's address works with a short-lived ticket instead of the login, and answers with a policy of its own:
     `sandbox allow-scripts; default-src 'none'`, inline script and style, `data:` pictures, `frame-ancestors 'self'`. The
     `sandbox` stands in the answer and not only on the frame, so the page has no access to the app's storage either when
     somebody opens that address in a tab.
   - `_add_headers` in `web.py` puts one policy on every answer today: this one address is the exception, and the app's own
     policy gets a `frame-src` for exactly that path.
4. Discord gets the page's name and the picture the session hands over with it. The bot never opens the page itself: that
   would run a session's code outside its confinement.

First commit: a page that tries to read the login, the app's storage and the network (WebRTC and a link that navigates
away included), and to leave its frame, in a real browser, framed and opened directly in a tab. If one of those
works, this build stops there and that is written down as a finding.
Done when: that page gets nowhere, on the phone's browser engine and on the desktop, and three real examples look right.

## Build 11. The app goes on when Discord is down

Status: done in the build of 1 January 2027, all three points (`discord-away.md`). Counted on a scripted Discord with a real
gateway: nothing lost, nothing double, no run held up. Not tried in a real outage.

As built, where it differs:

- **The owner's words come from the log only when it can prove that it has them all**, which a thread from before the last
  restart never can: what was typed in Discord while the bot was off leaves no trace in the log.
- **A new session, a branch session and a new project still need Discord**, because Discord makes their thread. The app says so and keeps
  the words. Nothing of it is done later by itself.
- **What starts by itself waits two minutes for Discord** and then goes ahead, when Claude can be reached.
- Copies made later have no buttons and name files instead of carrying them.

The plan, as it was:

Discord stays a full copy. This makes the app independent of it at run time. Last, because it touches the start and the send
path, and nothing else waits for it.
1. What the owner said is read from the bot's own log first and from Discord as a fallback.
2. The app and the session map come up before Discord does, and the bot keeps trying Discord in the background instead of
   leaving the app empty. Today nothing tries again after a failed login.
3. Sending from the app works while Discord is away. The copy in Discord is made up later, in order, once.

Done when: a scripted Discord that is away at the start, drops halfway and comes back shows no lost message, no double
message and no run that hangs; the existing Discord tests still pass unchanged.

## After this run, on the owner's word only: leaving Discord

- Sessions get an id of their own (today it is the Discord thread's id). Riskiest change, a migration of live state, and
  it gains nothing while Discord still makes a thread per session.
- The link with the other machine and the login sync, which run over Discord today, get another road or stop.
- Starting without a Discord token. What happens with guests.
- The pictures of the old conversations, before anything is switched off.
- A copy outside this PC. Today Discord is, in effect, the second copy of every conversation.
- A way in when the bot itself is down: today the owner sees in Discord that it is offline.
- Trigger: the owner says so. The event log can count messages sent from the app against Discord, to help them see it.

Still on the approved list (`own-app.md`, section 8) and not in this run: changes line by line with remarks, catch-up screen,
swiping through what waits, timeline, machine panel, side by side, redo with another model, model and effort per message
(they can be set per session), a project's findings on its page, buttons on a ping, reading answers aloud, keyboard
shortcuts, other colours or a light look (the app is dark only), home-screen widget.

## How it runs by itself

- Each build is a `/spawn` from the app's thread with a complete brief; that thread writes its plan and starts its own
  `/chain`. Not one chain after the other in the app's thread: a chain holds its thread for four to six hours and every
  message the owner types there waits for it. This way the owner can talk, correct and stop all the time, and each build
  starts with a clean head.
- Next to the phone half of build 0, which runs in another thread, go the saving half and then build 1: they share no code
  with it. Build 2 changes `app/`, so it waits until that half is merged. A release takes its number from its own branch
  and nothing brings master in first, so two builds that end close together would both take the same number. So a build
  that runs next to another one takes master in and tests again as the last thing before its release, and when both are
  at that point the second waits. One restart for both when they land close together, asked for by one thread.
- A remark of the owner goes to the running build with `/reply` when it asks something, otherwise into the next build.
- Since v0.102.69 the bot itself wakes the app's thread once, when the whole chain of a build is over, with how it ended
  (`spawn-wave-join.md`). That is the signal to go on. A build longer than six hours still reports, only later.
- What that does not cover: a build that waits for the owner is only named after 45 minutes and wakes nobody. So every
  `/spawn` still goes with a `/wake` in the same reply, after 5h and then every 5h, as a safety net: it reads the thread's
  last answer, answers with `/reply` what is not the owner's to decide, and looks whether the build is in master and
  released. The bot allows 25 wakes in a row. A turn without one starts that count again, best the turn that asks for a
  restart, because the restart note brings the thread back by itself.
- A refused `/spawn` wakes nobody, and restart notes of several sessions go to the last one that asked: the `/wake` in the
  same reply catches both.
- Then: preflight, start test, the restart note and, except where the count above needs it, a fallback `/wake` of 2h in the
  same reply. After the restart: logs, smoke test, this build's own live check, a report of at most five lines with a
  picture of what is new, the next `/spawn`.
- Not merged: first look whether a run waits on the usage limit; that is not a failure, wait on. Otherwise read why and fix
  it with a new chain, once. A second failure of the same thing stops the run and says so.
- The bot went back to an older version by itself: the run stops there and says so.
- New screens: sketches in the app's thread right after the go. The run does not wait for an answer; what the owner says goes
  into the build that makes that screen.
- Other sessions finish first or go on by themselves after a restart (v0.102.68).
- From 90% of the week the brake holds the wakes. Then the rest waits for the reset, or for "Run now".

## Decisions, with the recommendation that a "go" accepts

1. Pings go through the browser's push service (Google for Chrome), encrypted. Yes.
2. Everything that lands in the Inbox pings, nothing in quiet hours, and nothing when a check by itself found nothing new.
   Yes, can be changed in the app.
3. Pictures from the old conversations stay in Discord until the leaving step. Yes.
4. A paired phone can do more: interrupt, rename, add a project, change schedules, quiet hours and the brake, restart a
   project, sign in to a Claude account. Yes, it can already give any session any order, so a lost unlocked phone gains
   little; forgetting it works from Discord and the PC.
5. Leaving Discord is not in this run.
6. The systemd unit of the bot changes once (the starter that can go back). Yes.
7. A session may show a page of its own inside the app, without network and without the login. Yes, if the first commit of
   build 10 holds.

## What came from T3 Code, and what did not

Looked at on 2026-12-29: two videos from start to end, all words and a series of stills (a user's follow-up after
two weeks, https://youtu.be/zTQ3ChkfFI8, and the maker's own, https://youtu.be/vndWIXZtD1A), its user docs, and the
release notes of v0.1.3 to v0.1.18 for new features. GitHub cuts off the longest of those lists (v0.1.10, .12, .14, .16,
.17 and .18), so a small feature can still be missing. Both videos are about T3 Code, the app around Claude Code
and Codex. T3 Chat is another product; its own pages could only partly be read. The code (`pingdotgg/t3code`) is MIT, so
small pieces may be used with its notice, not the name or logo. Nothing of it was run.

The app already had: finished steps folded to one line, older turns as one line with the own prompt as title, branching
from any answer, putting off with undo, steps and time of a working session, families of sessions, drafts, pictures and
voice, going on at a limit's reset.

**Taken:** next one after an answer, undo, own time for Later, "when my list is short" (its maker wants that one and does not
have it yet), quiet checks, rename, pins that stay in sight, several at once (build 2); share to the app, pings only for
what asks something (3); waiting messages that can be changed, the current step in sight (4); suggested reply, reply to a
piece, where are we, how full, sending by itself after a lost connection, links between sessions (5); forecast (7);
pages (10).

**Later:** changes line by line with remarks (no tap on a diff in eight days), reading aloud, a question on the side (a
branch does it), everything a session made in one list, keyboard shortcuts and a command field (nobody works from the PC
app yet), another session as context for a message, one door for other tools, drawing on a picture before sending it (the
phone's own screenshot editor does it), own groups of sessions across projects (first see what pins and families do), a
line in the conversation where the model changed, and work that only runs on usage that would be left over before the
weekly reset (an idea from the video, not a feature there; the forecast of build 7 comes first).

**Not taken:** a live progress notification on Android (needs a native app, which the phone does not allow), guest
links, other model providers, issue trackers, a terminal, a yearly overview, moving a session to another machine
(`peer-link.md` leaves that undone), a standing "chief" session (a pinned session can already start and follow others),
putting a session away by itself after a merge (its maker says in the video that things got lost that way).
