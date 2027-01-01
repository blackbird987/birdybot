# Secret intake

The owner pastes API keys straight into Discord threads and wants to keep doing
that. The bot catches a key before anything else reads the message, stores it,
and sessions use it by name. The value never reaches the prompt, the session
transcript, logs, `state.json`, a thread title or Anthropic's servers.

Harness: `python scripts/test_secret_intake.py` (fake gateway objects and a temp
vault, never the real one). Entry paths that need a real gateway are in the live
pass, run after the merge: a worktree cannot boot its own copy of the bot, and
key-shaped text must not go through a bot running the old code.

## This is not a containment boundary

Sessions share the bot's Linux uid and `kernel.yama.ptrace_scope` is 0. Any
session can read `vault.json`, every `.env`, and the memory of any other process
under that uid. What this protects against is a key sitting in text that gets
sent, stored or shown. It does not stop a session that goes looking. The limit on what a
session can reach is `docs/design/session-sandbox.md`: always on for a session with a
guest in it, and opt-in per repo for the owner's.

## What it does not protect against

- Discord already has what was pasted. Deleting the message limits the damage;
  it does not undo it.
- Voice reaches OpenAI first, so a spoken key has already left the machine. It is
  never vaulted either (see "Voice notes").
- Speech that sounds like ordinary talk: a password of plain words with no digits or
  signs, a password named without a plain "is" ("it should be ...", "is now ..."), a
  key spelled in the NATO alphabet, a key misheard as normal words.
- Rejected attachment types, oversize attachments, images and PDFs are not read, from
  Discord and from the app. So a key in a PDF reaches the session as it is.
- Output a session prints can reach the transcript and the results. The scan
  after each run flags this by name. It does not prevent it.
- A slash command's option text stays visible on the invocation, since Discord
  shows it there. The tree rewrites what the bot reads on every command, not what
  Discord displays.
- A key stored after the scan has passed that part of a transcript is not searched
  for there. The scan keeps its place per file and only reads forward.
- A token with an id shape in its middle and no label (`abc.<40 hex>.def`) is not
  asked about: each piece is too short on its own, and 40 hex alone is a commit.

## Tiers

`bot/secret_detect.py` is the only classifier. `redact.py` reuses its vendor list.
It does not reuse `_KV_PATTERN`, which eats "token: limit".

- **SURE**: a vendor prefix. Stored, message deleted, placeholder in the text.
- **ASK**: entropy, 64 hex, Bearer, a labelled value. The message is held (not
  routed, not deleted) with Secret, Not a secret, and Private key for hex or
  base58 values only. Times out after 10 minutes and tells the owner to delete it.
- **BURN**: seed phrase, PEM, xprv, raw key confirmed by the owner. Deleted, stored
  nowhere, and the owner is told to move the funds. Keeping a wallet key on this
  machine is worse than losing it from the chat.

A guest's typed message on any tier is deleted and replaced with `[secret removed]`.
A guest cannot store anything and gets no hold.

## Voice notes

A transcript is scanned with `secret_detect.scan_speech`, not `scan`. Typed rules
misread talk: twelve common words in a row burn as a seed phrase, so in speech that
is only an ASK. `scan_speech` also passes "the password is wrong", and asks about
Dutch labels and keys spelled out loud. It still gets some talk wrong ("the second key
is GPT-5.6" is asked about), which is why an uncertain hit is a question.

- **A certain hit** (SURE or BURN) removes the whole transcript at once, deletes the
  message and tells the owner to replace the key. An uncertain hit next to it changes
  nothing about that.
- **Only uncertain hits**: the owner is asked, with Secret and Not a secret. The
  audio stays in the channel and nothing goes to the session. "Not a secret" sends
  every word, without a second transcription. "Secret" deletes the message and the
  session gets `[secret removed]`. No answer or a restart sends nothing, and the line
  says whether the note is still there.
- **A guest** gets no question. An uncertain note is not sent and not deleted, and
  one line asks for a new recording. A certain one is deleted.
- **A channel that starts no session** (archive, The Ark, a control room) asks
  nothing: the words are dropped and the note is left alone.

### Voice from the own app

A message from the app can hold typed text and several clips (`secret_door.screen_app`).
The typed text goes through `scan`, each transcript through `scan_speech`, all of it
before anything is posted or logged.

- **A certain hit in a clip** replaces that whole clip with the marker and tells the owner
  to replace the key. The typed text and the other clips still go.
- **An uncertain one** puts the message on hold and is asked about, in the app and in the
  thread in Discord, with the wording for voice. When the typed text has a question too,
  that one comes first and the clip's after it. Nothing is posted until all of it is
  settled. A value the owner said is not a secret is not asked about again further on in
  the message.
- There is no Discord message to delete, and the bot does not keep the audio. OpenAI has
  had it by then, like with a voice note.

Rules that must not drift:

- **A spoken value is never stored**, not even after "Secret". A transcribed key is
  rarely spelled right. The transcript lives in the hold, in memory, and never
  reaches a log line, the marker, the question, the echo or the event log before
  the answer.
- **All of the words or none.** Cutting only the suspect part was considered and
  rejected: a misheard, split or repeated key leaves pieces behind.
- **No question, no send.** If the question cannot be posted, the person is told and
  the words are dropped, for typed text as well. A scan that raises sends nothing.

### New words for a message that waits

A change from the app (`AppInbox.change`) is screened like a new message, before the words
are shown, logged or given to the session.

- **The old words do not go out meanwhile.** The message is held from the moment the
  change comes in, before the door looks, with no await in between.
- **A certain key** is stored and taken out, and the rest goes. **A likely one** is asked
  about as always, and Discord keeps showing the old words until the answer.
- **Nobody answers: the message is cancelled**, with neither the old nor the new words. The
  owner meant to replace the old ones, so sending them after all is not the bot's to decide.
- **A door that breaks** leaves the message waiting with its old words, and the app says the
  change failed.

### Files from the own app

`screen_app` reads a file from the app the way it reads an attachment (`_read_bodies`, one
function for both): text, code, diffs and Word files as a whole, and a `.env` line by line, of
which the session only gets the names. The name of a file is screened too.

- **Before Discord has it.** The copy there is the cleaned text, and a `.env` or a Word file
  with a key taken out is only named there.
- **One that cannot be read ends the message** (`Unreadable`), before anything is stored or
  posted. In Discord the others still go, because the message is there already.
- **PDFs and pictures are not read**, the same as in Discord.
- A body is scanned with the rules for attachments, so a random-looking value without a label
  is not asked about.

## Invariants

- **The door runs first.** `on_message` calls `secret_door.screen_message` before
  routing, and everything downstream reads `door.text`. The door's own account
  of a `.env` it took is in `door.env_summary`, kept apart because those are not
  the person's words. A door failure fails closed: nothing routes and the channel
  is told. Do not add a reader of `message.content` above the door.
- **A message from the own app is screened before Discord sees it**
  (`screen_app`). Discord never had the value, so the report says that and
  does not talk of a deleted message. An uncertain value is asked about in the
  thread with the same buttons and in the app, and only the owner's answer lets the message
  go on. Whichever comes first settles both. The app's question says nothing of the value,
  not even its end (`app_question`).
  When Discord refuses the question the app is told that nothing was sent, or the
  message would hang on a hold nobody sees. When Discord is away the app's question is the
  only one, and it is not posted later: only what came of it is (`discord-away.md`). The app keeps its copy of a held
  message on the phone until it is settled, and says "not sent" when nobody answered in
  time (`docs/design/app-server.md`, "Known limits").
- **Bodies are read once.** Attachment bodies go through the door's dicts
  (`sanitized`, `prefetched`, `consumed`) and `ingest_attachments` never re-reads
  them. A deleted message's CDN URLs die, so what ingest still needs is fetched
  before the delete. Keep the `None` checks on those arguments: an empty dict is
  the door's object and must not be swapped for a new one.
- **A hold keeps the value in memory only.** The vault's marker holds a channel and
  message id, so a restart can edit the hold line and clear it. Without a message id (Discord
  was away) the restart tells it as a notice. The markers of the last process are taken before the app's
  server starts, or a fresh hold would be told as a lost one. The value of a
  message the owner said is not a secret is remembered as a hash, never as text.
- **Names cannot hijack a session.** `vault.safe_name` prefixes anything on the
  denylist with `PASTED_`, and injection checks again, so a hand edit cannot set
  `PATH`, `LD_*` or a provider variable. A pasted `sk-ant-` becomes
  `PASTED_ANTHROPIC_KEY`, never `ANTHROPIC_API_KEY`. A session var that the runner
  strips or a provider reads has to be on the denylist; the harness pins that.
- **Only an owner's turn in a thread with no guest gets keys.** That is
  `is_owner_session and vault_eligible and repo_name` in `core.py`. `vault_eligible`
  defaults to False and has to be set by the route that knows who asked, because
  `is_owner_session` defaults to True (it fails open). `thread_has_guest` defaults
  to True for the same reason. Chain steps, resolvers, `/retry` and a cooldown retry
  copy the flag and check again for a guest, who may have arrived since. The usage
  queue stores `is_owner`, replay computes through `_ctx`, and Steer on a guest's
  prompt uses `_guest_access`.
- **A guest anywhere above a thread counts.** `_family_has_guest` walks the parent
  links, because a child reports back to its parent and a guest there reads what the
  child did with a key. Only keys go by this: `_thread_guest_id` still decides a
  thread's own replay rights, or a build would come back from a reboot unable to
  edit anything.
- **`literal_values` takes no lock and logs nothing.** It runs inside the log
  formatter, so a line logged under the vault's lock would wait on itself: a corrupt
  file used to hang the first log line for good. A file that stops parsing keeps the
  last good values, because losing them would put known keys back into what the bot
  prints.
- **A label decides what to read, the masks decide whether it counts.** Labelled
  values are read from the raw text, or a mask would cut `API_KEY=abc+/def/ghi` at
  the path and leave the rest in the prompt. A location is dropped unless it reads as
  random. A UUID or 40 hex under a label is asked about, because some vendors issue
  keys in those shapes, except after a word like "primary" or "session".
- **An `=` inside a key is not a label.** `FOO=value` loses its label before the entropy
  check, but only up to a random stretch long enough to be a key by itself. Atlassian
  tokens end `=` plus a short checksum: splitting at the last `=` left only the checksum,
  too short to count, and the whole key passed unasked. A shorter odd name stays a label.
  Atlassian has its own SURE row because of that shape. Only its prefix was checked, from
  memory and with fakes, never against a real token.
- **Output redaction is wider than the door.** The door needs a boundary before a
  key, so `task-...` is not a key. Redaction also matches a key glued to a word, and
  gives up the word.
- **Vault literals are stripped twice.** Once before the instance is created and
  again in the runner just before the prompt goes out. A value re-pasted in some
  form the door passed still comes out.
- **A corrupt vault is never overwritten.** Writes raise `VaultUnavailable`, reads
  inject nothing, and the door still removes the value and tells the owner.
- **`/secret request` is a directive like the rest.** Scan masked text, skip quoted
  examples, skip `_NO_DIRECTIVE_ORIGINS`, three per response, one pending request
  per name and session. Allow grants the repo and replays the thread, unless a chain
  owns it. The buttons on the card and the ones in the own app call one function
  (`taps.key_request`). The app gets the name, the project and the reason, never a value,
  and a new key cannot be given to it.
- **A log line never holds a value.** `RedactingFormatter` scrubs the finished line
  so a traceback is covered. It uses `scrub_known`, not `redact_secrets`, which would
  eat ordinary words.
- **A key that got into the event log is taken out by hand**, with
  `scripts/event_log_purge.py --secret NAME` and the bot stopped. Do that before
  `/secret forget`: the script finds the key by its stored name
  (`docs/design/event-log.md`, "Purge").

## Outbound filter

What the bot posts goes through `bot/platform/redact.py` once more, at the Discord
exit point. Harness: `scripts/test_redact_outbound.py`.

- **One exit point.** Every `DiscordMessenger` send and edit redacts: text, cards,
  embeds (title, description, fields, footer), the thinking card and uploads. A text
  upload (`bot/platform/outgoing.py`: `.md .txt .log .diff .patch .json .html .csv`, or a file that decodes as
  UTF-8) goes up redacted from memory under the same name; the file on disk is never
  changed, a text file past 25 MB is cut and never sent unfiltered, and binary
  files pass untouched. The copy the own app shows goes through the same function, and once
  more when it is asked for (`event-log.md`, "Files"). The few direct sends that skip the
  adapter are listed, with the reason for each, in the comment at the top of
  `bot/discord/adapter.py`. The older per-call-site `redact_secrets` calls stay; the
  filter is idempotent.
- **Literals first.** Known values are removed before any shape rule runs: the vault,
  the bot's own config keys, and `bot/keyfiles.py`, which reads `.env`, `.env.*` and
  `*.env` at each registered repo's main checkout root (never a worktree) plus
  `~/.config/*/*.env`. A value counts when its name has a key segment (`PK`, `KEY`,
  `PRIVATE`, `SECRET`, `PASSWORD`, `MNEMONIC`, `SEED`, `TOKEN` ...) and does not
  name a public thing (`keyfiles.is_public_name`: a last segment `ADDRESS`, `ADDR`,
  `ID`, `IDS`, `POOL`, `HOST`, `PORT`, `PATH` or `DIR`, or a `PUBLIC`/`PUBKEY`
  segment). A name ending in `URL` counts only as a `WEBHOOK` URL. camelCase names
  split like snake_case. At least 8 characters; hex matches in any case, with
  or without `0x`. Cached on file and directory mtimes; an unreadable file keeps its
  last good values.
- **Public ids show.** A 64-hex inside an http(s) URL path on `EXPLORER_HOSTS`
  (Dexscreener, Etherscan, Blockscout, Hyperliquid's explorer ...) is left alone, and
  so is one labelled `tx`, `hash`, `pool`, `pool id`, `block`, `topic` and the like,
  unless the label also says private, key, pk, secret or seed. A query string, any
  other host and an unlabelled 64-hex stay hidden. `name=value` skips
  `true/false/none/null/nil`, a number under a name ending in `tokens` (a token
  count), an EVM address (`0x` + 40 hex) and a name `is_public_name` calls public
  (`tokenAddress`, `token_id`); a name with private, pk, secret or password always
  hides.
- **Seed phrases without a label.** 12 or more consecutive BIP39 words are hidden
  when some 12 of them in a row repeat at most one word (`secret_detect.seed_run_spans`).
  A generated phrase almost never repeats; filler like "word word word" does. Intake
  stays stricter and burns any run.
- **Markers say what was hidden.** `[hidden:private-key]`, `[hidden:password]`,
  `[hidden:api-key]`, `[hidden:url-credential]`, `[hidden:seed-phrase]`,
  `[hidden:token]`. In an owner's own final reply a known key is named
  (`[hidden:NAME@repo/file]`); everywhere else (the adapter, guests, sandboxed
  sessions, the other machine) it is a plain `[hidden]`. Every shape pass skips a
  value that already is a marker, so a second pass changes nothing. Logs keep
  `[REDACTED]`.
- **The session is told.** When a final reply had something hidden, the thread
  gets a note in `state.json` (`hidden_notes`: the kinds hidden, never a value),
  added to any note still pending. The next turn that resumes the same session gets
  it prepended as a SYSTEM NOTICE and it is cleared; a fresh session drops it (and
  so does a turn whose session a recovery cleared before the prompt was built).
  The end card's recap and a TL;DR read it without using it up. Judge, plan check
  and peer answers neither leave nor take one. No extra turn is ever started for
  it. The log gets kinds and counts only.

## Where this differs from the brief

- Entropy is skipped in attachment bodies and filenames, since uploads are full of
  hash-shaped strings. A value that reads as random under a secret-looking label
  (`api_key = "..."`, in any case, quoted or not) still goes to ASK there.
- Voice hits are never vaulted (see "Voice notes").
- PEM and xprv are BURN as well as seed phrases.
- `sk-` is wider than the brief asked, and bounded. A bare `sk-` prefers a vendor
  word the owner wrote nearby over `OPENAI_API_KEY`.
- Bearer values, URL userinfo and URL query credentials are ASK. Webhook URLs are SURE.
- The denylist is wider, and GitHub tokens are stored as `PASTED_GITHUB_TOKEN`: `gh`
  would otherwise pick one up over the owner's login.
- Slash commands refuse ASK and BURN rather than holding, because an interaction
  cannot wait for an answer and still run. The refusal points at `/secret add`.
- `vault_eligible` sits on top of `is_owner_session` (see above).
- The log formatter and the runner's strip are backstops the brief did not list.
- `/ref` context is scrubbed by shape as well as stripped of literals.
- Values under 8 characters are stored but not literal-stripped, or a short password
  would gut unrelated text.
- An ASK value in a filename is scrubbed with no hold. A filename is not worth
  holding a whole message for.
- `env.py` and `env.json` are not env files. They are code and data, and treating
  them as env files would consume them.
- The live pass runs after the merge, not in the build.
