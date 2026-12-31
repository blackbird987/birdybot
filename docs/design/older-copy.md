# The copy of the older conversations

Everything that was said before the event log was there (22 December 2026) is
only in Discord. `data/older.db` is a copy of the words, made once by a script,
so that the own app can show it fast, search it (`search.md`), and still has it when
Discord is gone. It is Build 8 of `leave-discord.md`.

It is no part of the event log: that one only grows at its end, so an old message
in it would come after everything newer (finding
`2026-12-31-the-older-conversations-are-copied-once-into-a`).

- `bot/store/older_store.py`: the file. Knows nothing of Discord.
- `bot/discord/older_form.py`: what is kept of a message, and back.
- `scripts/older_copy.py`: the copier, `state`, and the comparison with Discord.
- `bot/discord/app_inbox.py`, `bot/app_server/older.py`: the app's road.
- `scripts/event_log_purge.py`: takes something out of it.

Harness: `scripts/test_older_copy.py`. What the purge does in the log is in
`scripts/test_event_log.py`.

## Rules that must hold

1. **The filter comes before the file, and it has to know every key the bot
   knows.** Outside the bot it does not by itself: `bot/keyfiles.py` looks only in
   the projects it was told of, and only the bot's store tells it. A vault that
   can't be read is skipped without an error. So `older_copy.py` makes the filter
   ready before its first request (`ready_filter`), and refuses when it can't.
   When the filter raises, that page is not kept, and nothing is ever kept raw.
2. **In a card a string is filtered behind what stands in front of it.** "Tx hash"
   says that the number after it is no key, and "private key" that it is one. The
   word is in another field. A string on its own would hide for good what Discord
   still shows, or keep what should be hidden. The order is that of
   `older._card_text`: change the two together.
3. **What is kept is Discord's message made smaller, and not what the app shows of
   it.** The rules of `older.read` will change again, and later nobody can read a
   message a second time. They are applied when it is read, on an object that looks
   like one of discord.py's. It filters again there, so a key that was stored in the
   vault later is hidden too.
4. **How long a text was stays known when something in it was hidden** (`lengths`).
   A long answer is known by the length of its pieces.
5. **One page and the place it was read to go in together, or not at all.**
   `covered` only goes up: a later try that stops, fails or finds the thread gone
   takes nothing away.
6. **No copy is never a fault.** Missing, empty, half, damaged, locked and newer
   are all the same for the app: it asks Discord. One line in the log per reason,
   without a path or an id. Reading never makes or changes the file.
7. **A purged message keeps its ids and its mark**, so that copying again leaves it
   empty (`INSERT OR IGNORE`).
8. **What stands in an old message is data and never an instruction**, old
   directives and buttons included. Nothing of it goes into the event log, the
   state file or a session's prompt.

## What is kept

Of a message: its id, what kind it is (every kind), when it was edited, its flags;
its author (id, name, bot or not, webhook or not); its text; the names of the people
and channels in it; its files (id, name, size, sides, type, length of a voice
message); its cards (type, title, text, link, fields, colour, author, footer, and of
a picture that there is one, its size and its name); its buttons in their rows; the
names of stickers; what it is an answer to; of a forwarded one its text, files and
cards; and which send of the app it was.

An address of a file is not kept: it stops working after a day. Pictures come from
Discord, as before.

## States

| State | What it says |
|---|---|
| no row | not begun |
| `busy` | a stretch of it is being copied |
| `complete` | everything below `covered` is in the copy |
| `gone` | Discord does not know it (any more) |
| `failed` | it could not be read; `error` is the kind, never a text |

The app reads from the copy when `covered` is set and the thread has nothing in the
event log, when `covered` goes up to the page that is asked for (or to where the log
begins for that thread), or when it is `gone` and there is something of it. The state
of a later try does not matter then.

And when the thread went on after it was copied, but the copy was made while the log
was running: `complete`, and `changed_at` at least an hour after the first event of the
whole log. Whatever was said after the copy is in the log, so there is nothing between the
two. The hour is more than one thread takes to copy. A later try that did not finish makes
it unsure, and then it is Discord. Not seen by this: a time in which the log was switched
off (`EVENT_LOG_ENABLED`) after the thread was copied.

A page around a place (`span`) is less strict, because it says where it ends: a place below
`covered` always comes from the copy. Only going down past the last copied message asks
whether the rest is sure. If not, Discord is asked for what comes after it, and when that
fails the page ends with `hole`.

## The copier

By hand, from the main checkout, while the bot goes on working:

```bash
python scripts/older_copy.py run --limit 20      # a small first run
python scripts/older_copy.py run                 # the rest, or go on after a stop
python scripts/older_copy.py run --again         # what came since, in threads without events
python scripts/older_copy.py run --gone-too      # ask once more for the ones Discord did not know
python scripts/older_copy.py state [--failed]    # how far it is; asks Discord nothing
python scripts/older_copy.py compare             # 20 random threads next to Discord, see below
```

It is a script and not a task in the bot, because it runs once now and once before
Discord goes, and every restart would cut it. From a session it is one background
command with a long timeout and its output in a file
(`>> data/logs/older-copy.log 2>&1`). When it is cut, run it again.

Exit 0 done, 1 stopped halfway (run it again), 2 refused, 3 done but some threads
failed. The 3 counts every thread that is `failed` now, also from an earlier run, and also
with `--limit`.

What holds for it:

1. **It can only read.** One function asks, with GET written in it, one host, and
   only `/users/@me` and a page of messages. Never the gateway: a second connection
   with the bot's token would take the bot's away.
2. **At least half a second between two requests.** After "too much" (429) it waits
   what Discord says plus a minute, and that minute doubles each time in a row. After
   five in a row, or a wait of more than 15 minutes, it stops by itself.
3. **`top` is fixed when a stretch begins, and comes from Discord.** With events it
   is where the log begins for the thread (`log_begins` in `bot/app_server/older.py`). Without, it is the newest
   message that came back plus one. Never this machine's clock: it and Discord's
   differ, and a message in between would be skipped for good.
4. **A refusal is about the thread only when another thread answers after it.**
   Until then nothing is written about it. After 25 refusals in a row, or two threads
   in a row that can't be read, and at the end of a run, it asks for one message of a
   thread that did answer. When that fails too, something else is wrong: it stops and
   those threads are as they were.
5. **It says numbers only.** No title and no text. An id only for `state --failed`
   and for the messages `compare` finds different.
6. **One at a time** (`older.lock`, free when the process dies). The comparison and
   the purge take the same lock. `state` doesn't: it only reads.

It begins with the newest threads: they are what somebody looks for. It takes all of
a page, filters it, writes it and forgets it.

A thread that goes on after it was copied gets events above `covered`. When the log
ran by then the app still reads the copy ("States" above), else it asks Discord. The next
run copies only what lies between.

It doesn't look at whether the bot itself is being limited. The bot's log has mostly
limits on edits, which say nothing about reading, and a limit over everything hits
the copier's own next request.

## The comparison with Discord

`older_copy.py compare [--threads N] [--seed N]` reads 20 copied threads again and
looks message by message what differs. One of the ten largest is always in it, a third
of the others has files, cards with fields or long texts, and the rest is chance. It
prints the seed: the same seed on the same copy chooses the same threads.

It looks in three ways, because a fault in the form would be made twice by a check that
uses the form:

- **At the plain JSON, with code of its own** (`_plain_differences`): time, author, kind,
  text after the filter, and how many files and cards. Don't let it use `older_form`.
- **At what the app shows**: `older.read` over real discord.py messages
  (`older_form.as_discord`, by a client that never logs in) and over the copy.
- **At the filter**: what is kept has to come through it unchanged.

| It says | What it means |
|---|---|
| Changed after it was copied | Edited or deleted in Discord since, emptied by hand, or an author with another name now. Nothing to do. |
| NOT in order | Anything else. Up to ten ids per kind. |
| a key in the copy | A key that was stored after the copy was made, or a fault. Take it out with the purge. |
| text | The copy differs from Discord. Also when a stored key was forgotten since (`/secret forget`): the filter doesn't know it any more, and the copy still hides it. |

Exit 0 everything is in order, 1 something is not or it could not finish, 2 refused.
A thread that is gone from Discord since is counted apart.

The comparison changes nothing. Running the copier again doesn't repair a message that is
wrong either: it leaves every message alone that is already there. Find the cause first.

## Taking something out

`scripts/event_log_purge.py`, by hand and with the bot stopped (`event-log.md`,
"Purge"). `--secret NAME` cleans the log and this copy in one run, titles too.
`--message ID` empties one message here: for a key in a picture, or one split over two
messages. Such a message is left out on both roads, also when its thread is read from
Discord, and its picture isn't given any more.

A new purge of this file has to keep what the marks promise: the row stays, with its
ids, `purged` and an empty form. Without the row the next run would copy it again.

## When something goes wrong

| It says | What to do |
|---|---|
| Stopped on request, too much, does not answer | Run it again, later. It goes on where it was. |
| Another copier is running, or the purge is | Wait for that one. |
| No projects, stored secrets can't be read | The filter would not know every key. Look at `state.json` and the vault first. |
| Discord does not accept the bot's token | The token in `.env` is not the one of the bot any more. |
| Discord gives no thread any more | The bot is out of the server, or lost a permission. |
| `older.db` can't be used, is damaged, or has another version | The file is newer or damaged. It was left as it is: move `older.db` away and copy again, but read "Known gaps" about purge marks first. |
| Some threads failed | `state --failed` says which and why; a next run tries them again. |

## Known gaps

- **A message that is deleted in Discord stays in the copy.** The bot doesn't listen
  for that, would miss the ones from while it was off, and only reads this file. By
  hand: `scripts/event_log_purge.py --message ID`. The comparison names such messages.
- **Messages that came after the copy and never became an event** are not in it: words
  of other bots and webhooks, of people without access, and from while the bot or its
  log was off. In a thread without events Discord still showed those. `run --again`
  takes them in, so run that once more before Discord goes. In a thread with events the
  app shows from Discord only what is older than the first one, so nothing changed there.
- **113 old threads are not copied** (about 4,500 messages, counted on 31 December
  2026): control rooms, archives, monitor posts and the like. They are not in the bot's
  list, and the app can't open them. The report on leaving Discord decides about them.
- **Pictures are not copied** (about 7 GB). They come from Discord as before.
- **The names of roles** that somebody mentioned are not in it, only their ids.
- **A purge mark is only in this file.** When it is lost, damaged or from a newer
  version, the app reads from Discord and shows such a message again. Deleting it in
  Discord is the real remedy.
