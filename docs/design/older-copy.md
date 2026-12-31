# The copy of the older conversations

Everything that was said before the event log was there (22 December 2026) is
only in Discord. `data/older.db` is a copy of the words, made once by a script,
so that the own app can show it fast, search it later, and still has it when
Discord is gone. It is Build 8 of `leave-discord.md`.

It is no part of the event log: that one only grows at its end, so an old message
in it would come after everything newer (finding
`2026-12-31-the-older-conversations-are-copied-once-into-a`).

- `bot/store/older_store.py`: the file. Knows nothing of Discord.
- `bot/discord/older_form.py`: what is kept of a message, and back.
- `scripts/older_copy.py`: the copier, `state`, and the comparison with Discord.
- `bot/discord/app_inbox.py`, `bot/app_server/older.py`: the app's road.
- `scripts/event_log_purge.py`: takes something out of it.

Harness: `scripts/test_older_copy.py`, and the purge in `scripts/test_event_log.py`.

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
event log, when `covered` goes up to where the log begins for it, or when it is
`gone` and there is something of it. The state of a later try does not matter.
