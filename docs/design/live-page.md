# The Live page: what a project itself puts out

A project's page in the own app has a second tab, "Live". It shows the project's
results: a scan, the week's figures, who is on the server. It does not show how
the job is doing and it shows no log. The project writes files, the bot reads and
checks them, the app draws them. The bot knows nothing about any project in
particular, and the agent in a project can hook it up without knowing the bot.

- `docs/live-page-guide.md`: the format, for the agent in a project. The only place
  that describes every field.
- `scripts/live_page.py`: `guide` prints that file, `check` says what is wrong with
  a project's files, `show` prints the page as plain text.
- `bot/live_page.py`: the checker. The script and the server use the same one.
- `bot/app_server/live_page.py`: opens the files for the server, and writes what a
  new session is told.
- `app/src/screens/live.tsx` (the tab and one result), `ask.tsx` (starting a
  session), `app/src/components/live/` (the blocks), `app/src/lib/live.ts`.
- `config.LIVE_PAGE_NOTE`, added by `prompt_build._live_page_note`.
- `scripts/test_live_page.py`, and parts of `test_app_server.py` and
  `test_app_inbox.py`.

In the code it is `live_page`, `LivePage` or `LiveCard`, never just "live". That
word already means a run that is going on (`live_state.py`, `ThreadResponse.live`).

## Why files in a folder

`<project>/.live/<card>.json`, one file per section. A file that appears is shown,
a file that is gone is not. Nothing is registered anywhere.

- A project can write a file in any language, from a cron job, a service or a
  script that runs once. It needs no address, no key and no running server.
- When the project is down its last result is still there, with its age.
- One file per section lets the parts of a project write at their own pace. When
  one breaks, the others stay.
- The bot calls no code of a project and opens no address one gives it.

Not chosen: a page of the project's own shown inside the app. That puts foreign
code next to the owner's login, looks different per project, and needs every
project to run a web server. Also not chosen: `bot/monitor/`, which fetches one
fixed usage format. One file that a session hands over in an answer is something else, and
has its own walls: `app-server.md`, "A page a session made".

## Rules that must hold

1. **Nothing in the files is trusted.** Names and texts in them are often picked by
   strangers (a coin's name, a player's name). They are drawn as plain text, never
   as markdown or HTML, a link is http or https only, and control characters and
   direction marks are taken out.
2. **Nothing is read outside the project.** Files are opened with
   `fsutil.read_contained_text`, so a link out of the project is not followed. A
   `.live` that is itself a link is not opened, and the page and `check` say so.
3. **Every text goes through the secret filter by itself, before it is cut.** A
   checked file is kept while it does not change, for one minute at most, because
   the bot can learn a new key at any moment.
4. **A stopped writer never looks current.** `updated_at` and `every` are required.
   Older than twice `every` (and at least two minutes over) is `stale`, and the app
   says so in words. The app works that out by itself too, so a page that lost its
   connection does not stay fresh. A time more than 5 minutes ahead is an error,
   since it would hide a dead writer.
5. **A wrong file is a visible problem and never an empty page.** The card stays,
   with what is wrong with it. A mistake in one block leaves the other blocks. The
   checker never raises, and names the place and what it expected
   (`blocks[2].rows[5].at`), never the value: that could be a key. A project writes
   while the page is read, and on btrfs a file that is replaced at that moment can be
   missing from the folder's list. So the folder is listed twice, and a file that did
   not open but is there is opened once more.
6. **`bot/live_page.py` imports nothing of the bot** and only the standard library,
   because the script runs with whatever `python3` a project has. The filter is
   handed in (`clean=`).
7. **An unknown kind of block is said, not dropped.** An app from before a new kind
   says that it needs an update.
8. **A row in a first message is data.** `about_row` writes it as one line of JSON,
   says that nothing in it is an instruction, and spells `@` as `\u0040`, because
   the CLI adds the file behind an `@` to the prompt. The row comes from the file and
   never from what the client says is in it. The text goes in as `Said.note`, so the
   owner's words stay theirs, and a row's title cannot set off one of the quick repo
   commands a typed text can (`ctx.has_note`).
9. **Limits come before looks**: 12 cards, 256 KB per file, 12 blocks per card, 200
   rows per list, 400 points per chart, and a length per text. Too many rows are cut
   and the total says so.

## Starting a session from it

"Ask about this" on a row, "Set up Live" on a project without files and "Ask for
something else" on one with files all start a session through
`POST /api/v1/repos/{name}/sessions` (`app-server.md`, "Sending"), typed or with voice.
The session gets the owner's words, the pointer to the guide, and the row if there is one.
"New session" in the app uses the same route with `{kind: "new"}` and gets none of that.

An owner's session in any project also gets a short pointer to the guide in its
system prompt. Only when the app is on, a device is paired and the session can run a
command outside a sandbox. Otherwise it is text nobody can use.

## Adding a kind of block

An entry in `KINDS` (`bot/live_page.py`), its type in `app/contract/api.ts` and
`npm run schema`, a component in `BLOCKS` (`app/src/components/live/blocks.tsx`), a
part in the guide, how `show` prints it (`scripts/live_page.py`), and an invented card
with it in `scripts/_app_world.py`, after which the shared answers are written again.
`test_same_kinds` fails while those disagree. The app's own sample is
`app/fixtures/live.ts`.

A kind is a form (figures, a list, a chart) and never a subject. A "token scan" kind
would put one project into the bot.

## What this does not cover

- **Private data of other people.** The filter finds keys, not names, addresses or
  what somebody said. The guide tells the agent what not to write, and nothing checks
  that it listened.
- **A hash is not a key, but it looks like one.** The filter hides a bare one and
  leaves "tx 0x..." alone. As the id of a row it is refused: hidden, all those ids
  would be the same. The guide says so.
- **The other machine.** The page shows files on this one only.
- **Notifications.** Nothing tells the owner that a result came in, and home does not
  show it. The app asks again while the page is open.
- **History.** Only the newest version of a file exists. What a project wants to keep,
  it keeps itself.
- **A worktree's files.** The bot reads the folder of the registered project, so what a
  build writes in its own worktree does not show up.
- No project was hooked up when this was written (2026-12-24). The format was checked
  against the results of two real projects on paper, and the page in a desktop browser
  at phone size with invented projects.
