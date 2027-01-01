# Our own app: scope

A scope for replacing Discord as the owner's daily front end with an app of our
own. Section 5 says what is built. This is the reference a later session reads
before starting on the next part, so the reasons stay with the plan. Section 11
holds the design rules the screens follow.

What is still missing before the owner can leave Discord, build by build, is in
`leave-discord.md` (2026-12-29).

## 1. Goal

The owner's words (2026-12-11): "I wanna do everything that I am currently
doing. but better and prettier", with "completely our own UI/UX" and formatting
and colors beyond what Discord offers.

- Phone first. The owner's Android phone is already on the Tailscale tailnet.
- The same app on the PC.
- Discord stays as a fallback, and for any guests.
- The owner approved the full idea list (section 8) on 2026-12-16.

## 2. What the owner actually uses

Button taps in `data/logs/bot.log*` (lines `Discord button <action>`), from
2026-11-12, the oldest log kept, to 2026-12-11, counted 2026-12-16:

- start a session from a repo's control room (`new_repo`): 221
- mode switches: 231 (`mode_set` 182, `mode_build` 39, `mode_plan` 5, `mode_explore` 5)
- `merge` 58, `effort_set` 43, `kill` 25, `steer` 21, `tldr` 18, `build_and_ship` 13
- `retry` 8, `branch` 7, `reboot_repo` 7, `approve_deploy` 5, `resolve_merge` 5

Most input is typed text and Dutch voice notes (transcribed by
`bot/services/audio.py`). Slash commands are barely used. Chains, spawn waves,
wakes and watches run unattended. Finding
`2026-11-15-needs-you-list-on-the-live-state-what-it-shows` estimated 22 threads
in 9 repos waiting on the owner.

So when the app takes over actions (phase 4), the ones to get right first are
starting a session in a repo, talking to it (text and voice), switching mode
and effort, and merging what it built.

## 3. Why not a 1-1 mirror of Discord

These three greps were run on 2026-12-11 and again on 2026-12-16, unchanged.
Everything else in this section was counted on 2026-12-16.

```
grep -rEn "\.(send|edit)\(" bot/discord/*.py | grep -v adapter.py | wc -l   # 229
grep -rEn "messenger\.(send_|edit_)" bot/discord/*.py | wc -l               # 21
grep -rEn "messenger\.(send_|edit_)" bot/engine | wc -l                     # 331, in 30 files
```

- **The output seam covers the engine, not the Discord layer.** The engine's
  session output goes through the Messenger (`bot/platform/base.py`): about 331
  send/edit calls across 30 files in `bot/engine`. The Discord layer's own
  surfaces mostly skip it: about 229 lines in `bot/discord` outside
  `bot/discord/adapter.py` call `.send(` or `.edit(` on a Discord object
  directly (messages, and channel edits such as renames and archiving), against
  about 21 Messenger calls there. That pattern also misses 75 more lines of
  interaction replies (`send_message`, `edit_message`, `edit_original_response`),
  so 229 is a floor. The Ark dashboard, Control Rooms, the usage-gate
  Run/Queue/Cancel card (`bot/discord/usage_gate.py`), peer cards
  (`bot/discord/peer_link.py`), account alerts (`bot/discord/account_alerts.py`),
  thread titles (renamed in `forums.py`, `idle.py` and others) and tags
  (`tags.py`) never pass the Messenger.
- **What does pass is already shaped for Discord.** The engine splits results
  with `messenger.chunk_message` before sending (2000-character pieces on
  Discord, cut between two parts of the answer and sized after tables, marked blocks and deep
  headings are rewritten for Discord), and collapses long results behind an Expand button. A mirror would receive the pieces, not the
  answer. (`markdown_to_markup` is a passthrough on Discord, so it changes
  nothing.)
- **The inbound pipeline lives in `bot/discord`.** `on_message` and
  `_route_screened` in `bot/discord/bot.py` (about 280 lines: access check,
  quiet-hours presence, secret door, attachments, thread adoption, ctx),
  `secret_door.py`, `attachments.py`, `thread_ctx.py` (`_ctx`),
  `interactions.py` (36 entries in `_ACTIONS` plus the `ark:`, `wizard:`,
  `auth:` and choice prefixes), `slash_commands.py`. About 5,400 lines in all.
- **Owner intent is read from Discord history.** `owner_messages` in
  `bot/discord/adapter.py` skips bot authors and non-owners. It feeds the judge
  (`bot/engine/judge.py`), the plan check (`bot/engine/plan_check.py`) and the
  end card (`bot/engine/recap.py`), and priming reads the thread too
  (`build_prime_briefing` in `bot/discord/forums.py`). A webhook echo of text
  typed in the app would be invisible to all of them.
- **Threads are keyed by Discord thread id.** `ThreadInfo` in
  `bot/discord/forums.py` lives under `platform_state["discord"]`, and
  `bot/engine/waiting.py` reads that key.
- **Telegram precedent.** The bot began on Telegram (2026-02-24). v0.2.0 added
  Discord on 2026-03-13, behind the same Messenger seam. Of the 137 commits
  from then until the strip, 60 touched `bot/discord` and 4 touched
  `bot/telegram`, and Telegram was stripped four days later, on 2026-03-17
  (5e0e76a). The strip commit and its changelog entry give no reason. What the
  history shows is that work followed the front end the owner used, and the
  other one stopped getting features within days.

## 4. Architecture end state

- **An append-only per-thread event log**, written by the bot: messages, cards,
  buttons, edits, taps, progress. It becomes the source of truth for history,
  owner intent (judge, plan check, end card) and priming. Front ends render
  from it. The existing logs are not this log: `data/history.jsonl` (one line
  per finished session), `choices.jsonl`, `plan_checks.jsonl`, `results/*.md`.
- **Events carry unformatted content** (markdown, structured card fields), not
  Discord-chunked text, so each front end formats for itself.
- **A neutral thread store**, moved out of the Discord state.
- **One inbound path** for text, voice, attachments and taps, used by both front
  ends. The secret door runs first. Access is keyed on owner identity rather
  than a Discord id. Quiet-hours presence is recorded from any front end.
- **Server:** aiohttp inside the bot, plus a per-device pairing token (store
  only its hash). Never trust Tailscale identity headers alone: any session on
  this machine can reach the port and forge them. Built without `tailscale
  serve` in front, which was the first plan: changing that needs root on this
  machine (no operator is set). The bot listens on its own tailnet address
  instead (`app-server.md`). For https, which the microphone needs, the owner can put
  `tailscale serve` in front later with one script; every device then pairs again.
- **Client:** one set of screens (React, Vite, Tailwind with shadcn), served by the bot
  and shown by an app to install on Android and on the Linux desktop.
  **Decided 2026-12-25:** the owner wants a real app and no web page. **Built the same
  day** (`shells.md`): a small Android app with one web view and a desktop window with a
  browser engine of its own. The screens stay on the server, so a change there reaches
  every device with a restart of the bot and no update of an app, and the rules for
  snooze, voice, settings and secrets have no second copy. Not chosen: every screen built
  again natively; Tauri on the desktop, whose web view on Linux has no microphone that
  can be relied on. An installable web page (PWA) was the first plan and was dropped that
  day, because that is still the browser. Leaving Discord entirely is the end goal, so
  Discord as a fallback (section 1) is a stage and not the end.
  **Added 2026-12-27: the page can be installed from Chrome as well.** The first real
  phone refused the APK through a device policy against apps from outside the Play Store
  (`shells.md`), and we do not work around such a policy. For Chrome a server makes a
  small app out of the manifest and Google Play installs it
  (https://chromium.googlesource.com/chromium/src/+/HEAD/chrome/browser/android/webapk/README.md),
  so that may be allowed where an APK from elsewhere is not. **It works on that phone**
  (the owner, 2026-12-28), installed from the page as it was before it had a manifest, which
  can leave Chrome's own bar in the window. Installing it again is not tried. The APK and the
  desktop app stay as they are.
  Two things follow from it. The manifest goes to that server, so take it that the address
  of the bot does too, but no login and nothing of a session. And when no app can be made,
  Chrome leaves a shortcut (https://web.dev/learn/pwa/installation): on the home screen
  only, not among the apps, with Chrome's mark on the icon.
  What Chrome asks for (https://web.dev/articles/install-criteria, read 2026-12-27):
  https, a manifest with a name, icons of 192 and 512 pixels, a `start_url`, a `display`
  that is not a browser tab, and no `prefer_related_applications`. Then one tap and about
  30 seconds on the page. A service worker is not on that list. There is
  one since 2026-12-30, for pings and the share menu, and since 2026-12-31 for a page of its own
  that says the PC can't be reached. It never answers for a page or a file that the server answers
  for, and keeps no copy of the app (`app-server.md`, "Pings").
  Still planned and not there: a local copy of threads on the phone that shows first and
  syncs after, and carrying on from a log cursor after a dropped connection.
- **Push:** Web Push. It was the first plan, went with the PWA, and is back now that the
  page can be installed. The road is there since 2026-12-30, first with a test ping and
  the same day for what lands in the Inbox. Whether it works on the owner's phone is still
  to be seen, see "What comes next" in section 5.
- **Voice:** Chrome records webm/opus and stops on screen lock. Built 2026-12-25, with
  the real type and name of a clip. The language stays automatic, because the owner
  speaks Dutch and English.
- **Discord is also a transport today:** the peer link
  (`bot/discord/peer_link.py`) and credential sync
  (`bot/services/auth_sync.py`). Both must move, or deliberately stay, before
  Discord becomes optional.

## 5. Phases

Discord keeps working at every step.

1. **Event log in shadow mode.** Written where the engine hands content to the
   Messenger (before any chunking, see section 4) and by the inbound path.
   Nothing visible changes. Surfaces the Discord layer draws on its own
   (section 3) are not in it yet: the app will draw its home and repo pages
   from bot state, and the cards that wait for a tap (the usage-gate card in a
   session thread, the peer link's Run once card) have to reach the log before
   phase 4.
   **Status: built 2026-12-22** (`docs/design/event-log.md`), and compared with
   the 12 busiest real threads on 2026-12-23 (`python scripts/event_log.py check
   <thread_id>`). Answers, messages, cards and taps are in the log. Missing are
   lines about a renamed thread, the "picked" notes, the post that says a wave is
   complete with its progress card, the first post of a thread, and one message
   without text.
2. **Read-only app on that log:** home, live sessions, chain pipelines,
   spawn-wave trees, search. Actions deep-link into the Discord thread.
   **Status: built 2026-12-23**, and search on 2026-12-31 (`search.md`). The foundation of 2026-12-22 had
   three looks to choose from. The owner chose the Calm style on 2026-12-23, with
   a dashboard as home, a page per project and sessions grouped in families, and
   the other looks were removed (`app/README.md`). The server, the login and the
   real data came the same day (`docs/design/app-server.md`). The app asks again
   every few seconds while it is on screen. It keeps no copy of a thread on the
   phone yet.
3. **Lift the inbound pipeline and the thread store out of `bot/discord`.**
   Until the neutral store lands, a session started from the app still creates
   a Discord thread, so ids stay valid.
   **Status: a first piece, 2026-12-24.** A typed message and a tapped answer take
   one path from Discord and from the app (`bot/discord/inbound.py`). It still
   lives in the Discord layer and still needs the Discord thread.
4. **Actions in the app:** type, talk, tap, merge, kill and steer, settings,
   push. From here the app is the owner's daily driver.
   **Status: typing and tapping an answer, built 2026-12-24**
   (`docs/design/app-server.md`, "Sending"). Each message is copied into the
   Discord thread.
   **Merge, discard and stop, built 2026-12-25** (same doc, "Merge, discard and
   stop"). **An inbox, "Later" and voice, built 2026-12-25** (`needs-you.md`, "Snooze",
   and `app-server.md`, "Voice, pictures and files" and "Https"). **Starting a session in any project, typed
   or spoken, and choosing mode, effort and model, built 2026-12-25** (`app-server.md`,
   "Mode, effort and model"). **An app to install on Android and on the Linux desktop,
   and devices managed in the app itself, built 2026-12-25** (`shells.md`, and
   `app-server.md`, "Devices"). **Installing the page from Chrome, built 2026-12-27**
   (section 4, "Client"). **Sending and seeing pictures, a session that opens at its latest
   answer, and folded prompts and steps, built 2026-12-28** (section 11, and
   `app-server.md`, "Voice, pictures and files"). **One list instead of "Needs you", a sidebar on
   a computer, a group "Waiting", and no more ways out to Discord, built 2026-12-28**
   (section 11, and `app-server.md`, "The two doors for a button" and "Older messages"):
   start a held session now, retry, continue a paused chain, close, branch, approve a
   deploy, answer a key request or a held message, and read what was said before the log.
   Starting sessions and changing settings were the most used
   taps left in Discord: from 2026-12-11 on 72 for a new session, 41 and 25 for the mode,
   12 for the effort, and nothing else reached 10. Not there yet: slash commands.
5. **Discord becomes one of two front ends**, and after that the owner leaves it
   (decided 2026-12-25). Guests stay on Discord. The app is owner-only, with no guest
   path.

**What comes next, and why in this order:**

- **Notifications.** Without them the owner still has to look at Discord to know that
  something needs them. The login is in the page's own storage, where the native code of
  the app cannot reach it, and it should stay there: it can do everything. So the page
  hands the app a second credential that can only receive pings and nothing else, over a
  message listener that Android binds to the one address of the bot. Still to be chosen
  is what carries the ping: Firebase (reliable while the phone sleeps, and it passes
  Google) or a connection of our own (nobody in between, and the phone's battery saver
  works against it). Either way it takes one new APK.
  That is all for the APK, and a phone that refuses the APK gets nothing from it. The page
  installed from Chrome has a third way, Web Push: it needs a service worker, passes
  Google too, and takes no APK. **That is the one being tried, built 2026-12-30**
  (`app-server.md`, "Pings"): "Turn on notifications" in Devices and apps, then everything in the
  Inbox or only what asks something, and "Send a test".
  The owner's phone still has to show two things: that a ping arrives and is shown, and
  that the app is in its share menu once it is installed again. Sending what was
  shared waits for that answer (`leave-discord.md`, build 3).
- **A copy of the older conversations.** What was said before 2026-12-22 is copied once
  from Discord into a file of its own, and the app reads that first (`older-copy.md`). Until
  a thread is copied it is read from Discord each time.
- **A way in without Discord.** There is one since 2026-12-31: `python scripts/app_pair.py` at the
  bot's machine asks the running bot for a code (`app-server.md`, "Devices", rule 10), and a
  Claude account is signed in again from the app (`multi-account.md`, "Signing in from the app").

## 6. Guards against the Telegram failure

The Telegram history (section 3) shows work following the front end the owner
uses, and the other one going stale within days. Three guards:

- **A parity test** that lists every callback action and directive and fails
  when the app has no handler for it. **Status: built 2026-12-30**
  (`scripts/test_app_parity.py`), slash commands and forms included. What the app
  does not have stands there with the reason, and with the build that takes it.
- **A harness that fails on new direct discord.py sends** of session content
  outside the adapter.
- **Switch to the app as daily driver as soon as phase 4 lands**, so the owner
  notices a gap the day it opens.

The same drift will hit Discord once the owner moves, and guests stay there
(phase 5). Whether the parity test should also run the other way is open.

## 7. Must not break

- The secret door on every typed and spoken input.
- The judge, the plan check and the end card seeing what the owner asked.
- Quiet-hours presence.
- The peer link and credential sync.
- Guest confinement (`access.json` is keyed on Discord ids).

## 8. Feature list (approved by the owner)

**Overview**

- Home screen: needs-you, live sessions, usage per account, repos. Replaces the
  Ark, the control rooms and forum tags.
- Sidebar grouped by repo and state, pinning, search across every session
  (built 2026-12-31, `search.md`).
- Repo pages replacing control rooms: branches, merges, findings, schedules,
  deploy, sessions.
- A Live page per project with what the project itself puts out: a scan, statistics,
  events, the state of a server. Built from blocks, hooked up by the project's own
  agent (asked for and approved 2026-12-24). **Status: built 2026-12-24**
  (`docs/design/live-page.md`), no project is hooked up yet.
- Timeline of schedules, wakes and watches. Machine panel (memory, CPU, what
  runs, both machines). Usage charts and a forecast ("weekly limit Thursday at
  this pace").

**Reading a session**

- Session view: no 2000-character splits or truncated titles, collapsible tool
  calls, colored diffs, inline images (**Status: built 2026-12-28**), a fixed mode/effort/model bar.
- Answers as a headline with folded detail. **Status: built 2026-12-31**, with marked blocks for a
  result, a warning and a decision (`app-server.md`, "An answer on the screen").
- Chain pipeline view (plan, check, build, review, verify, merge). Spawn waves
  as a tree.
- Live peek at a running session (current file and command) with Steer inline.

**Acting on it**

- Branch diff viewer with Merge and Discard. Comment on a diff line and it goes
  to the session as a steer.
- Branch from any message (`bot/claude/session_fork.py` and `_handle_branch`
  in `bot/discord/interactions.py` already do this, only on result cards today).
  "Redo with another model or more effort".
- Side-by-side tries: one prompt in 2-3 branches, keep the best.
- Triage mode: swipe through waiting threads as end cards (what it did, what it
  decided, what is open, from the recap end card including the Decided line of
  v0.102.44) with Merge, Reply, Close, Later.
- Catch-up screen: what merged, what failed, what the bot decided during quiet
  hours, each with undo.
- Snooze a thread. **Status: built 2026-12-25** ("Later", `needs-you.md`).

**Talking to it**

- Model and effort chosen per message in the compose box.
- Compose: voice (**Status: built 2026-12-25**, tap to record, several clips and typed
  text in one message, written out only when it is sent), pictures (**Status: built
  2026-12-28**, from the phone, the camera, a paste or a drop), Android share target. Queued
  messages ("send when the build finishes").
- Walkie-talkie mode: answers read back aloud for a hands-free back-and-forth.

**Feel and reach**

- Instant feel: local copy first, sync behind it. Replies that resume after a
  dropped connection.
- An app to install, on Android and on the PC. **Status: built 2026-12-25**
  (`shells.md`). The owner uses the page installed from Chrome since 2026-12-28.
- Push notifications, **Status: built 2026-12-30**. Buttons on them are not there, see
  "What comes next" in section 5.
- Long-press app icon shortcuts ("new session in <repo>") and a home-screen widget.
  Both are possible now that there is an Android app.
- PC: the same app with 2-3 sessions side by side, syntax highlighting (**Status:
  built 2026-12-31**, on the phone too), themes,
  keyboard shortcuts.

Dropped on purpose: sharing results with other people, a multi-provider model
picker.

## 9. Open source to borrow from

Found by web search between 2026-12-11 and 2026-12-16. The repos were not
opened, so confirm each license before copying any code.

- **TWICC** (https://github.com/twidi/twicc): Python, indexes the CLI's
  `~/.claude/projects` JSONL into SQLite, usable on mobile. License unconfirmed.
  Closest to the read-only phase.
- **Streamdown** (Vercel, https://vercel.com/changelog/introducing-streamdown):
  streaming markdown renderer, Apache-2.0 per listings.
- **vibe-kanban** (https://github.com/BloopAI/vibe-kanban): Apache-2.0,
  sunsetting. Board layout ideas.
- **CloudCLI / claudecodeui** (https://github.com/siteboon/claudecodeui):
  AGPL-3.0, reference only.
- **Happy** (https://github.com/slopus/happy): Expo app plus an encrypted relay.
  Upstream license unconfirmed. The relay is more than this needs.
- Crystal is deprecated in favour of Nimbalyst. opcode shows no commits since
  2025-10. Anthropic's Remote Control exposes one session only.
- None of them replaces the bot: they are viewers over the CLI, with no chains,
  review, merge or spawn waves.

**T3 Chat** (closed source) lessons: an instant local-first UI, resumable
streams through a chunk log, branching, a per-message model picker, sidebar and
search. Theo changed databases several times before settling on Convex. The
lesson is to pick the sync model first, and for one user on one machine the
bot's own log plus a copy on the phone is enough. Open clones worth reading:
thom.chat (MIT, SvelteKit with Convex), z1-chat (resumable streaming).

## 10. What this doc does not establish

Phases 1 and 2 have code, and the first parts of 3 and 4. The server was checked
on a copy of the live data (counts, timings and the shape of every answer) and the
app in a desktop browser at phone size with an invented bot. The owner uses the app on
their phone since 2026-12-24. Pictures, and where a session opens, were only checked in
that browser: the photo picker, the camera and a pinch on a real phone are open. Merge,
discard and stop were tried on a throwaway repo and on the invented bot, not yet on a
real session. The usage numbers are one month of logs. What was and was not tried of the
installed apps is in `shells.md`. The phase order comes from
reading the code; what is left of phases 3 to 5 has not been sized or tried. The
Telegram reading in section 3 is inferred from commit counts, since no reason for the
strip was recorded.

## 11. Design rules (agreed with the owner, 2026-12-23)

**Colour**

- A status colour has one meaning and is used for nothing else: amber needs the
  owner, green runs, red failed, a white ring is the owner's turn, a grey check
  is done. `app/src/components/status.tsx` is the only place that maps a state
  to an icon, a colour and a word, and a state is never shown by colour alone.
- A project colour is one of five and never amber, green or red. It follows from
  the name (`app/src/lib/project.ts`), so it is the same everywhere. With 30+
  projects the colours repeat, so the name always stands next to it.
- Amber buttons only where something needs the owner.

**Order** (`app/src/lib/sessions.ts`)

- There is one list, the inbox: everything that waits for the owner, the newest on top,
  one row for a session with everything it started. "Needs you" was a section above it
  until 2026-12-28. The owner did not need two places for the same thing.
- The mark on a row says why it is there, and **amber is only for what needs an answer or a
  decision**. A failure is red, and an answer to read is a white ring.
- Thin lines above the list, closed until you tap them: what waits outside a session (a
  deploy, an update, an account), what is working ("3 working, 1 stalled"), and what is
  waiting. What was not sent stands above all of it. Under the list is
  a line for what is put off. A line that would be empty is not there.
- **"Waiting" is a session that goes on by itself**: it wakes at a time, watches a job, or
  its start is held for usage, the brake or a restart. Asked for on 2026-12-28, because it
  is neither the owner's turn nor work that is going on. The row says what it waits for and
  until when. A session that waits for others it started stays under Working while those
  run. What only the owner can end stays in the list, and so does what should have started
  more than 10 minutes ago (`app-server.md`, "What a session's state is").
- **On a computer (1024 px and up) that list is a sidebar** next to every page, with the
  session beside it. It keeps its own scroll place, marks what is open, and is the same
  list as home on a phone. Home then shows projects, usage and what waits outside a
  session. The list is drawn once per page, so it is never read out twice.
- **On a phone Home has two sides: Inbox and Projects**, with an address each
  (`#/?view=projects`). A project opens in its place: its five latest sessions, whatever is
  active, and "All sessions" to its page. Pinned sessions of all projects stand above the
  projects, and an opened project says how many of its own are there. Which ones are open is
  kept on the device. **Nothing changes place while one is open**: the order is made again
  when all are closed and the bot answers, or when the owner comes back from the Inbox side.
  A project where nothing happened for 14 days, and a hidden one, is behind one line at the
  bottom. Usage and the devices are on the Inbox side. A computer has no switch, because the
  inbox is next to the page: there all of it is one page.
- **What the bot itself has to say stands above the Inbox** ("From the bot": a schedule that failed, a
  new device), only while there is something. Each has "Got it" and opens what it is about. Amber
  is for the few that ask something, a red icon for what went wrong (`needs-you.md`, "Notices").
- Active sessions stay above finished work. The owner did not want them pushed down.
- What runs is folded away, so an answer comes before it: a family is in the list
  when one member answered, also while another works. The exception is a session that
  waits for the ones it started itself. A branch does not count as that.
- **Pinned** is a group on the page of a project: every pinned session that does not ask for
  the owner, also while it works or waits, the first one pinned on top. One that does ask is
  in the inbox group above it, so it is there once. Home's inbox and the sidebar have no such
  group. Pin and Unpin are the first line of the menu of a session. A pin stays when the
  session is closed or put off, until the owner takes it away.
- **Rename** is under it in that menu: a field in the same sheet with the name as it is now,
  selected, so typing replaces it. A name of the owner's is never changed by the bot again.
- After sending you are back where you came from, and the session is gone from the inbox
  until it answers. That holds for text, a tapped choice and a session started from a Live
  page. On a computer you go to home, with the list where it was. A choice leaves only once
  the bot took it, and so does a tap that gets the session to work or closes it. Merge,
  discard and stop stay where they are. "New session" is the exception: that opens the
  session it made.
- **Closing has an Undo** in the note that follows. The note stays 10 seconds, or longer
  while it is held, and the bot takes an Undo for a minute. One that closed several
  names what stayed open, with the reason. The question before it is only there when
  something would be left undone, or when it started sessions that are finished: those
  are named and go along, unless the box is cleared.
- **On to the next one.** After sending, closing or putting off, the note also has a line
  "Next: <title>", the first of the inbox that is not what you just dealt with. It comes
  from what the device knows already, is chosen once and does not change under a finger,
  and is not there when nothing waits. The app never goes there by itself. Such a note
  stays 10 seconds.
- **Several at once.** Hold a row of the inbox or of a project for half a second and it is
  picked, and from then on a tap picks. "Select" above the list does the same for a mouse or
  a keyboard, and every row is a checkbox then. The bar at the bottom has how many,
  Later, Close and Cancel, and it all goes in one request with one Undo.
  - Only what asks for the owner, or is pinned and quiet, can be picked. What works, waits
    for a time or is not a session is dimmed and does nothing.
  - The list stands still while you pick, and is up to date again right after.
  - Back and Escape end the picking first, and so does another page. Nothing is kept of it.
  - A finger that moves scrolls and picks nothing. The click after holding does nothing,
    and the browser's own menu stays away from a finger, not from a mouse.
- "Later" is on everything that waits: in 1 hour, tonight (20:00), tomorrow morning
  (09:00), each with the time it means, in the time of the phone, a time of your own up to
  14 days ahead, and "When my list is short": then it comes back one at a time once 3 things
  or fewer are left. That one is not offered while the list is that short already. In a
  family it is for the member that asks. Undo is in the note that follows.
- Everything leaves the list 2 days after it began to wait, also a question or a failure,
  and keeps its mark in the archive of its project. The lists in Discord keep their own
  ages.
- A row moves when its state changes, not on every new line of output.
- A session without any run on record says "No record". It goes to the archive
  and is never called done.
- The archive is what is done or closed, plus what waited longer than 2 days. It
  is folded, newest first, and says that nothing is deleted. A pinned session
  stays out of it.

**Families**

- A family is a parent session with what it spawned and what was branched from
  it, across projects, named after the parent. It is one row that opens on tap,
  and stays active while any member runs or needs the owner.
- The parent's project shows the whole family. A member's own project shows only
  its own sessions, each with a line that names the parent and its project. No
  session is listed twice on one page, so a pinned member of a family that is
  shown stays inside it. The server leaves such members out of `threads`.
- Rounds are the parent's spawn waves. A branch has none, and neither has what
  another member started: that one's rounds are its own.
- A session that waits for its place counts as running, and says "Queued".
- The biggest real family has 288 members (counted 2026-12-23). So active
  members are sent in full and finished ones as counts per project, with a page
  of them on request.

**A branch is not a spawned child.** `ThreadInfo.branched_from`
(`bot/discord/forums.py`) holds the thread a Branch button was tapped in. It is
separate from `parent_thread_id` on purpose: `bot/engine/waiting.py`, the spawn
wave join and others read that field as "a bot started this and waits for it",
so a branch would vanish from "Needs you" and could join a wave. Threads
branched before 2026-12-23 have no value, and only the app's server reads the
field. `scripts/test_branched_from.py`

**Opening a session** (`app/src/lib/newest.ts`, `app/src/components/newest.tsx`)

- It opens at the start of the last answer, or at what it asks, or at what it is doing now
  when there is no answer yet. Before 2026-12-28 it opened at the last message sent to it,
  and in 78 of 117 real sessions that was a long automated prompt with all its steps under
  it, so the owner had to scroll every time.
- A session that was read before comes back at the old spot at once, from memory. When the
  first fresh answer of the server has something newer than what was in sight then, the page
  goes there, once and without animation. Only a new answer or a new open question counts,
  never a new step or an edit.
- That is the one time new content moves the page, and it does not happen once the owner has
  scrolled, tapped or typed. What comes in later never moves it, and neither does coming back
  to an app that was in the background. A round button above the text box leads to the newest
  whenever that is out of sight.
- **What goes on now stays in sight** while the owner reads back (2026-12-30): its headline, what
  it does and for how long, on a line that hangs from the bar. It takes no room in the page, so
  nothing moves when it comes or goes, and it is only there while the thing itself is not. Its
  words are not in a live region. The state in the bar is, and that says it once when it changes.

**Folding** (`promptKind` and `isStep` in `app/src/lib/turns.ts`)

- A prompt that nobody typed is one line: what kind it is and how it starts. The owner's and
  a guest's own words are never folded.
- The steps of a run that is over are one line, in every turn. What failed or asks something
  stays in sight. What finishes while it is being read stays open.

**Pictures** (`app/src/components/pictures.tsx`, `gallery.tsx`, `viewer.tsx`)

- On a phone the picture button asks "Photos" or "Camera". One file field would do for both,
  but on Android 14 and 15 Chrome can show only the photo picker for it, without a camera.
  That comes from reports
  (https://community.glideapps.com/t/image-picker-does-not-show-camera-option-in-chrome-android/74777,
  https://blog.addpipe.com/html-file-input-accept-video-camera-option-is-missing-android-14-15/),
  not from an official page and not from a phone of ours. With a mouse it opens the files at
  once.
- They stand with the answer and not among the steps: one at its own shape, more in a grid of
  squares. The room is kept free before they are in. A tap opens it over the whole screen, and
  the address says which one, so Back closes it.
- A picture that is gone says so in its place, and does not send anybody to Discord.

**Files a session sent** (`app/src/components/sent-files.tsx`)

- A text opens over the page, as plain text with its own scroll, with "Copy all of it" and
  "Save". A very long one shows its first 200,000 characters and says so; copying and saving
  take all of it. Anything else has only "Save".
- The installed apps cannot save a file, so there it says to open the bot in the browser.

**Pages a session made** (`app/src/components/made-page.tsx`)

- A card in the answer with the title, and the picture when there is one. That picture belongs to
  the card, so it is not in the row of pictures once more.
- A tap opens it over the whole screen, under a bar of the app with the title, "Made by this
  session" and Close. The bar is never the page's, so it is always clear whose words those are.
- Choices that are still open stand under it as well: the same buttons as in the answer. What was
  picked stands there as one line.
- It says why when a page has no moving parts, and when it can't be opened at all.

**Older messages** (`app/src/lib/older.ts`)

- What was said before the log began is read when the owner asks, about 50 at a time, above
  what is there. It comes from the bot's own copy, or from Discord when that does not have it. What is on screen keeps its place. Not every old message is an answer, so a
  long automated prompt is folded there too.
- A session that is all from before opens with them, at its last answer.

**Motion**

- Only position and opacity move, through React's own `<ViewTransition>`
  (`app/src/components/motion.tsx`), with no animation library. No see-through
  blur, it stutters on Android.
- `prefers-reduced-motion` turns all of it off, and a browser without support
  just switches pages. Back has to work with and without the animation.
- A transition name is used once per page, also when a thread shows up twice.

**Refreshing is quiet.** New data never moves what is on screen, closes what is
open or folds a turn while somebody reads it. When asking again fails, the page
keeps what it had and says "This is from earlier". Text that was removed from the
log goes from the phone at the next answer.

**No ways out to Discord** (asked for 2026-12-28). What waits for the owner is settled
where it is shown. No screen links to Discord, and a harness keeps it so
(`test_no_way_out` in `scripts/test_app_build.py`). One place names it, because nothing
else can do it from away: the pairing page (`/app pair`, next to the command for the PC). What the app cannot do is not hinted at with a dead button. It is listed in
`app-server.md`, "Known limits". Sample data sends nothing and says so.

**Only what works now has a button** (`components/acting.tsx`, `actions.tsx`, `held.tsx`)

- The bot says what can be done, not an old message. So a button that is there does
  something. The words for each one are in one table (`lib/doing.ts`).
- A decision shows what it is about before the button: the whole command of a deploy, the
  name of a key with its project and the reason, the commits of an update. Never the value
  of a key.
- **A project's page can send it out at any time** (`components/deploy.tsx`): the command, where
  it runs when that is not the project's folder, who works there now, and how the last one went.
- The branch is one card at the end of the thread, where the reading ends. Stop is at
  the bottom of the panel of the run it stops.
- What cannot be undone asks once more, in the same place, and says what happens. The
  keyboard lands on Cancel, so Enter does no harm. Approving a command and giving a key ask
  too. Merge is one tap: it keeps the work.
- While something is going on there is a line that says what, and no buttons. It also
  shows a merge that was started in Discord.
- When it was too late, the reason stays readable, also when the buttons are gone.

**Live shows results** (`docs/design/live-page.md`)

- Results come first: figures, lists, charts. How a job is doing is not on it, and
  neither is a log.
- Every section says from when its figures are. Old ones are dimmed and say so in
  words, so a stopped project never looks current.
- One look for every project, from the same few blocks. A block is a form and never a
  subject. A project does not pick colours or a layout.
- How a result stands is a grey icon next to a word (`components/live/tone.tsx`). The
  status colours keep their meaning, so nothing on this page is amber, green or red.
- One series per chart, in the project's colour. Bars under zero are grey, and they
  hang below the line. The same figures are there as a table for a screen reader, and
  a tap on a bar says its value.
- What does not fit is on a page of its own behind the row, one level deep.

**Starting a session** (`components/new-session.tsx`, `screens/ask.tsx`)

- "New session" is on top of home and of a project. Home asks which project first, in a
  sheet with a search field: what was used last on top, hidden ones at the bottom and
  marked. The name of a project is the only thing on a row.
- Mode, effort and model are one quiet row above the text box. What the bot does anyway is
  called the default ("High, default"), and nothing has to be chosen before you can send.
- In a session the same three are behind one button in the text box, in one sheet. A tap
  counts at once and goes back with the reason when the bot refuses. While something runs
  it says that the change is for the next message.

**Search** (`screens/search.tsx`, `docs/design/search.md`)

- One field, and under it three choices: Everything, My words, One project. There are no other
  filters, no saved searches and no totals.
- Names of sessions come first, three of them, then what was said, at most three lines of a
  session. The words are marked in yellow with a line under them, the only yellow in the app.
- What it could not look at is said under the list, in one line.

**Opening at something that was said** (`components/landing.tsx`)

- The line itself is on the screen, in whatever fold it is. Its mark fades by itself.
- The text box makes room for one line that says these are older messages, with "To the newest".
  Scroll down far enough and it is the ordinary conversation again, without a jump.

**Voice waits for Send.** Tap to record, tap to stop, and it is a small chip next to what
you type: play it, take it out, or record another. Nothing is written out before you send
it, and there is no question after it. The microphone is always there, and where it cannot
work it says why and what to do. The recording bar has no colour of its own: red stays for
what failed.

**Sending is honest.** A message is a pale bubble until it is in the thread, and
says what happens to it: sending, sent, not sent, or held because it may contain a
secret. "Sent" only after the server said so. When no answer came the app says that
it does not know, and trying again cannot send it twice. Text is never lost: a
draft and an unsent message survive a reload and a new login, with their voice clips.
