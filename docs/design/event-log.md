# Event log

The bot writes down what happens in every thread, in the order it happened, in
`data/events.db`. It is step 1 of our own app (`own-app.md` section 5), and it
runs in shadow: nothing in the bot reads it, so nothing visible depends on it.
Why a log of its own and not a mirror of what goes to Discord:
`study/findings/2026-12-16-a-second-front-end-gets-its-own-event-log-not-a.md`.

- `bot/store/event_log.py`: the file, the queue and the writer thread.
- `bot/platform/recording.py`: the messenger wrapper and the helpers hook
  points use.
- `scripts/event_log.py`: read it (`thread`, `stats`, `check`).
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
   The table refuses UPDATE and DELETE, so a mistake here stays.
5. **Text from the other machine is marked untrusted** (`data.untrusted`), and
   nothing feeds the log into a prompt. The first reader that does has to deal
   with that flag and with rule 4 first (`peer-link.md`).
6. **One answer is one event.** Code that cuts a text into messages logs the
   whole text once and sends the pieces inside `covered()`.

## The table

`events`, SQLite in WAL mode, mode 0600 (the `-wal` and `-shm` files too).
`PRAGMA user_version` is the schema version; a file from a newer bot is refused.

- `id`: grows by one per event over all threads. A reader resumes from the last
  id it saw.
- `ts`: unix time when it was queued.
- `thread_id`: the channel or thread. Empty for a `gap`.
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

- `inbound`: what started a turn. From a person: their words, with
  `attachments` (names), `voice`, `ref`, `env_summary` (the door took a `.env`
  file: its own account of it, names and no values) and `test_webhook` (an armed
  test webhook passes as the owner and is not them). Anything else is the prompt as
  the session got it, with `prompt: true`, by `system` or `peer`.
- `tap`: a button or menu pick: `callback`, `label`, `values`, `stale`. The body
  is empty, because the words on a button are not the person's.
- `result`: an answer, whole. From `lifecycle.send_result` it carries `status`,
  `origin`, `result_file`, `buttons` and `shape` (`summary`, `inline`,
  `preview`, `finalize`: how Discord got it).
- `message`, `card`, `file`: other sends. A card keeps its fields, a file only
  its name and size.
- `progress`: the run's progress card: `started`, `stalled`, `recovered`,
  `finished`, `failed`, `killed` and a few rarer states. Heartbeats and activity
  edits are left out: an app reads live state for those. `started` has no
  `instance_id`, join it to the later states by `message_id`.
- `edit`, `delete`, `buttons_removed`, `closed`, `expand`, `collapse`: something
  happened to a message that already exists. They point at it and never repeat
  its text, except an `edit` that brings new text. `in_place` on an expand or
  collapse: the first message is the answer's own, rewritten.
- `list`: `/list` output. `history_loaded`: old turns copied in from a session
  file, as a pointer and a count.
- `gap`: `dropped` events are missing here (full queue, or a row that could not
  be prepared).

`data.message_ids` is there when more than one message carried the event.
`delivered: false` means a send raised or came back without an id; `fallback`
means a short notice went out instead of the answer.

## Things that are easy to get wrong

- **Record in `_route_screened` before `ingest_attachments` changes the text.**
  `user_text` further down looks like the person's words and is not: file
  contents, image paths and the `/ref` block are already in it. Voice words are
  caught from the RETURN value of the door's transcript screen, and the door's
  own words about a `.env` are in `DoorResult.env_summary`, never in `text`.
- **A caller of `on_text` that forgets `record_inbound` is still logged**, by
  `system` and with `unattributed: true`. `stats` counts those. The number
  should stay 0.
- **A replayed prompt is not new owner words.** The usage gate, wakes and
  resumes replay the composed prompt, so they are logged by `system`.
- **`covered()` closes on exit**, also for a task that was started inside it and
  outlives it. Without that a background task would go silent for good.
- **The wrapper looks everything up on the inner messenger.** Callers probe with
  `hasattr`, so a capability must not appear or disappear because of it.
- **Edits, deletes and removed buttons mean "attempted".** The adapter swallows
  its own failures there and reports nothing back.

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

- What the Discord layer posts with `channel.send` itself, among them the
  usage-gate card and the peer link's Run once card.
- Slash commands and the text typed into them.
- Prompts that skip `on_text`: schedules, and the steps behind workflow buttons
  and chains. Their results are logged.
- A person's message that starts no turn: one the secret door stopped or whose
  question nobody answered, a voice note that could not be transcribed, a thread
  that still needs a repo tag, a meme.
- The owner editing or deleting an old message.
- The Ark and Control Rooms. The app will draw those from bot state.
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

Nothing trims the file. `stats` shows the growth per day once there is a day of
it, and retention is decided on that number.
