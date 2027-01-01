# Search

One search over what was said in every session: the event log (`event-log.md`) and
the copy of what came before it (`older-copy.md`), all projects or one. It is Build 9
of `leave-discord.md`.

- `bot/store/search_store.py`: the file, `data/search.db`. Knows nothing of a session.
- `bot/app_server/search_words.py`: what counts as the same words, and the line shown.
- `bot/app_server/thread_fold.py`: what a conversation says now, out of its events.
- `bot/app_server/search_index.py`: the thread that keeps the file in step.
- `bot/app_server/search.py`: a question and its answer (`POST /api/v1/search`).
- `app/src/lib/words.ts`: the same fold for the marks on the screen.

Harness: `scripts/test_search.py`. The fold, the rules of what a conversation says and
those of old pieces are in Python and in TypeScript, so both read the same cases:
`app/fixtures/search-cases.json` (`app/src/lib/words.test.ts`). After a change to a
case: `scripts/test_search.py --write`.

## The file

One FTS5 table without its content, with runs of three characters
(`content=''`, `contentless_delete=1`, `detail=none`, `tokenize='trigram'`), and a
table that says of every row which thread, which store and which messages it is.

- **The number of a row is its time**, in seconds since Discord's epoch, or the next
  free one. So newest first over both stores costs nothing, "go on from here" stays
  right while messages come in, and an old conversation that is copied again is taken
  out by row and put in again.
- **It is only a hint.** `detail=none` does not know where the three characters stood,
  so it says "maybe". Every find is read again from its own store.
- **A row knows its own messages and not what they are.** That an old answer is an answer
  often shows only from what stood before it, so a find from before the log is read with its
  neighbours ("A question", rule 3).
- There is nothing in it that is not somewhere else. It may be thrown away at any
  moment, and then it is made again.

Which index, and what it costs: the finding on search in `study/findings/`.

## Rules that must hold

1. **It is made from what a conversation says now**, and never from what an event says
   alone. The log only grows, so words that were edited away, deleted or taken back
   still stand in it. `ThreadFold` is `foldThread` of the app over again: change the two
   together, with a case.
2. **Only filtered text goes in**, filtered again when it is read.
3. **Folding is in Python only**: over what goes in, over the question and over the text
   that is read again. SQLite's own is off (`case_sensitive 1`).
4. **A row and the place that was reached go in together.** Of the log the place moves
   at the end of a look, and putting a thread in twice gives the same rows. So a kill
   anywhere costs a part of the work and nothing else.
5. **One thread of its own**, a daemon. It starts when the app's port opens for the
   first time, so without a paired device there is no index. It never runs on the
   loop, on the server's own readers or on asyncio's workers. It gives way every 3 ms
   and looks at every message whether it has to stop.
6. **It stops before the inbox and the source**, by a mark and `interrupt()`. The server
   waits a second at most, and the process never waits for it.
7. **Nothing polls.** It looks when the server starts, when the search page opens and at
   a question. Then it also compares every old thread with the copy (`changed_at`,
   `covered`, `messages`).
8. **What it needs from the bot's memory is taken on the loop beforehand**
   (`Inbox.sent_from_app`). `Inbox.old_said` runs on its thread and waits for nobody.
9. **A file that can't be used is thrown away and made again**: missing, empty, damaged,
   cut in half, half made, of another version, of another event log (its first event, its
   inode, or an end that went back). One line in the log, without a path. A full disk or
   a lock is no reason to: it says `broken`, keeps what it has and tries again at the
   next look.
10. **Its names are ones git ignores and a confined session can't read**: `search.db` with
    `-wal`, `-shm` and `-journal` (`session-sandbox.md`). Never a `.tmp` or `.new`.
11. **An older version of the bot in between is no trouble**: it does not know the file,
    and the next look catches up.

## A purge

`scripts/event_log_purge.py` takes the whole index away, before anything else and whatever it
was asked to take out: the copy of an old conversation does not say that something in it was
emptied (`changed_at` stays), so the index would keep the words. It is made again at the next
start of the bot, from what is left. A purge that stopped halfway leaves no index either.

## The check

```bash
python scripts/search_check.py            # 40 random sentences, half from before the log
python scripts/search_check.py 200 --seed 7
```

It draws sentences from both stores, asks the code of the app for each, and looks whether the
right place in the right session comes out and whether the page around it has it. Safe next to
the running bot: it only reads, opens no port, asks Discord nothing and does not bring the
index up to date (`AsItIs`). A sentence that is said often may only turn up when its own
session is searched. That counts as found, and it says how many were on the first page.

It prints counts, times and ids, never a text, a word or a title, also not when it breaks.
Counted apart, because they are no fault: sessions the app does not open, what is not in the
index yet (exit 3), and a page that has to come from Discord.

## What is a row

From the log: what somebody said with the names of its files, an answer with its error,
a message or card of the bot, the names of files a session sent, and the titles of its pages
(not what is in them, nor their file names). Not: prompts the bot
wrote itself, states of a run, buttons, a tap said over again, what was purged, and runs
that found nothing new. From before the log: every text that the app shows, with its pieces
joined first, so a sentence across a cut is found.

## A question: rules that must hold

1. **What somebody looks for is private.** It comes in a body and not in an address, and
   is in no log line, no error, no event, no file and no prompt. When something breaks, only
   the kind of error is logged.
2. **Nothing in it is an operator.** Only runs of three characters that our own code made,
   between quotes, go to SQLite. All words have to be in the same message, in any order, and
   half a word counts. Words of one or two characters are only checked in the text that is
   read again. When all are that short, only names are looked at and `names_only` says so.
3. **What is shown was read a moment ago from where it came from**, by the same rules, filtered
   again and checked. If the words are not there any more, the find is dropped and nothing says
   that it was. The same goes for a session the app does not open and for an old message that is
   in the log as well.
   **An old message is read with what stands next to it**, as far as a place where nothing is
   cut through (`older_store.along`, `older.whole`, the same `_cuts` as a page). An old answer
   without buttons or figures of its run is only known by the card before it, so on its own it
   read as a note of the bot: in more pieces it was then never found at all, and in one piece it
   stood there under the wrong name. Only its own messages have to be there still, and only they
   are compared with where the log begins. 3 messages on each side nearly always do, then 12,
   then 100.
4. **A question with a stored key in it finds nothing**, like any other, without a look.
5. **At most three lines of a session**, and `more` only after a fourth one was read again.
   Then that session is left out of the rest of the search, so one long session costs nothing
   and hides nothing. On a later page it can be there again, except when it was left out:
   the cursor carries those.
6. **The newest question of a device counts.** An older one stops between two finds, and inside
   SQLite at the next look at the clock, and gets a 409 that the app ignores. A question looks
   for a second at most. Then it gives what it has, says `stopped`, and its cursor goes on.
   Most finds are a "maybe" that turns out wrong, and the filter for keys is by far the slowest
   part of looking. So a find is first looked at without it (`as_kept`, `as_logged`), and one
   that has the words is made again with the filter and looked at once more. Nothing of the
   first look is ever shown or said.
7. **It has a thread, a reader and a connection of its own**, so a slow question holds up no page.
8. **It waits 0.15 s for what was said just now** and never for the first build.
9. **The state is in every answer** (`SearchState`): how far the first build is, whether the old
   conversations are in it, whether the log can be read, and whether something is wrong.

A cursor is the time of the row to go on below, and the sessions that are left out (100 at most).

## The page: rules that must hold

`app/src/lib/search.ts` asks and keeps, `app/src/screens/search.tsx` draws. `app/src/search.test.tsx`.

1. **The words live in the memory of the page and nowhere else.** The address has at most the
   project, and the address of a find has only its place. The words for the marks go along in
   memory, so after a reload the message is marked as a whole.
2. **It asks 0.2 s after the last letter**, at once with Enter, and not again what is on the
   screen already. An answer to anything but the last question is thrown away.
3. **A new way in is an empty page, and Back is the same one**: words, choice, everything that
   was loaded and the place in it, without a question.
4. **Pages are put together by session**, each find once, and a session stays where it is.
   Nothing glides in the list, because every letter gives another one.
5. **What is shown belongs to the words above it.** When a question fails the old list goes.
   When only "Show more" fails the list stays, and the reason stands at the button.
6. **It says what is not in it**: still reading (with a percentage, asked again every 3 s while
   the page is on the screen), no copy or half a copy of the old conversations, a log that can't
   be read, only names, stopped on time. Nothing gives a total.
7. **409 `stale`** means that another tab of this device asked something newer. It asks again
   half a second later, four times at most. A 404 or 405 can only be a bot from before this.
8. **The keyboard of a phone comes up with the tap**, because the link gives it to a field nobody
   sees and the page takes it over with what was typed until then. `/` and Ctrl K do the same
   next to the list on a computer, not while something is typed or a dialog is open.
9. **A mark has a line under it as well**, and a screen reader hears once per answer how many
   sessions there are.
