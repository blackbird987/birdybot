# Own app

The screens of our own app for the bot's threads, next to Discord. Why and in which
order: `docs/design/own-app.md`. They run in a browser, installed from Chrome, and in the
apps to install for Android and the Linux desktop, which are in `shells/`
(`docs/design/shells.md`).

It has the home, project and thread screens in the Calm style. The bot serves it
with its own data, behind a login (`docs/design/app-server.md`). `/app pair` in
Discord or `python scripts/app_pair.py` at the bot's machine lets the first device in, and any device that is in lets in the next. What the
owner does with a button in Discord can be done here, and no screen links to Discord. What
a device may do, and what that means for a lost phone, is in "The two doors for a button"
of the server's note. What is not here is in its "Known limits". The rules for colour,
order, families and motion are in section 11 of the design doc.

"Live" is the second tab of a project: what the project itself puts out, built from
blocks (`docs/design/live-page.md`). In the code that is `livePage`, `LiveCard` and
so on. Plain `live` is a run that is going on.

## Commands

Needs Node 22.22.2 or newer. Run these in `app/`.

```bash
npm ci --ignore-scripts   # once, and after package-lock.json changes
npm run dev               # local server with reload, open it with /?sample
npm run typecheck
npm run test
npm run schema            # after a change in contract/, commit the result
```

A build that can be served, from the root of the checkout:

```bash
python scripts/app_build.py                       # into <data folder>/app/current
python scripts/app_build.py --out data/app-verify # from a git worktree
```

It builds in a scratch folder and switches `current` only when everything
passed, so a failed build leaves the old one up. The newest three builds are
kept. `python scripts/test_app_build.py` tests this script, runs the type check
and the unit tests here, and scans `app/` for anything private.

`--from-head` builds the committed `app/` instead of the working folder. The bot
does that by itself after an update, so this is only needed for a look at
something that is not merged.

`current` can be served as plain files from any path. Open it with a trailing
slash (`.../current/`), because the page loads its files by relative address.
Without the bot's server behind it there is only sample data: `.../current/?sample`.

## Layout

- `contract/`: the types for events, pages and stream messages, and the JSON
  Schema made from them. `server-answers.json` is what the real server says about
  an invented bot, written by `python scripts/test_app_server.py --write`, never
  by hand.
- `fixtures/`: the sample data and the client that serves it. Loaded only with
  `/?sample`. Its pictures are drawings made in code (`pictures.ts`), so there is no image
  file here.
- `src/lib/`: logic without a screen. `fold.ts` turns events into what a thread
  shows and `turns.ts` those into turns, `sessions.ts` decides what is active,
  archived or a family, `waiting.ts` holds names and order for what waits on the
  owner, `project.ts` picks a project's colour, `diff.ts` reads
  a code block as a diff and `remark.ts` an answer: its marked blocks, the headings it folds under and the
  links to other sessions. `parts.ts` remembers which parts are open on this device, `pieces.ts` says what a part of an answer and a remark on it are, `colours.ts` colours
  code and is loaded when there is code to colour, `languages.ts` knows which ones and how long. `data.ts` is what the screens call for data, and
  asks again while the page is visible. `doing.ts` has the words of every button and what
  it asks first, `resting.ts` says what a session waits for and until when, `older.ts` turns
  messages from before the log into items of a thread, `restart.ts` knows that the bot is
  starting again, so no answer is no surprise, `wide.ts` whether there is room for the sidebar.
  `client.ts` asks the server, `login.ts`
  keeps the token, `outbox.ts` drafts and what is on its way to a session (kept
  on the phone until the thread shows it, and sent again by itself after no answer), `recorder.ts` records one voice clip,
  `clips.ts` has the limits of clips, `pictures.ts` those of pictures and makes one fit
  before it is sent, `files.ts` says whether the bot can read a file, by the list the bot gives,
  `kept.ts` holds all three in the browser until they are, `overlay.ts` shows a
  session you just wrote to as working before the bot does, `refused.ts` says why
  something was not sent, `reach.ts` whether it is the PC or the bot that does not answer, `settings.ts` puts mode, effort and model in the order they are
  shown in (what there is to choose comes from the bot),
  `later.ts` when "tonight" is, `next.ts` finds what comes next in the inbox, `several.ts`
  names the sessions that stayed, `picking.ts` picks rows and tells holding one from scrolling, `shell.ts` knows whether the page runs in an installed app and makes the link that opens it, `install.ts` keeps Chrome's offer to install the
  page until somebody taps the button, `newest.ts` says what in a session is worth coming
  back for, `gallery.ts` which pictures go together and what each one is called, `sent-files.ts` how a file is saved and where that works, `zoom.ts`
  how an open picture sits on the screen, `version.ts` sees that the bot has a newer app,
  `waiting.ts` has the icon and colour of what waits outside a session, with what the bot itself has to say
  (`components/from-bot.tsx`),
  `notifications.ts` starts the worker, turns pings on
  and off, chooses which ones and says what is true about them on this device, `shown.ts` takes a
  notification away once it is dealt with, `worker.ts` reads what the worker wrote
  down, `note.ts` holds the short note at the bottom, `pages.ts` is the small memory that makes
  going back instant, `router.ts` the addresses, and the one step back that ends the picking. `live.ts` says how old a result is and
  `chart.ts` works out where the bars and lines of a chart go.
- `src/components/`: what the screens share. `status.tsx` is the only place that
  gives a state its icon, colour and word, `markdown.tsx` the only one that
  renders message text, with the folded parts, marked blocks and code in it, `motion.tsx` the only one that names a transition
  between two views. How each of them moves is in `index.css`. `composer.tsx` is
  the text box and the bubbles of what is on its way, `bar.tsx` what it stands in at the bottom, `suggestion.tsx` the reply an answer suggests, `remarks.tsx` all of saying something about a part of an answer, `voice.tsx` the microphone, the
  recording bar and the clips, `pictures.tsx` the button for pictures and files, paste and drop and what is
  added, `gallery.tsx` the pictures in a conversation, `sent-files.tsx` the other files a session sent, `viewer.tsx` one over the whole
  screen, `newest.tsx` where a session opens and the button to the newest, `message.tsx` holds the
  answers to tap, `actions.tsx` what can be done with a session, `acting.tsx` the one way
  a button asks, waits and says what came of it, `held.tsx` the question about a held
  message, `item-facts.tsx` what a decision is about (a command, a key's name, commits),
  `later.tsx` the menu to put a session off, `not-sent.tsx` what did not get out,
  `entries.tsx` the list itself and the thin lines above it, `sidebar.tsx` that list next to
  a page on a computer. `projects.tsx` the projects on home, which open in their place, and
  `project-about.tsx` what can be set about one, `tabs.tsx` the switch above a page with sides, `part.tsx` a part of a settings page and what came of a tap in it, `quiet-hours.tsx`, `brake.tsx` and `schedules.tsx` some of those, `form.tsx` what the forms share. `picking.tsx` is the bar and the button for
  picking several. `sheet.tsx` is what slides up from the bottom, for every menu here,
  `settings.tsx` mode, effort and model, `new-session.tsx` the way to a new session with
  the list of projects. `live/` draws the Live
  page: `blocks.tsx` has one component per kind of block, `card.tsx` is the section
  around them.
  `ui/` holds the shadcn-style parts, copied in and only the ones in use.
- `src/screens/`: home, project (`repo.tsx`), its Live tab and one result
  (`live.tsx`), starting a session, from there or about nothing yet (`ask.tsx`), adding a project (`add.tsx`), thread,
  pairing (`pair.tsx`), what is set for the whole bot (`bot-settings.tsx`; `components/settings.tsx` is of one session), a new schedule (`new-schedule.tsx`), devices and apps with the notifications (`devices.tsx`), the Claude accounts and signing in to one (`accounts.tsx`), and what
  another app shared (`share.tsx`).
- `src/icon.svg`: the icon, also of the desktop app. Android has its own copy as a drawable,
  and `scripts/test_shells.py` compares the two.
- `public/`: what Chrome installs the page with, copied into a build as it is.
  `app.webmanifest` has the name, the colours and the four icons. The icons are made from
  `src/icon.svg`, see "The icons" below. `worker.js` is there too: it runs in the browser
  next to the pages, for a ping, a tap on one, what another app shares, and a page that says
  the PC can't be reached. It never answers for a page or a file that the server answers for. It is plain JavaScript that no build step touches, and
  `src/worker.test.ts` runs it as it is.
- `src/index.css`: the colours, sizes and fonts. Both fonts are bundled.

Addresses:

- `#/` is home with the inbox, `#/?view=projects` its other side on a phone, and
  `#/?sample=empty` the same with nothing in it
- `#/repo/<name>` is a project, `#/repo/<name>/live` its Live tab and
  `#/repo/<name>/live/<card>/<row>` one result
- `#/repo/<name>/new` starts a session in that project
- `#/repo/<name>/ask` starts a session about the Live page, with
  `?card=<card>&row=<row>` about one result
- `#/thread/<id>` is a thread, `#/thread/<id>?family` has its family sheet open and
  `#/thread/<id>?picture=<event>.<place>` one of its pictures (`old-<message>.<place>` for
  one from before the log)
- `#/settings` is what is set for the whole bot, `#/settings/schedule` the form for a new schedule
- `#/add` makes a project of a folder, or a new one
- `#/devices` is devices and apps
- `#/share` shows what another app shared, `#/share/again` says to share it once more
- `#/pair/<code>` fills in a pairing code. It leaves the address before the first
  request
- `#/<look>/home` and `#/<look>/thread/<id>`, from when there were three looks,
  land on the matching page

## Rules of the contract

- The TypeScript types are the source, `contract/schema.json` is generated. A
  test fails when they differ.
- An event matches one row of the `events` table in `docs/design/event-log.md`.
  `id` is the cursor. Discord ids are always strings.
- All threads share one sequence of ids, so holes inside a thread are normal.
  Only a `gap` event means something was not recorded.
- A `gap` belongs to no thread. The server must add the ones that fall inside a
  thread page's id range to that page.
- An unknown kind is legal and shows as a plain line. That means the
  `ThreadEvent` schema also accepts a malformed known event, so check events of
  a known kind against `KnownEvent`.
- What can be done now is only in a page's `actions`, an item's `actions` or a waiting
  session's `can`. A button in an event says nothing about now. What comes with an offer (a
  target, a stamp) goes back with the tap as it was.
- `progress` with state `started` has no `instance_id` yet. Join it to the later
  states by `message_id`.
- An `inbound` event with a `client_id` was sent from the app. Its bubble goes
  away when that event arrives, and not before.
- A message in `waiting` has its event in the log already. It is shown where it can still
  be changed, so `src/lib/queue.ts` leaves it out of the conversation, and what this
  device has on its way goes by the `client_id` in either. One message is on the page once.
- New words for a waiting message go through the outbox like a message of their own
  (`rewords`), so they survive a reload and a second try is the same request. When they
  come too late they are offered back in the field, never dropped.
- What got no answer goes again by itself, with the same id and after asking what became of
  it. The rules are in `docs/design/app-server.md`, "A message without a connection". Never
  add a state to the outbox: a tab with an older version throws a message away when it does not
  know its state.
- `interrupt` in a page decides between one Send button and two. Without that field, from
  an older bot, there is one, and nothing is ever asked to stop what runs.
- `linked` on a page names the sessions its texts mention. Only an id in there becomes a link:
  any other long number stays the number it is.
- `edit`, `delete` and `buttons_removed` mean the bot tried, not that Discord
  did it.
- A crash leaves a run without an end, so only a page's `live` says what runs
  now.
- The log's `result_file` is a path on the machine. The server sends the file
  name only.
- Text marked `untrusted` comes from another machine and is labelled as such.
- Every text is untrusted input for the screen: no raw HTML, only http and https
  links, and no picture a text points at. What the page does show are the
  pictures the bot itself kept (`pictures` on an event), and those come from the bot.
- A file a session sent is shown as plain text or saved, never as a page. The bot says which
  (`open` on a file), and the app does not decide it from the name.

## Adding an event kind

1. Add its type to `contract/events.ts`, to the `KnownEvent` union and to
   `KNOWN_KINDS`. The type check fails while one of the two is missing.
2. `npm run schema`.
3. Add one to a thread in `fixtures/`. A test fails while a known kind has no
   sample.
4. Handle it in `src/lib/fold.ts`, with a case in `fold.test.ts`.

## Adding a kind of block to the Live page

See "Adding a kind of block" in `docs/design/live-page.md`. A test fails while the
checker, the contract, the app and the guide do not have the same kinds.

## The icons

After a change to `src/icon.svg`, make the four in `public/` again. Needs ImageMagick 7,
run it in `app/`:

```bash
for size in 192 512; do
  for name in icon icon-maskable; do
    # The maskable one has square corners, the phone cuts its own shape out of it.
    sed "$([ $name = icon ] || echo 's/ rx="24"//')" src/icon.svg |
      magick -background none -size ${size}x$size svg:- -strip -depth 8 -colors 64 \
        -define png:include-chunk=none,tRNS -define png:compression-level=9 public/$name-$size.png
  done
done
```

Look at the result. Phones cut a circle out of the maskable one, so its mark has to stay
within 40% of the width from the centre.

These are the only files here that are not text. `scripts/test_app_build.py` knows them by
name (`ICONS`) and refuses one that holds anything besides the picture, such as a time or a
program's name. A new one goes in that list and in `public/app.webmanifest`.

## Sample data

This folder is pushed, so everything in `fixtures/` is invented: repos, people,
texts. Ids start with `90000000`, which no Discord id does. The harness refuses
home folders, e-mail addresses and other long ids.
