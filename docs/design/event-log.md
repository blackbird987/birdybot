# Event log

The bot writes down what happens in every thread, in the order it happened, in
`data/events.db`. It is step 1 of our own app (`own-app.md` section 5). The app's
server reads it, read-only (`app-server.md`). Since 2027-01-01 two more do
(`discord-away.md`): `bot/engine/owner_words.py`, for what the owner said, and
`bot/discord/late_copies.py`, for what Discord still has to get. Both are read-only and
neither holds up a message when the log is bad. Without the log nothing is made up later.
Why a log of its own and not a mirror of what goes to Discord:
`study/findings/2026-12-16-a-second-front-end-gets-its-own-event-log-not-a.md`.

- `bot/store/event_log.py`: the file, the queue and the writer thread.
- `bot/platform/recording.py`: the messenger wrapper and the helpers hook
  points use.
- `bot/store/picture_store.py` with `bot/pictures.py`: the bot's own copy of every
  picture in it ("Pictures"). Harness: `scripts/test_picture_store.py`.
- `bot/store/file_store.py`: the same for every other file the bot sends ("Files").
  `bot/store/event_copies.py` is what both stores share: names, writing, removing.
- `scripts/event_log.py`: read it (`thread`, `stats`, `check`).
- `scripts/event_log_purge.py`: take a leaked key out of it, by hand ("Purge"), and out of the
  copy of the older conversations.
- `bot/engine/live_state.py`: not the log, but its counterpart in memory: what
  runs right now ("Live state"). Harness: `scripts/test_live_state.py`.
- `scripts/test_event_log.py`: the harness. The file being out of reach for a
  confined session is in `scripts/test_session_sandbox.py`.

`EVENT_LOG_ENABLED=0` in `.env` switches it off.

## Rules that must hold

1. **Logging never delays, changes or breaks a message.** `record()` puts a
   tuple on a queue and returns. Redaction, JSON and disk happen on the writer
   thread. Every failure is caught, and a repeating one warns once per 5
   minutes, so a full disk does not flood `bot.log`. A hook point warns through
   `event_log.warn` for the same reason.
2. **Inert until started, and only `bot/app.py` starts it.** Harnesses and
   scripts import half the bot. None of them may create or write the file.
3. **Everything goes through `redact_secrets`**, the filter Discord sends go
   through: bodies, button labels, card fields, file names, dict keys. An event
   the filter fails on is dropped and counted, never stored raw. Text the
   secret door has not cleared is not even queued.
4. **A person's event holds only what that person typed or said.** Not the
   `/ref` block, file contents, saved paths, tweet text or bot-written lines.
   Triggers make the table refuse UPDATE and DELETE, so a mistake here stays.
   The one exception is the purge, by hand and with the bot stopped.
5. **Text from the other machine is marked untrusted** (`data.untrusted`), and
   the app labels it on the screen. One module puts words from the log in a prompt:
   `bot/engine/owner_words.py` (`discord-away.md`). It leaves out everything with that
   flag and everything a guest said, and takes as the owner's only what rule 4 lets in.
6. **One answer is one event.** Code that cuts a text into messages logs the
   whole text once and sends the pieces inside `covered()`.

## The table

`events`, SQLite in WAL mode, mode 0600 (the `-wal` and `-shm` files too).
`PRAGMA user_version` is the schema version; a file from a newer bot is refused.

- `id`: grows by one per event over all threads. A reader resumes from the last
  id it saw.
- `ts`: unix time when it was queued.
- `thread_id`: the channel or thread. Empty for a `gap`, a `listening`, a `copied` and a
  `removed`.
- `kind`: see below.
- `actor`: `owner`, `guest`, `bot`, `system` or `peer`.
- `source`: what started the turn (`user_message`, `quick_task`, `wake`, ...).
- `message_id`: the Discord message it is about, or the first one that carries
  it.
- `instance_id`: the run, where one is known.
- `body`: the text as the engine or the person wrote it, unformatted markdown.
- `data`: JSON, everything structured.

One database and not a file per thread: one cursor over all threads, readers
that do not block the writer, and full-text search within reach for phase 2.

## Kinds

- `inbound`: what started a turn. From a person: their words, with `attachments`
  (names), `voice`, `ref`, `client_id` (sent from the own app: the id the app gave
  it, so its bubble can make way for this event), `env_summary` (the door took a
  `.env` file: its own account of it, names and no values), `remarks` (what they said about
  parts of an answer: its event, their other words, and each piece with its remark; the body
  has the owner's words only, and a purge takes the pieces too), `suggested` (there was a suggested
  reply: it was sent `as_it_was`, `changed` or `not`) and `test_webhook` (an
  armed test webhook passes as the owner and is not them). Anything else is the
  prompt as the session got it, with `prompt: true`, by `system` or `peer`.
- `changed`, `cancelled`: a message that waited got other words, or was taken back
  before its session got it. They point at the `inbound` by `message_id`, and by
  `client_id` when it came from the app, and that event stays as it was: the log is
  append-only. The body of `changed` is the new words, whole. The copy in Discord is edited
  or deleted inside `covered()`, so this is the only event of it.
- `tap`: a button or menu pick: `callback`, `label`, `values`, `stale`. The body
  is empty, because the words on a button are not the person's.
- `result`: an answer, whole. From `lifecycle.send_result` it carries `status`,
  `origin`, `result_file`, `buttons` and `shape` (`summary`, `inline`,
  `preview`, `finalize`: how Discord got it).
- `message`, `card`, `file`: other sends. A card keeps its fields, a file only
  its name and size, and never a path. `repeats: "tap"` on a message: the "picked" line, which only
  says for Discord what the `tap` before it says. The own app leaves it out.
- `progress`: the run's progress card: `started`, `stalled`, `recovered`,
  `finished`, `failed`, `killed` and a few rarer states. Heartbeats and activity
  edits are left out: an app reads "Live state" for those. `started` has no
  `instance_id`, join it to the later states by `message_id`.
- `edit`, `delete`, `buttons_removed`, `closed`, `expand`, `collapse`: something
  happened to a message that already exists (a `tap` or `buttons_removed` without a
  `message_id` is about the choices its callback or prefix names). They point at
  it and never repeat its text, except an `edit` that brings new text. `in_place` on an expand or
  collapse: the first message is the answer's own, rewritten.
- `list`: `/list` output. `history_loaded`: old turns copied in from a session
  file, as a pointer and a count.
- `nothing_new`: the verdict that a check had no news (`watches.md`, "Nothing new is not
  news"), with the `runs` it is about. It comes after their events. A reader that asks when
  something last happened in a thread leaves out what those runs sent, but never an
  `inbound`, because the owner can write while a check goes on.
- `suggested`: the answer before it suggests a reply (`suggested-reply.md`). The body is the
  line, `id` what the app sends along with it. It stands in the message field and is no part
  of the conversation.
- `gap`: `dropped` events are missing here (full queue, or a row that could not
  be prepared).
- `listening`: `on_message` takes what is typed in Discord from here on, in a gateway
  session that does not go on from an earlier one. Like `gap` it stands in no thread: an
  older version takes any unknown kind in a thread for news. What was typed before the
  newest one may be missing, so the log proves nothing about a thread from before it
  (`discord-away.md`).
- `copied`: Discord has the copy that came later of the event `of` in `thread`, as
  `message_ids`, or will not get it: `given_up` says why. In no thread, for the same reason.
  It is no news and moves nothing. The fold uses it to link the ids to what they are of.
- `removed`: the purge took the text out of `count` events. `events` has their
  ids (left out above 100), `secret` the name the key is stored under. The
  emptied events keep their id, time, kind and message id and carry
  `purged: true`, with an empty body and only the structural keys of `data`.

`data.pictures` is there on an `inbound`, a `card` and a `file` whose pictures the bot
kept: `at` (its place among the files), `id` (its copy), and `width` and `height` when the
file says them. `data.copies` is the same for the other files of a `file` or a `card` that
the bot sent: `at`, `id`, and `kind` (`txt` or `bin`).

`late: true` on a send or an `inbound` means that Discord was away, and `owed` has the pieces
as they would have gone out: content, or the card. It is delivered as far as the app is
concerned and not a failure. It goes along with `delivered: false`, because that is what an
older version knows, so whoever reads the two looks at `late` first. A purge takes `owed`
away and keeps `late`, so nothing of that event is made up afterwards.

`data.message_ids` is there when more than one message carried the event.
`delivered: false` on a send means it raised or came back without an id, unless it is `late`. On an
`edit`, `delete`, `buttons_removed` or `closed` it means Discord refused, so the
message or thread is as it was. An `expand` or `collapse` is several messages,
and there it means one of them failed: `unchanged: true` says it was the edit of
the answer's own message, and `removed` lists only what really went away. A
`progress` has `unchanged` too, when its card could not be rewritten. `error` is
the type of what was raised, where that is known. `fallback` means a short
notice went out instead of the answer.

## Things that are easy to get wrong

- **Take the words in `_route_screened` before `ingest_attachments` changes the
  text** (`inbound.Said.typed`). `user_text` further down looks like the person's
  words and is not: file contents, image paths and the `/ref` block are already in
  it. Voice words are caught from the RETURN value of the door's transcript
  screen, and the door's own words about a `.env` are in `DoorResult.env_summary`,
  never in `text`.
- **A caller of `on_text` that forgets `record_inbound` is still logged**, by
  `system` and with `unattributed: true`. `stats` counts those. The number
  should stay 0.
- **A replayed prompt is not new owner words.** The usage gate, wakes and
  resumes replay the composed prompt, so they are logged by `system`.
- **A message from the own app is one event, and its copy in Discord is none.**
  The inbox logs the owner's words itself, with `client_id` and the
  `message_ids` of the copy, and posts the copy inside `covered()`
  (`app-server.md`, "Sending").
- **`covered()` closes on exit**, also for a task that was started inside it and
  outlives it. Without that a background task would go silent for good.
- **What a run sends carries its `instance_id`**, also a line whose sender does not know the
  run, such as the announcement of a wake: whoever starts the run opens `of_run()`, and
  `name_run()` fills in the id once there is one. An `inbound` never gets it that way.
- **The wrapper looks everything up on the inner messenger.** Callers probe with
  `hasattr`, so a capability must not appear or disappear because of it.
- **An edit, delete, button strip or close returns whether it worked.** The
  adapter still swallows the failure, so a caller goes on as before; the return
  value is there for the log. True means the wanted state is in place, also when
  there was nothing left to do. Only a plain `False` is logged as a failure: a
  messenger that returns `None` has not said that it failed. Events from before
  this (v0.102.50 and older) mean "attempted".

## Pictures

An event says that a picture was there. The picture itself is in `data/pictures/`, one
file for each, because the own app shows it without asking Discord (`app-server.md`,
"Pictures in a conversation").

- **The copy is made before the send and never gets in its way.** It has 2 seconds on a
  thread of its own. When it fails or is late there is no copy, and the send goes on. It has
  to come first, because the event names the copy and an event cannot be changed later.
- **A send that failed keeps its copy**, because its event is written too, with
  `delivered: false`. A message from the app that did not go through has no event and leaves
  no copy.
- **Only a picture by its first bytes, up to 25 MB.** Any other file goes to the other store.
- **The name of a file is an id that means nothing**, and only the event knows it. A picture
  from before the bot kept copies is named after its event and place, and comes in when the
  app asks for it.
- **No filter can look into a picture.** `redact_secrets` works on text. A key in a
  screenshot stays until somebody takes the event out by hand.
- **After 90 days a small version stays** (1024 px, JPEG), made with `ffmpeg` or `magick`,
  whichever is there. With neither, or when it gains nothing, the original stays. A GIF keeps
  its first image only.
- **8 GB is a guard, not a plan.** Measured on 2026-12-28, about 40 MB a day comes in, so 90
  days are about 3.6 GB. Past the guard the oldest go first: small, then altogether. Nothing
  younger than a day is ever touched.
- **The sweep runs every six hours on a thread of its own, at the lowest priority.** A picture
  is read whole and under the lock the small one is put in place with, so nobody gets half of
  one.
- **The folder is inside `DATA_DIR`**, which a confined session cannot see
  (`session-sandbox.md`). Grant nothing in it.

## Files

What the bot sends that is not a picture (a log, a diff, a transcript, a report) is copied
into `data/files/` the same way and under the same rules: before the send, within 2 seconds
or not at all, mode 0600, an id that means nothing, never a path in the event. What differs:

- **Only what the bot sends.** A file a person uploads is a name and a size in the log. They
  have it themselves, and the session got its own copy.
- **A text is kept as it went out**, so past the outbound filter (`bot/platform/outgoing.py`,
  the same function the upload to Discord uses). It is filtered again when the app asks
  for it, because a key can be stored after the file was sent.
- **Text or not is decided by its bytes** and never by its name.
- **Up to 27 MB each, for 90 days, 2 GB together.** There is no small version to keep, so
  after that the copy goes and Discord is asked. Nothing younger than a day is touched.
- **A page a session made is a third kind** (`page`, `app-server.md`). It is UTF-8 text past the
  same filter, both ways. It is nowhere else, not in Discord either, so it does not go by age:
  only by a limit of its own, 1 GB for all pages, oldest first. It may take 10 seconds to
  keep, and one that could not be kept counts as not handed over.
- **Its event is a `file` event**: the picture first, if it has one, then the page with its file
  name, its `title`, and `scripts` when it may run any. When the message could not be sent the
  copy goes again, and the event stays as `delivered: false`, which opens nothing.


## Live state

`bot/engine/live_state.py` holds one entry per running session: what it works
on, what it does now, how full its context is, and whether it has gone quiet.
Nothing shows it yet. The app's server will, in the shape of `LiveSession` in
`app/contract/api.ts`.

- **Memory only.** Never in a file, `state.json` or the log. A restart starts
  empty, because no run survives one.
- **The runner says what runs** (`runner.tracked_ids`). `begin` and `snapshot`
  drop every entry it no longer tracks, which covers the ends that skip a run's
  own `finally`: a force-cleared task, a kill that gave up waiting.
- **Redact first, cut after.** The other way round, a key across the cut loses
  the part the filter recognises. When the filter raises, nothing is stored, and
  the line it would have replaced goes too.
- **Nothing raises into a run.** A failure is logged by its type alone, because
  the message of an exception can quote the text.
- **An update never adds an entry**, so one that arrives late cannot bring a
  finished run back.
- The runner also tracks ids that have no entry: a chain between two steps, a
  scheduled run outside a thread. They are not made up here. The server joins
  those from the store.

## Purge

The filter can miss a key. `scripts/event_log_purge.py` takes it out again:

```bash
systemctl --user stop claude-bot.service
python scripts/event_log_purge.py --secret NAME   # or --event ID, or --message ID
systemctl --user start claude-bot.service
```

- **`--secret` cleans two files**: this log, and the copy of the older conversations
  (`older.db`, `older-copy.md`). `--event` is about the log only. `--message` empties one
  message of the copy only, by its id in Discord.
- **Everything that can refuse comes first, for both files**: the bot runs, the older
  conversations are being copied, one of the files is in use, damaged or newer. Then
  nothing was changed in either.
- **The two can't be changed in one go.** When the second fails after the first, it says
  which one is not clean, with exit 3. Running it again finishes it.
- **The index of the search goes first** (`search.db`, `search.md`), with every way of asking,
  before anything is emptied. So a purge that stops halfway leaves no index with the key in
  it. When it can't be removed, nothing is emptied. The bot makes it again after its start,
  and until then the app says that a search may miss older conversations.
- **It says how many older conversations are not copied yet.** Until they are, the key has
  to stay stored, or the filter doesn't know it when they are copied.
- **The message in Discord has to be deleted by hand.** Discord still shows it, and so does
  the app for a message it reads from there.

- **By name, never by value.** A value on a command line ends up in the shell
  history and the process list. Store the key first. No value is printed, and a
  name that does not exist is not repeated, because it may be a pasted key.
- **Only with the bot stopped.** It refuses when the bot runs, and needs SQLite's
  exclusive lock, so it also refuses while anything else has the file open.
- **What it does**: in one transaction it lifts the UPDATE trigger, empties the
  events, puts the trigger back and adds a `removed` event. Then it rewrites the
  file and empties the write-ahead file, and searches the raw files for the
  value. Exit 3 means something is left, and it says where. Running it again
  finishes an interrupted run.
- **The pictures and files of an event go with it**, and before its text does: when one
  cannot be removed the text stays too, so the next run still knows which it was.
- **`--secret` looks inside the text files too**, and an event whose file holds the key is
  emptied like one whose words do. A copy that belongs to no event goes as well when it
  holds the key. A page counts as text, also where the key stands in it the way HTML writes it
  (`&amp;`).
- **Never automatic.** Nothing in the bot calls it.

Limits:

- `--secret` does not find a key that is split over two events or messages. Use `--event`
  or `--message` on both.
- `--secret` does not find a key that is only visible in a picture, or that sits packed in a
  PDF, a Word file or a zip. Use `--event` or `--message`.
- Run it before `/secret forget`, and before storing a new value under the same
  name. After that only `--event` and `--message` reach the old one.
- A bot that starts during a purge cannot open the file, and runs without the
  log until its next restart.
- The disk is btrfs: old blocks and snapshots can outlive the rewrite. Replace
  the key anyway.
- The copy a phone keeps (a later phase) needs clearing too. An app drops its copies when it sees the `removed` event. A phone's
  browser can hold a picture it has shown for up to a day.
- `bot.log`, saved results, session transcripts and Discord are not touched.

## When something goes wrong

- The file cannot be opened at start: one error in `bot.log`, and the bot runs
  without the log.
- Locked or full disk: the writer keeps its batch and retries, waiting up to a
  minute. The queue holds 20,000 events or 16 million characters of text; past
  that, events are dropped and one `gap` says how many.
- Stop: everything queued is written, for at most 5 seconds.
- A crash loses what was still queued, usually well under a second of events.

## Known gaps

Not in the log yet. Phase 4 needs the first two.

- What the Discord layer still posts with `channel.send` itself: the usage-gate
  card, the peer link's cards, deploy status lines (edited in place as the deploy
  runs), alerts, and the reports of the weekly prompt review and the log triage.
  A new plain line in a thread goes through `recording.send_line`, which logs it.
- The echo of a voice note. Its words are already in the person's own event.
- Slash commands and the text typed into them.
- Prompts that skip `on_text`: schedules, and the steps behind workflow buttons
  and chains. Their results are logged.
- A person's message that starts no turn: one the secret door stopped or whose
  question nobody answered (also about a voice note: it gets no event until the
  answer, then one, with `voice`), a voice note that could not be transcribed, a
  thread that still needs a repo tag, a meme.
- The owner editing or deleting an old message.
- The Ark and Control Rooms. The app will draw those from bot state.
- Discord's own lines in a thread, such as "changed the channel name". `check`
  lists them as missing, and they are not messages of ours.
- Buttons are logged as the engine offered them. The adapter hides some from
  guests, and the log does not say which.

## Checking it on the real bot

```bash
python scripts/event_log.py stats           # size, growth, gaps, undelivered, unattributed
python scripts/event_log.py thread <id>     # what one thread looks like
python scripts/event_log.py check <id>      # compare with Discord, list what is missing
```

`check` reads the thread over Discord's REST API, from the log's first event in
that thread on, and groups what the log does not have. It is the proof phase 2
needs before anything is drawn from the log: what is left over should be only
the known gaps above.

Nothing trims the log itself, only its pictures and files. `stats` shows the growth per day and per year once there
is a day of it, and retention is decided on that number.
