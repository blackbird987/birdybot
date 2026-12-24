# Own app

A web app for the bot's threads, next to Discord. Why and in which order:
`docs/design/own-app.md`.

It has the home, project and thread screens in the Calm style. The bot serves it
with its own data, behind a login (`docs/design/app-server.md`). `/app pair` in
Discord lets a phone in. You can write to a session and tap one of its answers.
Every other action is a link to the Discord thread. The rules for colour, order,
families and motion are in section 11 of the design doc.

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
  `/?sample`.
- `src/lib/`: logic without a screen. `fold.ts` turns events into what a thread
  shows and `turns.ts` those into turns, `sessions.ts` decides what is active,
  archived or a family, `waiting.ts` holds names and order for what waits on the
  owner, `project.ts` picks a project's colour, `diff.ts` and `remark.ts` read
  code blocks and headings. `data.ts` is what the screens call for data, and
  asks again while the page is visible. `client.ts` asks the server, `login.ts`
  keeps the token, `outbox.ts` drafts and what is on its way to a session (kept
  on the phone until the thread shows it), `refused.ts` why something was not
  sent, `pages.ts` is the small memory that makes going back instant,
  `router.ts` the addresses.
- `src/components/`: what the screens share. `status.tsx` is the only place that
  gives a state its icon, colour and word, `markdown.tsx` the only one that
  renders message text, `motion.tsx` the only one that names a transition
  between two views. How each of them moves is in `index.css`. `composer.tsx` is
  the text box and the bubbles of what is on its way, `message.tsx` holds the
  answers to tap.
  `ui/` holds the shadcn-style parts, copied in and only the ones in use.
- `src/screens/`: home, project (`repo.tsx`), thread and pairing (`pair.tsx`).
- `src/index.css`: the colours, sizes and fonts. Both fonts are bundled.

Addresses:

- `#/` is home, `#/?sample=empty` the same with nothing in it
- `#/repo/<name>` is a project
- `#/thread/<id>` is a thread, `#/thread/<id>?family` has its family sheet open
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
- `progress` with state `started` has no `instance_id` yet. Join it to the later
  states by `message_id`.
- An `inbound` event with a `client_id` was sent from the app. Its bubble goes
  away when that event arrives, and not before.
- `edit`, `delete` and `buttons_removed` mean the bot tried, not that Discord
  did it.
- A crash leaves a run without an end, so only a page's `live` says what runs
  now.
- The log's `result_file` is a path on the machine. The server sends the file
  name only.
- Text marked `untrusted` comes from another machine and is labelled as such.
- Every text is untrusted input for the screen: no raw HTML, only http, https
  and discord links, and no picture loads by itself.

## Adding an event kind

1. Add its type to `contract/events.ts`, to the `KnownEvent` union and to
   `KNOWN_KINDS`. The type check fails while one of the two is missing.
2. `npm run schema`.
3. Add one to a thread in `fixtures/`. A test fails while a known kind has no
   sample.
4. Handle it in `src/lib/fold.ts`, with a case in `fold.test.ts`.

## Sample data

This folder is pushed, so everything in `fixtures/` is invented: repos, people,
texts. Ids start with `90000000`, which no Discord id does. The harness refuses
home folders, e-mail addresses and other long ids.
