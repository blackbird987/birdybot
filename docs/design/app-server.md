# The own app's server

The bot serves our own app (`app/`, `own-app.md`) to the owner's phone over
Tailscale, behind a login. A paired device reads everything, and does what the
owner does with the buttons in Discord: instruct sessions, start and branch them,
merge, discard and stop, end or shorten a wait, put things off, answer a held
message, and settle what waits for them outside a session (a key a session asks for,
a deploy, an update, another machine's question). It never gets the value of a key.
What stays in Discord is under "Known limits". The app for Android and for the desktop
that shows these pages has a note of its own (`shells.md`).

- `bot/app_server/service.py`: opens and closes the port, answers `/app`.
- `tailnet.py`: this machine's Tailscale addresses and names, who may connect.
- `access.py`: pairing codes and paired devices.
- `pc_door.py`: a pairing code for the owner at this machine, over a Unix socket.
- `web.py`: the HTTP side, headers and errors.
- `capture.py`: copies the bot's state on the event loop.
- `source.py`: makes one shared `World` from it in a worker.
- `model.py`: the `World`: states, families, archive, pages. Pure.
- `resting.py`: what goes on by itself later (a wake, a watch, a held start), and
  which of those the owner has to look at. Pure.
- `offers.py`: what can be done now about a session or an item. Pure. The server asks
  it to show a button and the inbox asks it again when one is tapped.
- `history.py`, `events.py`, `branches.py`, `text.py`: the readers and the filter.
- `pictures.py`: the bytes of a picture or a file in a conversation, from the bot's own copy
  or once from Discord.
- `older.py` with `bot/discord/older.py`: what was said before the event log was there.
- `live_page.py`: what a project itself puts out (`live-page.md`). Not the runs that
  are going on, those are `live` in a thread.
- `builds.py`: keeps the served app as new as the bot.
- `push.py`: one ping to a device: the key pair, which addresses are allowed, encrypting,
  signing, sending. `app/public/worker.js` is what receives it in the browser.
- `pings.py`: which pings there are and when, one table of marks per device, and the loop.
- `inbox.py`: what the server needs from whoever takes a message in. The real one
  is `bot/discord/app_inbox.py`, so this package imports no Discord code.
- `bot/discord/mirror.py`: the copy in the Discord thread, and whose words it is.
- `bot/discord/inbound.py`: the one path every message, tap and action takes,
  from Discord and from the app.
- `bot/discord/app_actions.py`: takes a tap from the app. `bot/discord/taps.py`: what a
  tap does, for the app and for Discord's own buttons.
- `bot/engine/chain_git.py` (`branch_offer`): whether a session has a branch to merge
  or discard, and which run that is for. The server and the inbox both ask it.
- `scripts/test_app_server.py` with `scripts/_app_world.py`, the invented bot, and
  `scripts/test_app_inbox.py` for what happens to a message. `scripts/test_app_actions.py`
  and `scripts/test_taps.py` for the buttons, `scripts/test_older_messages.py`.
- `scripts/test_app_push.py` with `scripts/_push_service.py`, a scripted push service on
  this machine, for the pings.
- `scripts/app_https.py` with `scripts/test_app_https.py`: https in front of it all.

## Use

The first device comes in with `/app pair`: it gives a link with a code. Open it on
a device that is on the tailnet and tap Connect. Every next one can also come from a
device that is in already: **Devices and apps**, at the bottom of home, gives the same
link and code, lists what is paired, forgets one, installs the page from Chrome and
hands out the Android app.
At the bot's machine `python scripts/app_pair.py` asks the running bot for a code, also for the
first device, and needs no Discord.
In Discord `/app devices` and `/app forget` do the last two, also when no device is left.
All three commands are owner-only and only the owner sees the answer.
`APP_PORT` in `.env` moves the port (8082), `0` turns the app off.

## Rules that must hold

1. **It never holds up the bot.** It starts in the background after Discord is
   up and stops right after `stop_event`, before the drain. Every failure is
   logged by its type and tried again. aiohttp waits 60 s for open connections
   by default, which is all of the unit's `TimeoutStopSec`, so the timeout here
   is about 2 s.
2. **It listens only while somebody could use it**: a device is paired or a code
   is open. A bot whose owner never asked for a code opens no port, and that
   includes the second machine.
3. **Only on this machine's tailnet addresses and on 127.0.0.1, never 0.0.0.0.** The
   answer of `tailscale ip` is checked against Tailscale's ranges before anything
   binds. 127.0.0.1 is there because `tailscale serve` comes from this machine when it
   puts https in front, and it gives nobody more: every program here already reached
   the tailnet address, both ask for the same token, and a confined session has a
   network of its own whose list of hosts takes no `localhost` and no address.
   Peers outside those ranges and loopback are refused, and so is a `Host` that
   is not this machine (a web page could otherwise point a name of its own at
   this address).
4. **Tailscale's identity headers are never trusted.** On the plain address and from
   this machine anybody can send them. A request with `Tailscale-Funnel-Request` is
   refused: `tailscale serve` puts that on what comes from the public internet.
5. **Only a hash of the token is stored**, and the token goes in a header and not
   in a cookie: a cookie is shared by every port of a host, and other projects
   are served on other ports of the same name.
6. **A wrong code never voids the right one.** It is slowed down instead (10
   tries a minute for everybody together, 5 for one address), so one bad guess does
   not send the owner back for a new code and one guesser does not hold up the
   others. Behind the proxy everybody is 127.0.0.1, so there `X-Forwarded-For` says
   who it is. A program on this machine can make that up, which is why it only counts
   and never lets in: together they still get 10.
7. **A device file that cannot be read lets nobody in**, and nothing overwrites
   it. The log says so once, and the file is tried again every half minute.
8. **Code, token and what somebody wrote never reach `bot.log`**, also not with an
   error: only the type of an exception is logged, because its message can quote
   the text. The access log is off, because the addresses hold thread ids.
9. **Bot state is copied on the event loop, in one step without an await**
   (`capture.take`). `live_state.snapshot` and `replay_queue.read_queue` are not
   safe in a worker. Everything after the copy runs in two threads of the
   server's own and gets only the copy.
10. **The event log is opened read-only.** Events, gaps, `removed` rows and the
    newest id come from one read transaction, so an event written meanwhile is
    in this answer or the next, never in neither.
11. **Text is redacted first and cut after.** The other way round half a key can
    stay. Bodies from the log are filtered again on the way out, for a key the
    bot learned about later. Error texts from old history lines are not sent,
    because those were cut first.
12. **Sixteen requests change something: the pairing, a message, a pick, an action on a
    session, one on an item, the answer to a held message, a snooze, the settings of a
    session, a new session, a message and a new session with voice or pictures, a code for
    one more device, forgetting one, where this device's pings go, a test ping, and a ticket for a page a session made.** They
    take JSON only, and only from a page of this server (`_sent_json`). The two with voice or
    pictures are the exception: those are forms, and keep the same checks (see "Voice and
    pictures"). One more POST changes nothing and has no login, `/share` (see "The share
    address"). Everything else is GET. No CORS headers. The policy in `HEADERS` allows
    this server and nothing else, and what the page itself holds: sound it recorded
    (`media-src blob:`) and pictures it fetched (`img-src blob:`). In a frame it may show
    `/page/` of this server and nothing else. **One answer has another policy**, a page a
    session made, and it gets that because of its class and never because of a path (see
    "A page a session made"). The browser check of 2026-12-23 found no
    violation with `style-src 'self'`, so there was no reason to widen it.
13. **Two harnesses, one set of answers.** `test_app_server.py --write` puts what
    the server says about the invented bot in `app/contract/server-answers.json`.
    That harness fails when the file is out of date, and
    `app/contract/server.test.ts` holds the same file against the schema and the
    app's own grouping. Do not edit the file by hand.

## Sending: rules that must hold

`POST /api/v1/threads/{id}/messages` with `{id, text}` and `/choice` with
`{id, button}`. The answer is `sent`, or `held` for a message that may hold a
key. For the buttons see "The two doors for a button".
`POST /api/v1/repos/{name}/sessions` with `{id, text, about}` and any of `mode`,
`effort` and `model` starts a session and gives its `thread_id` too, see 9. In this order (`bot/discord/app_inbox.py`):

1. **The secret door comes before Discord.** Nothing is posted, stored or logged
   before `secret_door.screen_app` has passed the text, and when it throws,
   nothing is sent. A key it is sure about is taken out. One it is not sure about
   puts the message on hold, see 13.
2. **Discord gets a copy.** Discord stays complete that way, and the judge, the
   plan check, the end card and a fresh session's briefing read there what the
   owner asked. The copy pings nobody. When Discord refuses one piece, the others are
   deleted and nothing starts. When Discord is away the message goes to its session all the
   same and the copy is made later, in order and once (`discord-away.md`). The event is then
   on the disk before the turn starts.
3. **The id is stored before the turn starts**, with no await in between
   (`app_sends` in `state.json`). The app makes the id and sends it again with
   every retry, so a lost answer never starts a second turn. An id belongs to one
   thread. After a failure it is free again.
4. **A copy counts as the owner's words by its stored id, never by how it looks.**
   A session can write the marker line too. `mirror.sent_from_app` is the only
   thing that says so, for `owner_messages` and for the briefing.
5. **One inbound path.** A message from the app and one typed in Discord both go
   through `inbound.run_typed`, a pick through `inbound.run_choice`, a button about a
   session through `inbound.run_action` or, when it starts work, `run_starting_action`.
   Every other button is a function in `taps.py`, `deploy_flow.py` or `peer_turns.py`
   that Discord's button calls too. A new front end adds a field there and never copies
   the function: a second shell with its own copy went stale and was removed (35beac3).
6. **A pick claims the offer with no await before it** (`choices.claim_for_tap`), so
   of a tap in Discord and one in the app exactly one wins. The other gets `stale`.
7. **No owner, no sending.** Without `DISCORD_USER_ID` the bot cannot tell whose
   words they are and refuses. So does a thread without a session behind it: The
   Ark, a control room, an archive or a monitor thread.
8. **The request never waits for the turn.** The turn runs in a task of its own. On
   a stop the inbox takes nothing new and finishes what is half way, and the turn
   lands in the restart queue like any other (`drain-queue.md`). A message with pictures
   gets longer for that (`_UPLOAD_SECS`): cut off while it goes up it can be in Discord
   with nothing here that says so, and the next try would post it twice.
9. **A new session is an empty thread and then the same steps in it**
   (`AppInbox.start`). The thread is called "new-session" and not after what the owner
   wrote, because that was not screened yet. A small line says what it is about, for
   whoever reads it in Discord (`mirror.ABOUT`): it pings nobody and shows no preview of
   a link, and when it fails the session still starts. When anything after that fails,
   the thread is removed and the id is free. It needs Discord for its thread, so while
   Discord is away it is refused in words, with since when, and the app keeps what was written.
   A held message keeps its thread, because Discord asks about it in there too. An id belongs to one project, and trying again
   with it gives the same thread. Its clips are written out before the thread is made,
   so the usual failure leaves nothing to remove. Its settings are on the thread when it
   is made, before the first turn reads them.
10. **What a session is about comes from the project's file, never from the client**,
    and goes in as `Said.note`, apart from the owner's words (`live-page.md`, rule 8).
    `about` is `{kind: "new"}` for a session about nothing in particular: that one gets
    the owner's words and nothing else, and no line about it in Discord.
11. **The answer carries the bot's own time of the send** (`SentResponse.at`). The app
    shows a session it just sent to as working before the bot says so, and compares that
    time with `generated_at` of the page. So a phone with a wrong clock changes nothing.
12. **`GET /api/v1/sends/{id}` says what became of a message** that got no answer: sent,
    held, or nothing known. The app asks it before it shows "Not sent", so a message that
    did arrive does not stay there. It gives the state and the thread, never the words.
    While the bot is not ready it says so (503) and never "nothing known": the app would
    take that for "it never came".
13. **A held message can be answered in the app** (`POST /api/v1/sends/{id}/answer` with
    `{id, hold, choice}`). The question is the one the card in Discord asks, and whichever
    is answered first settles both (`secret_door.resolve_hold`). It says less than the card:
    nothing of the value, not even its end. A private key is only a choice where it can be one.
    With more than one doubtful value the next question follows, with a new `hold`, so a
    slow second tap cannot answer a question nobody saw.
14. **`suggested` names the suggested reply a message was made from**, and the message goes only
    while that one stands (`suggested-reply.md`). Otherwise the answer is `stale`, before
    anything is posted, and the app asks.
15. **`remarks` is what the owner said about parts of one answer**: `{answer, items}`, at most
    20, each a `piece` with a text or a clip. A piece reaches the session as something it
    wrote itself, so it is never taken on trust: the bot reads the event with that id, in that
    thread and of kind `result`, takes the known keys out, and takes only a piece that stands
    in there. Anything else is `stale`, before anything is posted. After that it is cut at 600
    characters. Pieces, remarks and the owner's other words share the limit of one message.
    - **The secret door reads the remarks and never the pieces**: those are the session's own
      words. It takes a list of typed parts and gives that list back, also when it held the
      message, so a key taken out of one remark leaves the others with their own piece.
    - **The session gets a line of the bot's, then each piece with `> ` before every line and
      then the remark** (`Said.remarks`). A directive in a piece is made harmless.
    - In Discord every line of a piece starts with `mirror.PIECE`, so `mirror.words` leaves
      them out and nobody reads a piece as the owner's words, in a second message either.
    - A message with remarks that waits can be cancelled or sent now, not changed.

## Messages that wait: rules that must hold

What is said to a session at work waits until that is done (`kill-steer.md`).
`waiting` in the thread's answer lists those messages, `interrupt` says whether a
new one may stop what runs.

- **They are read from the entries themselves,** copied on the loop with the rest
  of the capture, in the order the lock hands out. Nothing about them is kept.
- **Only the person's own words are shown.** The notes the bot put around them,
  tweets, and the paths of files stay behind. A key is taken out before the text
  is cut. A text that is longer than the app gets cannot be changed there.
- **A message is in one list.** One that waits for a usage limit, the brake or a
  restart is in `resting` and never here as well.
- **`interrupt` and Discord's Steer ask the same function**
  (`steering.may_interrupt`). It is null when nothing has the thread. Then a
  message simply goes.
- **Interrupting is a flag on the message** (`interrupt` in the JSON, or a part `how` in
  front of a form), and it is carried to the moment the message is in line
  (`RequestContext`, `steering.turn`). So whatever can still hold it back, the door, a usage
  limit or the brake, does so before anything is stopped. A request that comes again finds
  its id and stops nothing. One that may not interrupt waits, and the thread says why.
- **Sending one now and cancelling one are taps** (`send_now`, `cancel_waiting`, with the
  message as target), through `steering.put_first` and `take_back`, which Discord's Steer
  and Cancel use too. Whichever of started, changed and cancelled comes first wins with no
  await, and a later tap is `stale` and says which it was. After a restart a message has
  another id, so an old page gets `stale` and never a second run.
- **A change** (`POST /api/v1/threads/{id}/waiting/{message}` with `{id, text, revision}`)
  is for the words on the screen: another `revision` is `stale`. The message is held first,
  then its new words go through the door (`secret-intake.md`), and then the prompt is made
  again from them and what came with it. A guest's words are not the owner's to change, a
  button has none.
- **Discord follows after the answer** (`bot/discord/copies.py`): the bot's own posts are
  edited or deleted, and what somebody typed in Discord stays, with the new words in a post
  under it. Which posts hold words is read from Discord and never counted from the old text:
  a long message has several, and posts with only pictures among them. When Discord refuses,
  a line in the thread says so. What the session gets does not depend on any of it.

## Mode, effort and model: rules that must hold

`POST /api/v1/threads/{id}/settings` with `{id}` and any of `mode`, `effort` and `model`.
Null is back to the default. The same three go along with a new session. Home, a project
and a thread say what there is to choose (`Settings` in `app/contract/api.ts`): what the
thread has of its own, the default, and every choice with its name.

1. **There is one list, in `bot/platform/modes.py`.** The server checks against it and
   sends it to the app with the names. The app has no list of its own, so a new level
   shows up by itself. A wrong value is a 400 and nothing is made or changed.
2. **One function sets them** (`set_thread_settings` in `bot/discord/thread_ctx.py`), for
   the app and for the buttons on the welcome card.
3. **They hold from the next turn**, and a turn that ends must not undo them. A turn
   carries its own copy for minutes, and used to write all of it back. It now writes back
   only what it changed itself (`RequestContext.settings_to_keep`). A chain is one run of
   turns with one copy, so a change made meanwhile holds after the chain.
4. **It is not a message.** Nothing is posted, no turn starts, and the id is stored
   without an await before it, like a snooze. A session that runs may be changed.
5. **The default is named and not filled in.** Choosing the value that is the default
   now sends null, so the session follows when the default changes. The model has no
   default the bot can name: that is the CLI's own.

## Snoozing: rules that must hold

`POST /api/v1/sessions/snooze` with `{id, threads, until, when_short?}` puts one session off
or many, `until` in unix seconds or null to take them back, and answers `{put, stayed}`.
`POST /api/v1/threads/{id}/snooze` with `{id, until}` is the one from before, for a page that
was still open, and goes the same way (`bot/discord/app_later.py`). When a session is put off and when it returns is decided in `waiting.collect` and
`bot/engine/snooze.py` (`needs-you.md`), so Discord and the app agree. Here:

1. **It is not a message.** Nothing is posted, no turn starts and `last_human_at` stays as
   it is: a word of the owner ends a snooze, so it would end the one it sets.
2. **No await up to the stored id**, like the others. The same id again gets the same
   answer and does not move the time.
3. **At most 14 days, and in the future.** A thread that runs is refused: nothing waits
   there. So is one that only rests: it is not on the list that Later takes things off.
4. **`snoozed` is a state of its own** and a list next to `waiting`. Such a session is not
   in the archive and is not counted as needing the owner. A spawned child that failed
   has no item (its parent answers it), so it cannot be put off.
5. **Many are one id, one save and one Undo**, at most 400. What cannot be put off stays and
   is named with the reason.
6. **`when_short` takes no `until` of its own**: the latest moment there is goes with it.
   `home.inbox` is how many units the inbox holds, counted by the server as `groupSessions`
   counts them in the app (a family once, what is put off not). `server.test.ts` holds both
   to the same answers. The bot goes by it to bring one back, and the app to leave the choice
   out when it would be back within a minute.

## Pins: rules that must hold

`POST /api/v1/threads/{id}/pin` with `{id, pinned}` keeps a session at hand
(`bot/discord/app_marks.py`). `pinned_at` on a session gives the order, the first one
pinned on top, and pinning it again leaves it in its place. Here:

1. **A pin is the owner's mark and nothing else.** It is no word in the session, so one that
   is put off or closed stays that way, no state changes and no list in Discord is redrawn.
2. **It never touches a pin in Discord.** A forum has one slot and the control room owns it.
3. **`home.pinned` has all of them**, whatever they do. On the page of its project a pinned
   session is sent also when it is quiet, and it is not in the archive. A family whose head
   is pinned is sent whole.

## The latest of a project: rules that must hold

`GET /api/v1/repos/{name}/latest` is what an opened project on Home shows: its five
sessions something happened in last, and all others that are active (`World.latest`). Here:

1. **It is a light read**: no git, no archive, nothing of what is not shown. On a copy of the
   real state with 37 projects (2026-12-30) the heaviest took 4 ms and 7 kB, 3 kB as it is
   sent. Home itself is 34 ms and 56 kB, 13 kB as it is sent.
2. **Nobody polls it.** The app asks when a row opens, and again only when Home's summary of
   that project says something else.
3. **One that another session of the same project started is only in it while it is active.**
   Otherwise the head of the family stands for it. A pinned one is left out: it stands in
   Pinned, above the projects.

## A name of the owner's: rules that must hold

`POST /api/v1/threads/{id}/name` with `{id, name}` gives a session a name
(`app_marks.py`), and `bot/discord/thread_names.py` brings it to Discord. Here:

1. **The owner's name wins everywhere**, for good. Whatever writes a title looks the name up
   right before the edit in Discord and again before it writes the topic: the title the bot
   makes, the first prompt, the repair of old titles, the family color, sleep and wake.
2. **Every edit of a thread's name goes through `thread_names`.** Discord takes two in ten
   minutes per thread, and discord.py answers the third by waiting, minutes long. So they
   are counted there together. Without room a name or a sleep mark is tried again each
   minute, a title at the next turn, and no turn, wake or close waits for one.
3. **Only the newest name is sent**, from the tick, and `name_due` on the mark says it still
   has to be. That holds through a restart. A post that is put away is woken for it and put
   away again, also when Discord took too long.
4. **What looks like a key is refused** before anything is stored, and neither the answer nor
   the log repeats it.
5. **A name changed by hand in Discord is not taken over.** The app keeps showing the
   name given in the app, or else the bot's title. A name given in the app goes over it at
   the next edit there, and without one the sleep mark leaves it as it is.

## The two doors for a button: rules that must hold

`POST /api/v1/threads/{id}/action` with `{id, action, target, message_id?}` is for what
belongs to a session. `POST /api/v1/items/action` with `{id, key, action, stamp?}` is for
what waits for the owner without being one. A page says what can be done now: `actions`
on a thread, `can` on a session that rests, `actions` on an item. The app shows buttons
for these and for nothing else. For both doors:

1. **What was offered is asked again, by the same function** (`offers.py`, and
   `branch_offer` for a branch). Every offer names what it is about: a run, a wake, an
   entry of the queue, the key of an item. The tap sends that name back. When it is not
   what would be offered now, the answer is `stale` and nothing is done.
2. **The order is: check, store the id, take it, work.** No await until it is taken, so of
   a tap here and one in Discord one wins and the other hears that it was too late. When
   nothing was taken the id is free again. The same id never does something twice.
3. **What a tap does is written once**, in the function Discord's button calls too. The
   card in Discord is settled as a tap there would do it, and when that fails the work is
   done all the same.
4. **What takes long is done after the answer.** The item says `busy` meanwhile and offers
   nothing. What came of it is an `outcome`, on home and on the project for 15 minutes. A
   key that was allowed or denied has none: the session says so itself.
5. **Logged are the action, the ids and the kind of item.** Never a command, what it
   printed, a question or a name of a key.

What each one may do:

- **Start now, Queue, Stop waiting** (a wake, a watch, a held start). Start now goes
  ahead of the weekly brake, because a tap of the owner always does. A parked run is not
  started by the tap: only its time moves, and the loop that starts all of them starts it.
  Stop waiting ends that one wait. A reminder in the same thread stays (`watches.md`). A
  start that waits for a restart has no buttons: it is over in a minute.
- **Retry, Continue the chain, Resume, Resolve** go through
  `inbound.run_starting_action`, and only where the bot's own state offers them: the last
  turn failed or was stopped, a chain is paused, a parent has a card to pick its wave up, a
  merge is pending.
- **Build & ship, Short version, Continue anyway** go the same way, and are about the last
  answer. A short version is not a last answer, so what it is about keeps its offers.
  Build & ship is there when that answer's card in Discord has the button
  (`buttons.button_names`, so there is no second rule). Short version too, and then only when
  the answer did not fit on that card (`tldr.md` holds what it may do). Continue anyway comes
  in place of Continue when a check stopped the chain: the check before a release, or one that
  the owner has to do by hand. It is about that check, also when something ran after it.
- **Where are we?** goes that way too, and is there at any session that rests and has had a
  turn: below its last answer and in its menu. `tldr.md` holds what it is told and may do.
- **This got past everything** marks a finished answer in `data/missed.jsonl` (`judge.md`),
  whatever the session is doing, and then asks once what kind of miss it was. It starts
  nothing and posts nothing. The app and Discord find the same mark (`missed.note`), so two
  taps count once. A check that found nothing new cannot be marked.
- **Close** closes a thread through the end card's own gate (`session-recap.md`). What it
  would leave undone is in `open`, and the app shows it before it asks. It has a request
  of its own, see "Closing with Undo". `action: close` is for a page from before that and
  goes the same way, as a list of one that was asked already.
- **Branch** starts a second session from one answer. `answers` says which ones can. The
  new thread and the copy of the conversation are made by the function `/branch` uses.
- **Allow, Deny** (a key a session asks for): the app shows the name of the key, the
  project and the reason. Allow gives that project the stored key, as in Discord. **The
  value is never in an answer, a log line or an event.** A new key cannot be typed in here.
- **Approve, Deploy**: the whole command is in the item with its line ends, and `stamp`
  is a hash of it and of the folder it runs in (`deploy.what_runs`). A tap without the stamp of
  the command as it is now is `stale`, so nobody approves a command they did not see. The tap is
  compared once more in `deploy_flow` itself, with no await before the project is claimed.
  Approving does not deploy. One deploy per project at a time, whoever started it.
- **Deploy or restart whenever** (`deploy` in a project's answer): the same item, under the key
  `deploy:<repo>:` with nothing after the last colon, when no merged work waits. When some does,
  that item is the only offer and the project's page points to it, so there is never a second
  button with its own busy state. The item names the sessions that work in the project, because a
  deploy does not wait for them. How the last one went is there for a day, with the end of what the
  command said, redacted before it is cut, in memory only. A failed one is a notice too
  (`needs-you.md`) and stands until a good one. A deploy whose own check fails afterwards
  counts as failed in both places.
  **The bot's own project has no such button, and the server refuses it**: its deploy goes on
  after five minutes whatever runs. The page points to the restart on Settings, which waits.
- **Update, Later** (an update of the bot): lands the commit that was shown
  (`peer-link.md`). When the bot has to restart, for this or for its own deploy, the item
  stays `busy`, for at most 5 minutes: whoever comes up answers for itself.
- **Run once, Decline** (a question from another machine): the same check before the run as
  the card has, and no unchecked path (`peer-link.md`).

### What a lost phone can do

Whoever holds the owner's phone unlocked can do everything above: read all sessions, tell
them to do anything, merge, approve a deploy command and start it, give a project a key
the bot has stored, and update the bot. The app asks to confirm the ones that cannot be
taken back, and that is there against a slip, not against a person. They cannot see
the value of a key. They can turn on pings for that phone, choose
which ones, and send it a test, five times in five minutes. That makes the bot call a push
service, but only one it knows, and never an address in the house. **A phone that is locked can
show something too**: a ping has the project, the title of the session and its first line, and
whether the lock screen shows those is a setting of the phone. **The answer is to forget the device in
Discord** (`/app forget`): it is out with the next request, also on a page that is open.
Each new button is a decision about this paragraph, so it changes with it:

- **Open a page a session made** (2027-01-01): it shows what the device could read already, a
  file in an answer. What is new is that code of a session runs on the phone. It runs without
  the login, the app's storage or the network, and a browser that can't keep it in gets the
  page without its code.
- **Search** (2026-12-31): the same reading, only faster. They could already open every
  session, and now they find a word in all of them at once. A stored key is not found, also
  not when it is what they search for.
- **Deploy or restart whenever** (2026-12-31): they could run a project's command at any moment
  and as often as they like, not only when merged work waits. They cannot change the command
  there. But a session they start can change a script it calls, and that was so before.
- **Restart the bot** (2026-12-31): they could make it start again, again and again. It waits
  for what works, at most about an hour, and what is stopped goes on after the start, so it costs
  time and no work. Updating the bot restarted it already.
- **Quiet hours** (2026-12-31): off, and the owner's devices ping at night. On for the whole day,
  and they hear nothing until they look, while sessions decide small things themselves. A notice
  about a new device pings anyway. The times before it are kept, so it is put back in two taps.
- **The weekly brake** (2026-12-31): off or lower, and what starts by itself can use up the week.
  Sending messages did that already. It is on again with the next week, and in the same place.
- **Schedules** (2026-12-31): they could have the bot do something every day, also with the right
  to change files, or pause and delete the owner's own. A session they start could do the same
  work already. What is new is that **a schedule goes on after the phone was forgotten**, so each
  one remembers the device it was made on, and forgetting a device, in the app and with
  `/app forget`, names the ones it and the devices it added made. They are not stopped by it: they
  may well be the owner's. One that was changed elsewhere, or made with `/schedule`, is in the
  same list under Settings.
- **Run a schedule now** (2026-12-31): also from the notice of one that failed. The brake does not
  hold it. Sending a message did that already.
- **Add a project** (2026-12-31): they could register a folder that is next to the owner's
  projects, or make an empty one. A session elsewhere could read those folders already. They see
  the names of the folders there, which they did not before.
- **Make a private repo on GitHub** (2026-12-31): empty, under the owner's account, and asked about
  once more. It is the only one here that leaves the PC. They cannot make a public one, and nothing
  that is on the PC goes there with it.
- **Hide a project, or write its description** (2026-12-31): both are taken back in the same
  place. Hiding deletes nothing, and what waits in the project stays in the Inbox.
- **Close, also many at once** (2026-12-30): they could empty the owner's list in one go, up
  to 400 sessions. Nothing is lost by it: a closed session is in the archive of its project,
  its work is untouched, one with a branch stays open, Undo works for a minute, and a word
  in it opens it again.
- **Later, also many at once** (2026-12-30): the same list, emptied for at most 14 days. All of
  it comes back by itself, and what is new in a session brings it back sooner.
- **Pin** (2026-12-30): they could move sessions to the top of the owner's own pages. Nobody
  else sees it, and Unpin is in the same place.
- **Rename** (2026-12-30): they could call sessions something else, in the app and in Discord,
  80 characters at most. That can mislead, but nothing in the session changes and it starts
  no turn. The name before it is not kept: the owner gives it a new one.
- **Interrupt what runs** (2026-12-30): Stop could do that already. What is new is that a
  chain ends with it, which costs the step it was at. The work so far is on its branch, and a
  release or a merge is never cut off halfway.
- **Change or cancel a message that waits** (2026-12-30): they could turn what the owner
  asked into something else before the session reads it. They could send the session anything
  already, so this adds no reach. It is not hidden: the log keeps the first words, the
  conversation says "Edited" or "Cancelled", and a guest's words cannot be changed.
- **Build & ship, Short version, Continue anyway** (2026-12-30): they could have a plan built
  and merged, or a chain go past a check that stopped it. Typing "ship it" did the same
  already. There is no second question before them, as in Discord.
- **Send documents and code** (2026-12-30): they could give a session files to work with, and
  words could do that already. A file goes past the check for keys and is read by the session,
  the bot itself never runs or opens one.
- **Read the files a session sent** (2026-12-30): logs, diffs, transcripts and reports, on
  top of the conversation they could read already. Keys the bot knows are out of the texts, as
  in Discord. A PDF or a zip is handed over as it is. What the owner uploaded cannot be
  fetched, and a file on the bot's machine that was never sent cannot either.
- **Send by itself** (2026-12-31): what was written on the phone without a connection goes when
  the app is open again, within the hour, without another tap. Whoever holds the phone could
  send it anyway, and what the owner wrote for later is theirs to remove.
- **Where are we?** (2026-12-31): the session tells in a few lines what is done, what is
  running and what waits for the owner. It can change nothing, and all of it could be read
  already.
- **Start fresh** (2026-12-31): they could have a conversation go on in a new one that knows only a
  summary. Only when it is nearly full and nothing of it is still to come, and until the next
  message "Go on in the old one" undoes it. After that the old conversation is still there to
  read, but the session no longer knows it.
- **Sign in to a Claude account again** (2026-12-31): the heaviest one here. They could renew the login
  of an account, but only with a login of that same account: the page of Claude asks who they are, and
  the bot refuses any other account. So a phone where the browser is still signed in to Claude is
  enough, and that phone could do the same on Claude's own page. They can't see the login that is there,
  take it away or put another account in its place. What they can do is start one again and again: one
  at a time, and nothing changes until one is proven. "Wait with this" could keep an account that is out
  off the owner's list for a week.
- **"Got it" on a notice** (2026-12-31): they could clear a warning before the owner sees it. A
  state that still holds is back at the next look, the log and Discord keep the rest, and a device
  can't clear the notice about itself or about one it let in.
- **This got past everything** (2026-12-30): they could spoil a count that only says how well
  the checks work. Nothing acts on it by itself.

## A message without a connection: rules that must hold

`app/src/lib/outbox.ts`, `not-sent.tsx`. The server's part is rule 3 and 12 of "Sending".

1. **By itself goes only a message that got no answer at all** (`failed` with `unknown`). One
   that was refused, held or asked about never does: somebody has to look at it.
2. **First the question what became of it, then the same id again.** The id is what makes it
   arrive once. The rest of this list only keeps two tries from meeting for nothing.
3. **There is no state of its own for it.** An older version in another tab throws a message
   with a state it does not know away, so it stays `failed`, with fields next to it.
4. **It goes when the browser says it is online, when the page comes in sight, at the first
   answer of the bot after a failure, and at the check there was already.** A try that fails
   again waits 15 seconds, twice as long each time, up to 5 minutes.
5. **One at a time per conversation, in the order they were written.** A new message stands
   behind one that will still go by itself. One that needs the owner holds nobody up.
6. **One tab sends it.** It writes an end time next to the message and holds a lock where the
   browser has one, so another tab does not take "sending" for "failed" halfway.
7. **After an hour it asks: "Send it now?"** The hour is counted from when it was written, and a
   clock that went back counts as over. What was right to say may not be right any more.
8. **By itself it never interrupts.** "Interrupt now" is dropped and the message waits its turn.
   Changed words for a waiting message go only as that change. When the message is out
   already, they come back to the field by hand.
9. New sessions, pictures, files and recordings follow the same rules as long as the device still
   has every part.

## Closing with Undo: rules that must hold

`POST /api/v1/sessions/close` with `{id, threads: [{thread, target, confirmed?}]}` closes
one session or many, and answers `{closed, stayed: [{thread, title, why}], undo_until}`.
`POST /api/v1/sessions/close/undo` with `{id}` takes it back. `bot/discord/app_closing.py`

1. **The list and Discord hear of it at different moments.** The owner's mark
   (`needs-you.md`, "Closed by the owner") is set at once, so every list is right with the
   answer. Discord's own Close is pressed after the minute for Undo, with the moment of the
   tap. So nothing has to be opened again in Discord for an Undo.
2. **One request is one id, one save and one Undo**, however many sessions are in it. The
   marks, the group and the id are written together before the answer. The answer is kept a
   day, and the id as long as any other, so a request that comes twice closes nothing twice.
3. **Each session is asked again as with every tap** (`offers.why_open`), with no await up
   to the store. With several, one that works, goes on by itself or has a branch that is not
   merged stays open and is named with the reason. One alone may be `confirmed`, because the
   app asked first. Open items on an end card do not keep a session open. The `target` of
   each comes with the lists (`offers.close_target`), so picking several needs no extra
   request, and it stays the same through a check that found nothing new.
4. **No timer per close.** The groups are in `platform_state["discord"]["closings"]`, and the
   loop that saves every 60 seconds looks for one whose minute is over. That is a task of its
   own and never two at once, so a slow Discord cannot hold up a save. It waits until the bot
   knows its threads, and so a restart in between changes nothing.
5. **At that moment it is asked once more.** A turn with news or a word of a person since the
   tap: it stays open. A run or a merge that is going on: next minute. Closed in Discord in
   the meantime: done. A session is taken off the group after it was closed and not before,
   so a restart right there closes it twice, which does nothing, and never not at all. While
   Discord is away the group stays. One that Discord refuses five times while it is there is
   left at the mark.
6. **Undo puts back what was there**, also an earlier close. It is too late once the first
   session of the group is being closed in Discord, and then it says so.

7. **What the head of a family started can go along.** `actions.started` lists it: sessions
   it started itself (never a branch of it), in every project, that are finished and have
   nothing left: at work, waiting, failed, stopped, closed or with a branch means not on the
   list. Each has its own `target` and goes in the same request, so there is one Undo. The
   app shows them by title and project with one box for all, which is on.

## Merge, discard and stop: rules that must hold

In `actions`, `stop` is the run that can be stopped, and `branch` the branch that can be
merged or discarded, with the instance to name and whether that is already going on
(`busy`).

1. **What is offered comes from the bot's state now, never from an old card.** Discord
   leaves buttons on cards long after they stopped working. On 2026-12-25, 37 results
   of chain steps in the event log still had an open Discard, and for 36 of them the
   bot knew no branch any more. So the app leaves `merge:` and `discard:` buttons out
   of its list of open buttons (`app/src/lib/facts.ts`).
2. **"Ready" means what it means in Discord.** `branch_offer` asks `ship_candidates`,
   like fleet ship and "Needs you": a finished run, a live branch and worktree, commits
   ahead of its base, nothing running in the session and no stored chain. When git
   cannot answer, nothing is offered.
3. **The run to act on is not simply the newest one with the branch**
   (`acting_instance`). The turn that writes the end card copies the branch and
   finishes after the build, so it is the newest, while the card, a pending merge, the
   resolver and the retry buttons all go by the build's id. Acting on the wrong one
   leaves the card's Merge row standing, loses the outcome and misses a resolver. The
   order is: the run with a pending merge, the one the end card names, the newest
   finished turn that is not a helper. If only a helper still has the branch, nothing
   is offered.
4. **"Running" is also asked by branch** (`is_branch_worked_on`). "Resolve with Claude"
   edits the build's worktree from a session of its own, so asking the thread's session
   does not see it. While it runs, Merge and Discard are not offered and Stop is.
5. **"Going on" is compared by repo and branch** (`branches_in_flight`), because several
   runs share one branch. A merge tapped in Discord blocks one from the app, also when
   the card there is about another run. The app's own tap counts from the moment it is
   taken (`announce_branch_action`), so the next page already says `busy`.
6. **Everything is asked again on the loop when a tap arrives**, with no await up to the
   stored id. What the phone showed can be a minute old. When the answer is no longer
   the run that was sent, it is `stale` and nothing is done. Only the commits are not
   counted again, because that starts git.
7. **The outcome lands where a tap in Discord would put it**
   (`recap.branch_message_id`): on the thread's end card when that is about this branch,
   else on the run's own card, else in a new message. It is never lost: when the card is
   gone the outcome is posted anew, and a merge that failed always gets its retry
   buttons. A crash leaves a line in the thread.
8. **Stop is for a run the bot really tracks.** A chain between two steps and a start
   that waits for a place or for usage have nothing to stop yet.

## Devices: rules that must hold

`GET /api/v1/devices` lists them, `POST /api/v1/devices` gives a code and its link, and
`POST /api/v1/devices/{id}/forget` with `{with_added}` locks one out.

1. **A device may let another one in.** It could already do everything else the owner
   can do here, so a code adds no power. What it adds is time: whoever holds a lost
   phone could let in a second device and keep that after the phone is forgotten. The
   next four rules are there for that.
2. **A device remembers whose code let it in**, by hash and by the name of that moment
   (`Device.added_by`). Forgetting one says which others came in through it and are still
   in, and the app offers to forget those along with it. When one in the middle goes,
   the ones behind it hang on whoever had added that one, so a gap never hides anybody.
3. **A code is void when the device that asked for it is forgotten**, and a device that
   was forgotten while its request was on its way gets none. There is one open code at a
   time, whoever asked for it, and 5 per device in 5 minutes.
4. **Every paired device hears of every code and of every device that comes in**, wherever the
   code came from: one notice for the code, which becomes the one of the device when it is used
   (`needs-you.md`, "Notices"). The device that came in, and the one whose code let it in, can't
   clear that. It pings in quiet hours too. For one that another device let in there is a message
   in Discord as well (`_alert_owner`, with the names and what to type). None of this holds
   anything up, and when it fails the device is in all the same and the log says that it failed.
5. **The last device can only be forgotten in Discord.** Codes live in the bot's memory
   and Discord is the only other place that can ask for one. Without this rule one tap
   shuts the app for good for somebody who does not open Discord any more. The PC can ask for one
   too now (rule 10), and the rule stays all the same until Discord goes: who is out of the house
   has only the phone.
6. **What the app calls a device is not its hash** (`Device.id`). Neither the hash nor
   the token leaves this machine after the pairing.
7. **The Android app is served at `/shells/own-app.apk` without a login**, from the data
   folder, sent from the disk and never read into memory. A phone's browser downloads it
   without the page's token, and there is nothing private in it: no address, no name, no
   key. Only a machine on the tailnet reaches it. What is there comes from
   `scripts/shell_build.py android`, and without it the app shows no download.
8. **What Chrome installs the page with has no login either**: `app.webmanifest` and the
   four icons, from `app/public/`. The browser fetches a manifest without the page's
   token. They are plain files of the build, so the checks on host, tailnet and Funnel
   hold for them, and they go out as `no-cache`, so a new icon or name does not wait for
   an old copy to expire. Chrome looks for one once a day at most, when the app is opened
   (https://web.dev/articles/manifest-updates). Nothing private belongs in them. The CSP allows them with
   `manifest-src 'self'`: without that line it falls back to `default-src 'none'`, the
   browser drops the manifest and nothing on the page says so.
9. **Where a device's pings go is part of the device** (`Device.push`). So it ends in every
   way a device ends: forgotten here or in Discord, along with the one that added it, or 90
   days unused. Two more are its own. The push service says the address is gone (404 or
   410), or another device hands in the same address: a phone that is paired again keeps
   its address and would get everything twice. A damaged one is left out when the file is
   read, and locks nobody out. Which pings it gets (`Device.pings`) stands next to it and
   not in it, so a fresh address does not reset the choice.
10. **The PC asks the running bot, over a Unix socket** (`pc_door.py`, `scripts/app_pair.py`). The
   folder in the bot's data is 0700 and the socket 0600, and who connects is looked at again: the
   same user, with the same view of the files as the bot. So a sandboxed session gets nothing, also
   if it could see the socket, and it can't (`test_app_pair.py` tries both with `bwrap`).
   **A session without a sandbox runs as the same user and can ask for a code.** No file right can
   tell it from the owner. It could already do everything here by other roads, so what stands
   against it is rule 4: every device hears of it at once. Nothing a session is told names the
   script. The code is only in the answer, never in a file or a log, with the same five in five
   minutes as a device has. `added_by` stays empty for such a device: a word in there would make
   the whole list unreadable, for an older version too. Linux only.
   The door is a task of its own next to the port, because without a paired device the port is
   closed and nothing wakes it. A socket that was left behind is replaced, anything else in its
   place is left alone and logged, and neither a start nor a stop waits for it.

## Settings of the bot: rules that must hold

`GET /api/v1/settings` is the page `#/settings`: what is set for the whole bot, as
`BotSettings` in `app/contract/api.ts`. `bot/discord/app_settings.py` fills it in, on the loop
and with nothing awaited, so all of it is of one moment.

1. **Opening it fetches nothing.** Usage is the reading the bot has, with its age when it is
   not of now. The sentence under it is in `plan-usage.md`.
2. **No dollars.** They are made up on a subscription.
3. **What changes something answers with the whole page as it is after that**, so what the
   server says wins on every device. A value is set and not switched over, so the same request
   twice is the same. What may happen only once has an id (rule 2 of the two doors).
4. **A restart from here is never forced** (`POST /settings/restart`). It is
   `runner.request_reboot` without a channel, and `runner.restart_wait` is what the page says
   about it, also when a session asked. A second tap joins the one that waits. `/reboot`, the
   Reboot button and the bot's own Deploy do force theirs. The minutes on the page come from the
   constants. Nothing can call a restart off, and the page says that before the tap.
5. **The page expects no answer only once the bot is about to stop** (`going`). A restart that
   waits can take an hour, and no answer in that hour is something else.
6. **Quiet hours and the brake are changed by the functions `/quiet` and `/brake` call**, and what
   the page says of them is a reading of the same state (`quiet-hours.md`, `weekly-brake.md`).
7. **Only the owner's own schedules can be changed** (`POST /settings/schedules` and
   `/settings/schedules/{id}`), and what they do is in `watches.md`, "The owner's schedules".
   Deleting one that is gone is fine, anything else about it is `stale`. A clock time and a single
   moment go by the zone of the quiet hours, never by the one of the phone, and the page says
   which when they differ. The form at `#/settings/schedule` reads back what it understood
   before anything is kept: no model guesses a time out of a text.

## Projects: rules that must hold

Adding one is `#/add`, hiding and describing one is on its own page. What is done is in
`bot/engine/projects.py`, which `/repo` and the wizard in Discord call too, so all three say no
to the same things. `bot/discord/app_projects.py` is the app's side of it.

1. **The app never sends a path.** `GET /projects/folders` lists what can be picked, each with an
   id, and `POST /projects` sends that id back. `workspace.py` then makes the list again and looks
   for it there. The id holds what the folder is on the disk, so one that was swapped for another,
   or for a link, between showing and tapping is `stale`. There is no code that turns text from the
   app into a place.
2. **What is in the list**: folders one level below the roots of the wizard (`WORKSPACE_ROOTS`, or
   where the projects are). Never a link, a name that starts with a dot, the root itself, or the
   bot's own data. The home folder is a root only when `WORKSPACE_ROOTS` names it: every folder in
   it would be on the phone otherwise. `/repo add` by hand still takes any path.
3. **The disk is read off the loop with a limit** of 5 seconds, and at most three looks at once. A
   disk that hangs is said and holds up nothing else.
4. **A taken name is refused, a similar one is asked about**, for everybody. Until 2026-12-31
   `/repo add` with a taken name quietly pointed that project at another folder. Taken is also a
   name that would get the same forum name in Discord, and hidden projects count. Asked is 409
   `similar`, and `similar_ok` goes on (`--force` in Discord).
5. **An existing folder is taken as it is.** Nothing in it changes, no `git init` either. A new one
   gets the project's name and an empty git repo. A folder that is there already is said and never
   taken over.
6. **GitHub is off, private and only for a new, empty folder.** It is the one thing here that leaves
   the PC, so the app asks once more. Public, and pushing what is in a folder, stay with the PC and
   Discord. When GitHub says no the project is there all the same, and the Inbox says so.
7. **The answer comes when the project is registered.** The forum in Discord, the description and
   GitHub follow, and what GitHub said is an outcome like that of a deploy. When Discord refuses the
   forum nothing tries again at the next start: the first session in the project makes it. A job at
   the start would make a second forum for a hidden project.
8. **The project does not become the active one of Discord.** Somebody at `/repo` there would work in
   another project than they think.
9. **Hiding says what it does and has an Undo** (`repo-hide.md`). Not offered for the project the bot
   runs from: its Control Room would go with it.
10. **The description goes past the check for keys** and is written into the project itself
   (`control-room-description.md`). An error of the disk holds a path, so the app gets a sentence of
   its own and the log has the rest.

Letting a project go (`/repo remove`) is not in the app. Its Archive, its sessions and its forum
are found through the registration, and hiding does what is wanted from a phone.

## Pings: rules that must hold

`GET /api/v1/push` gives the bot's public key, `POST /api/v1/push` stores where the pings of
this device go and, when it says so, which ones it gets. `POST /api/v1/push/off` ends them and
`POST /api/v1/push/test` sends one. Which pings there are is in the next section.

1. **A device can only do this for itself.** No request names a device, so none can turn on,
   change, test or end the pings of another one. The test sends
   the address the page has along, and when the bot has another one or none it is `stale`,
   so the page offers "Turn on notifications" again.
2. **The bot only calls push services it knows** (`push.HOSTS`): https, the normal port, no
   IP address, no name and password in it, and a host of Chrome, Firefox, Edge or Safari.
   Otherwise a lost phone could make the bot call addresses inside the house. It is checked
   when it is stored and again before each send, by the same parser that sends. No redirect
   is followed, no proxy setting is read, everything together takes 8 seconds at most, and of
   the answer only the status is read. A host that is not on the list is named in the message,
   so nobody takes it for the phone saying no.
   Microsoft
   (https://learn.microsoft.com/en-us/windows/apps/develop/notifications/push-notifications/wns-overview)
   and Apple
   (https://developer.apple.com/documentation/usernotifications/sending-web-push-notifications-in-web-apps-and-browsers)
   name their domains themselves, and Chrome its host on its blog
   (https://developer.chrome.com/blog/web-push-interop-wins). The one of Firefox comes from a
   public list of push services and not from a page of Mozilla.
3. **An address like that is a secret**, because it tells the device apart. It is never in
   a log, an event, an error or an answer, and neither are its keys. `/api/v1/devices` says
   only whether pings are on. httpx logs whole addresses on its own, `bot/app.py` silences
   that, and `push.py` does not lean on it.
4. **The key pair is made once** and is in `data/app_push_key.json`, readable by the bot's
   user only. A file that cannot be read is an error and is never written over: with
   another key every device would have to turn its pings on again.
5. **A new address gets 5 seconds before its first ping, and "gone" is not believed in its
   first minute** (`SETTLE_SECS`, `NEW_SECS`). Google said 410 to addresses less than a
   second old that worked a moment later
   (finding `2026-12-30-google-takes-a-ping-without-a-contact-and-is-not`). After the wait
   the address is looked up again: a device forgotten in those seconds gets nothing.
6. **The page shows what is true on the phone and not what the bot remembers**: permission,
   a subscription, made with the bot's key of now, and the bot having it. When one of them is
   missing it offers "Turn on notifications".
7. **"Not sent" and "sent and not shown" are two things.** The push service's answer comes
   from the bot. That one arrived comes from the worker, which writes down each test and
   whether the browser took the notification. What the phone then does with it nobody can
   read, so the page says "if you saw nothing, your phone hid it". And "taken" proves little:
   Google still took pings for an address that had just been given up.
8. **The worker handles a ping, a tap on one, the share address, and opening the app while
   nothing answers**, and nothing else. It keeps no page and no file of the app and never answers
   for one the server answers for, nor for a file or `/api/` at all, so it cannot show an old app,
   and it never touches the login. The one page it has is its own ("When nothing answers").
   A tap only opens an address that starts with `#/`, in the app itself.
   It needs https, so on the plain address the page says where to go instead.

### Which pings, and when

`bot/app_server/pings.py`, a task of the server that looks every 10 seconds while a device has
pings on. `scripts/test_app_pings.py` holds these.

1. **What pings is what stands in the Inbox**, plus what waits outside a session and what the
   bot itself has to say (`needs-you.md`, "Notices", with which of those ping), through one function
   (`World.places`). There is no second rule for it anywhere. Since when something is new is in
   `needs-you.md`, "What is new".
2. **Nothing is queued.** Per device and place there is one mark: the moment of the newest that
   was dealt with. A ping is due while its place stands in the Inbox with a later moment, or
   asks something now and did not before. The mark moves when the push service took the ping. So
   what could not go out, at night, without internet or during a restart, is simply still due,
   and what was answered meanwhile is not sent.
3. **Turning it on starts at nothing.** A device without marks, or a file that cannot be read,
   counts everything that stands there as told. Off, forgotten and "gone" delete the marks.
4. **The mark of a place that stands in the Inbox never goes**, however old its moment is. An
   account that is signed out keeps its first moment for weeks and would ping again and again.
   A mark goes by how long its place is away: the days of the Inbox plus one, or an hour for a
   place without a time (a deploy). Items do come back with the same moment, after a run, an
   Undo or a git that could not answer. The first hour after a start or a gap drops nothing.
5. **It settles first.** 10 seconds in the list, or 60 when it was already older than two minutes
   as it appeared: the last answer of a session shows for a moment before its next turn, and
   after a restart or a night of sleep everything appears at once.
6. **What this device has on its screen does not ping there.** The bot goes by which session it
   last sent that device. A locked phone stops asking. Another device that is open on it does
   not count: a tab left open on the PC would keep the phone silent.
7. **More than three sessions at once are one ping** with how many, and a session with what it
   started counts as one. During quiet hours nothing goes out, and the first look after them
   tells how many of what came in are still in the Inbox: none is no ping, and exactly one
   comes as itself. **A guest or a device that came in does not wait** (`urgent` in
   `bot/engine/notices.py`): it goes first, alone and never inside a count, and leaves what the
   night kept as it is, so the morning still tells it.
8. **A second change within the same turn makes no sound.** It replaces the one that is there.
9. **A push service that does not answer** is tried again after 30 seconds, 2, 10 and 30 minutes
   and then every hour while something is due. One that refuses gets those four and then
   nothing until there is something new. "Gone" is believed as in rule 5 above.
10. **It holds nothing up.** A look asks no usage figures, copies the state on the loop (13 ms on
    the live data) and does the rest in a worker (60 ms). It stops before anything else of the
    server and what is on its way is dropped, which rule 2 makes up for. No look before
    Discord is there and what a restart cut off was started again.
11. **`data/app_pings.json` has ids and times only**, and is readable by the bot's user only. An
    older version does not know the file and leaves it alone.
12. **A device that is off the tailnet gets one line more**: "Turn on Tailscale to open this". A
    ping comes in through Google without it, and the app behind it cannot open. The bot keeps in
    memory which tailnet address a device last asked from (`tailnet.Whereabouts`), and looks in
    `tailscale status` whether that machine is online: in a worker, at most once a minute, only
    when a ping is about to go, 2 seconds at most. Only a clear "not online", from a look made
    after the device last asked, adds the line. A failure, an unknown machine or a restart changes
    nothing. A program on this machine can make such an address up, so it only picks words and opens
    no door. It is on no disk, in no log and in no answer. The line is never cut off for a long
    text, and the ping has the same size with it.

### On the device: `app/public/worker.js` and `app/src/lib/shown.ts`

1. **One notification per session.** Its `tag` is the place, so a newer one replaces the one that
   is there. A ping that comes late never takes the place of a newer one: the worker compares
   `at`, the time of the look, and shows the newer one again without sound.
2. **What was dealt with goes away**, in two ways. Each ping has the places that are in the Inbox
   at that moment (`open`), and the worker closes the older ones that are not. And the page closes
   them when a new answer of Home comes in, by `inbox_places` in it, and the one of the session that
   is open. Without a list neither closes anything. How many there are has the tag `inbox` and
   goes when none of its sessions is left, or when the Inbox itself is on the screen.
3. **Never a ping only to clean up.** Chrome shows a text of its own when a ping shows nothing
   (the finding below). So what is dealt with elsewhere stays on a locked phone until the next
   ping, or until the app opens there.
4. **Only a real login takes notifications away.** The page with sample data closes none. A logout,
   or being forgotten, closes all of them.
5. **Off goes to the bot first and then to the browser.** The other way around the bot would go on
   sending to an address that is gone. Turning them on again keeps what was chosen, all or only
   what asks.

### When nothing answers: the page in the worker and `app/src/lib/reach.ts`

The browser's own page says "this site can't be reached" and not why, on a phone where the
notification behind it had just come in.

1. **Only opening the app itself**, so a GET of the root by the browser. A file, `/api/`, the
   login and any other address are left to the browser.
2. **Any answer of the server goes through as it is**, an error too. Only no answer within 12
   seconds gives the page: a slow phone needs a few, and longer than that nobody waits.
3. **"The PC can't be reached" and "The bot isn't answering" are told apart** by the 502 that
   `tailscale serve` gives itself when nothing listens behind it. The bot puts `Referrer-Policy` on
   everything it sends and never sends a 502 (`scripts/test_app_server.py` pins both). Tried
   with Go's own proxy, which `tailscale serve` is built on: an empty 502. Its text says "may be
   starting", because a crash looks the same.
4. **The page says what is likely and that it does not know.** Tailscale off on this device comes
   first, then a PC that is off. There is no link that opens Tailscale, because none is
   documented.
5. **It goes on by itself.** While it is on the screen it asks for the root every 4 seconds and
   loads again on a real answer. The address keeps the place, so the same session opens.
6. **It is one fixed text in the worker** with a content policy of its own, and needs no file.
7. **The open app says the same** instead of "This could not be loaded", keeps what is on the screen,
   and asks again on a tap. When the server did answer, its words stay as they were.
8. **Not in the installed apps and not on the plain address**: there is no worker there. Those
   apps have a screen of their own (`shells.md`). And the first time the app is opened on a
   device the worker is not there yet.

### What leaves the house

The push service of the browser (Google for Chrome) sees the address it made itself, the
time, this machine's internet address, the bot's public key, that a ping may wait 12 hours (the
test 10 minutes) and that it is urgent. No `Topic`: Google keeps only four pings with one for a
phone that is off (finding `2026-12-30-google-keeps-four-pings-with-a-topic-and-a-push`). It does not see the text, and not how long that is: every body is 2151
bytes, whatever is in it. A text that does not fit is an error and never a larger ping.

RFC 8292 has a field for a contact, `sub`. The bot leaves it out, so no name, mail, project
or tailnet address goes along. The RFC allows that and Google takes it (the finding in rule
5). It was not tried with Apple, Mozilla or Microsoft. When one of them refuses it, a neutral
value goes in there, never the owner's.

## The share address

The manifest gives the app a place in the phone's share menu (`share_target`). What is shared
there goes as a form to `./share`, and the worker takes that in on the phone. The page shows
it back and does nothing with it yet.

1. **It has no login, because it cannot have one.** The browser sends it by itself, and the
   login is in the storage of the page, where the worker cannot and should not reach it.
2. **When the worker is not there it reaches the server, which does not read it.** Nothing is
   parsed, kept or logged. The answer sends the phone to the app, which says to share it once
   more. The checks on tailnet, host and Funnel hold here too.
3. **Any website can send something to this address**, and the worker cannot tell it from the
   share menu. So it is shown as plain text, no link in it is opened, and it never does
   anything by itself. Limits: 10,000 characters per text, 10 pictures of 8 MB, and only the
   last share is kept. Whoever makes it send something has to ask first.
4. **What the worker keeps goes when the device logs out or is forgotten and the page notices
   that**, and with "Remove".

## Voice, pictures and files: rules that must hold

`POST /api/v1/threads/{id}/voice/{message id}` with a form: a `text` if there is one,
then up to ten times each `clip`, `picture` and `file`, at least one of the three. The
address still says voice, because an app that was open during an update sends there. A new session starts with voice through
`POST /api/v1/repos/{name}/sessions/{message id}/voice`: the same form with a part `start`
in front, JSON with what goes along with a typed start except the words. The other form
refuses that part. The rules for sending hold for both, and these on top:

1. **The id is in the address, and every check that can comes before the body is read**:
   the token, where the page is from, the id, the project, the send limit. So a retry of a
   message that arrived gets its answer without uploading again, and nobody without a
   token can make the bot take 25 MB. What a new session is about and set to is the first
   part of the form, so that is checked before the rest is read.
2. **The bot gives up first and says why, and the app waits longer than that.** 180
   seconds to upload (`web.UPLOAD_SECS`), 180 seconds to write out all clips of one
   message (`inbox.HEAR_SECS`), 400 seconds in the app (`UPLOAD_TIMEOUT` in
   `app/src/lib/client.ts`). The other way round the app says "Not sent" while the bot
   goes on and starts the turn. `app/contract/server.test.ts` fails when somebody changes
   one side alone. Everything else the app sends keeps its 30 seconds.
3. **Limits** (`web.FORM_BYTES`, `VOICE_CLIPS`, `VOICE_KINDS`, `PICTURES`,
   `PICTURE_BYTES`, `FILES`): 25 MB for all of it together, ten clips of webm, ogg or mp4, ten
   pictures of 8 MB each, and ten files of what Discord's road takes: 20 MB for a PDF or a
   Word file, 500 KB for text and code. The app stays under them (24 MB in all,
   `app/src/lib/clips.ts`, `pictures.ts`) and gets the kinds of files with their endings and
   sizes from the bot (`files` in the answers), so there is no second list. One upload at a
   time for each device. The same id sent again joins the work that is going on and is
   not refused by that. The name the speech service gets is made from the checked type.
4. **Nothing is written out before the owner taps Send**, and then all of it or nothing.
   A clip that fails, holds no words or takes too long stops the whole message: nothing
   is posted, the id is free again, and the answer says which clip it was.
5. **It is written out before the thread's own order lock**, so a slow clip holds up
   nothing else in that thread. Three clips at a time.
6. **One prompt**: the typed text, then every clip as `[Voice message] ...`, in the order
   they were recorded. `inbound.Said` keeps typed and spoken apart, so spoken words are
   treated like those of a Discord voice note.
7. **The secret door has the rules for speech** (`secret-intake.md`, "Voice from the own
   app").
8. **The sound is never stored on the bot**, and neither the words nor the sound reach
   its log. The clips live in the browser until the bot has the message.
9. **Without a key for the speech service** a thread's answer says `voice: false`, and the
   microphone in the app explains that. Pictures work without it: only a form with a clip
   in it is refused.
10. **A picture is what its first bytes say** (`bot/pictures.py`): png, jpg, gif, webp or
    bmp. The name and the type the phone gives are not looked at, and the name in Discord
    and on disk is made here (`picture-1.jpg`).
11. **The app makes a picture fit before it is sent, and takes out where it was taken**
    (`app/src/lib/pictures.ts`): 2560 px on the long side, and always drawn again, also when
    it was small enough. Only a GIF goes as it is, because drawing it would stop it. The
    server does not check for a place, so another client has to do this itself.
12. **Pictures follow the words.** The secret door looks at the text and the voice first,
    then the pictures are parked for the session, copied and posted in Discord as real
    attachments, and only when all of that worked the turn starts. When one part fails
    nothing stays behind: no message, no parked file, no copy. A held message keeps its
    pictures in the bot's memory and loses them with the hold.
13. **The session gets them like an upload in Discord**: one helper
    (`attachments.park_image`) writes the file and the line in the prompt for both, and one
    sweep takes them away. The door cannot look into a picture, the same as in Discord.
14. **A file goes the road of an upload in Discord** (`app_files.AppFile`,
    `attachments.take_in`, the door's `_read_bodies`): one set of families, limits and words
    for both. A kind of file added there works here by itself.
15. **The first bytes decide, not the name** (`app_files.taken`). A PDF called `.txt` goes on
    as a PDF, a video with the ending of code is refused, and a name can hold no path and
    nothing that breaks a line in Discord.
16. **All of the files or none**, also when a thread has to be made for them: they are checked
    first.
17. **The session gets every file, the copy in Discord what fits there.** A file over the
    server's own upload limit, a `.env` and a Word file with a key taken out are named there
    in a small line instead ("Not in this copy", `mirror.with_lines`). That line is never
    read back as the owner's words.

## Older messages: rules that must hold

`GET /api/v1/threads/{id}/older?before=` gives up to 50 messages from before the thread's
first event, oldest first, with a `cursor` for the next 50. A thread has them when it is
older than the log (`log_started_at` on its page).

1. **From the bot's own copy, and from Discord when that does not have it**
   (`older-copy.md`). Never into the event log: that only grows at its end, so an old message
   would come after everything newer. The copy is asked first. It answers only for a thread it
   has whole, up to the first event of the log. Missing, damaged, locked or of another
   version: Discord, with one line in the log. Both roads go through the same paging, so the
   pages and cursors are the same and a phone can change roads between two pages. When
   Discord says a thread is gone, whatever the copy has of it is given. When the first page
   is in the copy, the page of the thread says so (`older_here`), and the app shows it without
   a tap.
2. **Only what is older than the first event**, so nothing is shown twice. Ids the log
   does have are left out as well.
3. **Two at a time from Discord, and 20 seconds at most.** The copy does not wait for those
   two. When Discord cannot be asked the answer is
   503 and the app offers to try again. It does not wake a thread that is archived.
4. **Whose words it is comes from the author's id**, and for a copy from its stored id
   (rule 4 of "Sending"). The words of a bot or a stranger are never the owner's.
5. **Redacted first, cut after**, like everything else.
6. **Status cards, tool lines and buttons are left out.** What an old button did is long
   over.
7. **A picture is asked for by message and place** (`older/{message}/{at}`), by the rules
   below, and comes from Discord: the copy only knows that there was one.
8. **A page never begins in the middle of something that belongs together.** What a message
   of the bot is can depend on the one before it: the card of its run, or an earlier piece of
   the same text. `older._together` is the one place that says so, for reading and for
   cutting. All pages in a row are what reading everything at once gives. So a page can hold
   fewer than 50, or more when one text is that long.
9. **What was taken out of the copy is not given on either road** (`event-log.md`, "Purge"),
   neither its text nor its picture.

## A page around a place: rules that must hold

`GET /api/v1/threads/{id}?around=EVENT` and `/older?around=MESSAGE` give what is on both sides
of something that was said, so that a search can open there. `after` goes down from there.
From the copy it goes on in the log with `after=0`.

1. **Any chain of pages, up and down, is what reading everything at once gives.** So a piece
   from before the log is cut at both ends where `older._together` allows it, and begins with
   what somebody asked when that is near enough.
2. **`later` brings what changes the page and came after it**: an edit, a removal, a tap,
   buttons that went, a verdict about a run, and the last word of each run on it. Without it a
   text that was taken back would stand there, and an old question would look open. These are not
   counted in the bounds of the page, and something that is only in `later` is not shown there.
3. **`around` comes back in the answer.** A bot from before this does not know the question and
   gives the newest page with a 200. So without it the app says that it can't open that place.
4. **Not there, taken away, or of another thread is one 404**, and it never says which or what.
5. **A page around a place takes away no ping**, nor does one with `after`, `before` or
   `apart=1`. Only who looks at the end of a conversation has seen what is new.
6. **A hole is told and never silent.** The copy answers for the stretch it has for sure
   (`older-copy.md`). After that Discord is asked, and when that fails the page says `hole` and
   the app draws a line that something can be missing.

### Opening there in the app

`#/thread/ID?at=EVENT` or `?at=old-MESSAGE` (`app/src/lib/router.ts`). Reading the piece is in
`usePiece` (`app/src/lib/data.ts`), what goes together in `app/src/lib/piece.ts`, and where the page
lands in `app/src/components/landing.tsx`. `app/src/place.test.tsx` holds these rules.

1. **The address with a place is a page of its own**, with its own memory. So what the ordinary
   page remembers never decides where this one opens, and the ordinary one goes to the newest.
2. **Only the piece is drawn until it touches the newest.** The newest page is still asked for, for
   the bar at the top, with `apart=1`. Until then there is no composer, nothing in it looks
   like it is going on now, and nothing counts as seen. "To the newest" gives the ordinary address.
3. **Touching is by what both pages hold**, never by a time. From there it is the ordinary
   conversation, and nothing on the screen moves at that moment.
4. **What is open follows from the place, not from a key that was kept.** The turn, the steps, a
   long prompt, a quiet check and the part of a long answer that hold it are open.
5. **The line is on the screen, not only the top of its message.** The words come from the page
   that led there, in memory (`WORDS`) and never in the address. Without them, as after a
   reload, the message is marked as a whole. Words are marked with the browser's own
   highlights, so what React drew is not touched. The mark goes away by itself.
6. **It moves once, when it lands.** After that nothing moves what is being read, as everywhere.
7. **A place that can't be opened gives the newest, with one line that says why**: gone, a bot that
   does not know places yet, or not loaded, with "Try again".

**The first page from before the log comes by itself** when the thread's answer says `older_here`:
the log's part is whole and the bot's own copy covers what comes before. Once, and nothing moves.
Without that it would come from Discord, so then it keeps its tap.

## Pictures in a conversation: rules that must hold

`GET /api/v1/threads/{id}/events/{event}/pictures/{at}`. The page of a thread says which
events have one, with width and height when they are known, so the app keeps the room free.

1. **A picture is asked for by its place and never by a name or a path.** The event has to
   be in that thread, and a thread the app cannot open has no pictures either. The id of the
   copy stays on the server.
2. **It needs the token like everything else.** An `<img>` cannot send one, so the app
   fetches it and shows what it got (`usePicture` in `app/src/components/gallery.tsx`).
3. **The type comes from the bytes**, next to `nosniff`. `Cache-Control` is private and one
   day, with `Vary: Authorization`: a browser can keep one for that long, also after a purge.
4. **A picture from before the bot kept copies is asked from Discord once**, on the bot's
   loop, by the message the event names, three at a time, and kept from then on. When Discord
   does not have it either the answer is 410 and says so, and it is not asked again for an
   hour. When Discord cannot be reached it is 503, and the app tries again on a tap.
5. **Reading and shrinking never meet**: see `event-log.md`, "Pictures".

## An answer on the screen: rules that must hold

What a session writes is a stranger's text. The app reads it into its own parts
(`app/src/lib/remark.ts`, `app/src/components/markdown.tsx`) and never makes HTML from it.

1. **A marked block is looks and nothing else.** `[!IMPORTANT]` is a decision and the only amber
   one, `[!WARNING]` and `[!CAUTION]` a warning, `[!NOTE]` and `[!TIP]` a result. No list, state,
   Inbox row or ping is read from one: what waits on the owner is said by the bot (`needs-you.md`).
2. **An answer folds from 1,500 characters with two headings or more.** A line that is only bold counts
   as a heading, because most answers so far use those. What stands above the first one is always
   open, and so is a part with a decision or a warning in it. An answer that begins with a heading
   keeps its first part open, or there would be nothing to read.
3. **What is open is kept on the device**, by the id of the event, for the last 100 answers.
4. **Copy gives the source of the whole answer**, also what is folded.
5. **Only the server says that a number is a session.** `linked` on a page of a thread holds the
   ids its texts mention that the app can open, with their names. Nothing else becomes a link.
6. **Code gets colours from a package that gives parts, not HTML**, loaded when the first block
   comes along. Over 20,000 characters or in a language it does not know, code stays plain.

### Remarks on parts of it

- **A piece is a block or a point of a list, exactly as the session wrote it**: a slice of
  the text the bot served, by the place the parser gives. Never what the screen shows, because
  the bot looks the slice up. `app/src/remarks.test.tsx` holds that every slice fits.
- **A tap only marks.** Nothing is written, and no keyboard comes up. A link, a button, code, a
  table that scrolls, selected text and a long press stay the browser's. "Reply to a part" under the
  answer makes a real button of every piece, for a keyboard and a screen reader.
- **Remarks are a draft of one answer**, kept on the device at every letter. A newer answer
  leaves them there. Starting on another one asks to send or remove them first.
- An answer that was edited later, or that came from another machine, has none.

## Files in a conversation: rules that must hold

`GET /api/v1/threads/{id}/events/{event}/files/{at}`, for what the bot sent that is not a
picture. The page of a thread says per file whether it opens in the app (`open: "text"`),
can only be saved (`"save"`), or is just a name (no `open`).

1. **By thread, event and place, with the token**, like a picture. The path has no name in it
   and the answer has no name or id of the copy either: the app names the download itself.
2. **Two types and no others**: `text/plain` and `application/octet-stream`, always with
   `nosniff`, `Content-Disposition: attachment` and `no-store`. A file never says what it is, so
   a page or a drawing with a script in it cannot run on the app's own address. The one
   exception is a page a session handed over as one, and that has an address and walls of its
   own (next section). This address never gives it, and answers like for a file that is not there.
3. **What opens is text, shown as text.** Markdown and diffs too. HTML, SVG and XML can only be
   saved, also when their name says `.txt` and also when they came from a session of the owner's.
4. **A text is filtered again on the way out** (`file_store.read`), with the keys of now.
5. **From before the copies, Discord is asked once**, with the same road, limits and answers as
   for a picture (rule 4 above). What a person uploaded, and what was said before the event
   log, is a name and nothing to tap.
6. **Saving needs a browser.** The installed apps are a window without downloads, so there the
   app says to open the bot in the browser. Reading and copying a text work there too.

## A page a session made: rules that must hold

A session can hand over one HTML file as a page, with `[BOT_CMD: /page path="..." title="..."
picture="..."]` in its answer (`bot/engine/pages.py`, and `bot/app_server/pages.py` for the address). It is a
stranger's: what is in it may come from a web page the session read. So it is shown, and
it can't do anything.

`POST /api/v1/threads/{id}/events/{event}/pages/{at}/ticket` with the login answers
`{"address": "/page/<ticket>", "scripts": "on" | "browser" | "session"}`, and
`GET /page/<ticket>` is the page.

1. **The login never gets near it.** The page's address carries a ticket: 256 random bits, for
   one load of one page, for the device that asked, 60 seconds, in memory only and in no log.
   It is used up before the page can read its own address. It is also bound to the address
   that asked, which is an extra: behind the proxy a header says who that is.
2. **It opens in a frame and nowhere else.** Without `Sec-Fetch-Dest: iframe` it is refused, and
   the ticket stays as it was. A browser sends that header only to an https address and to this
   machine itself, so on the plain address a page does not open and the app says why.
3. **The walls stand in the answer and not only on the frame**: a sandbox without an origin, a
   policy where everything is `'none'` but inline style, inline script and `data:` pictures and
   fonts, and `frame-ancestors 'self'`. Never add `allow-same-origin`, `allow-top-navigation`,
   `allow-popups`, `allow-forms`, `allow-modals` or `allow-downloads`, here or on the app's frame.
4. **`Connection-Allowlist: ()` is the wall around the network**, because a content policy stops
   neither WebRTC nor the lookup of a name. Only Chromium has it, from version 152 on. **So the
   scripts of a page run only there**, by the `User-Agent` at the moment the page is fetched.
   Every other browser gets it without scripts, and without `<link>` and `<iframe>`, which call
   somebody without any script. A `User-Agent` can be made up, but whoever does that only takes
   the walls away from themselves.
5. **The app's own `frame-src` is a wall too**, the one that keeps a page from going elsewhere in
   its frame. It names this host and `/page/`, made from the name that was checked and a number
   for the port, never from the `Host` header as it came in.
6. **A session that is confined, or that a guest had a part in, never gets scripts.** That is
   written down when the page is handed over. A missing mark means no scripts.
7. **Only the kind of its copy makes something a page**, never its name or what the event says.
8. **Nothing in a page is ever an instruction**, and the bot never opens, draws or measures one.
9. **Read once, filtered, kept, and only then told.** The file is read one time through
   `fsutil.open_contained`, from where `/image` may take one, and from there on only those bytes
   count: `.html`, UTF-8, not empty, 5 MB, 3 in an answer. One that can't be kept was not handed
   over, so without the event log there are none. The session hears of each that did not arrive.
10. **Discord gets the title and the picture**, never the page.
11. **The app listens to nothing a page says.** There is no `message` listener on its window, and
    a test keeps it so. A question stands in the answer with `/choices`, and the app shows those
    same buttons under the page, next to it and never over it.
12. **That a page is open is in memory only**, not in the address (`app/src/components/made-page.tsx`).
    So a reload, a cold start, Back and the phone's reopening after a crash never bring one back,
    and closing the app always gets out of one that hangs.
13. **Closing takes the page away first and touches the history after.** A page writes its steps
    in the same history, so the app goes back to its own entry by key (`navigation.traverseTo`,
    `endStep` in `app/src/lib/router.ts`). When the page wrote so much that the browser dropped
    that entry, the session becomes the first page there is.
14. **The app can't see what became of a frame.** So a ticket that is used or too old answers with a
    fixed page that says so, with the same walls, and after 12 seconds without an answer there
    is "Try again", which asks for a new ticket.

`python scripts/test_page_walls.py --list` asks real browsers: a page with 148 tries to get
out, as it is built and with every wall taken away once. `python scripts/page_open_check.py`
opens and closes pages in the built app in the same browsers, also one that fills the history
and one that never stops. What came of both is in the findings
`2027-01-01-what-a-browser-stops-of-a-page-a-session-made` and the one next to it,
`2027-01-01-what-a-page-a-session-made-can-do-to-the-app-around-it`.

## Https

A browser gives a page the microphone only on a secure page, so voice needs https. The
plain address keeps working next to it, for everything else.

`tailscale serve` stands in front, because it fetches and renews the certificate by
itself. It passes everything on to 127.0.0.1 on the app's port. The bot only reads what
it has set up (`tailnet.read_serve`): with an https address that leads to the app,
a code comes with that link, otherwise with the plain one and a line on what does not work
there: voice, and the installed apps, which refuse an address without https (`shells.md`).
Changing it needs root and is done by hand:

```bash
python scripts/app_https.py status   # changes nothing
python scripts/app_https.py on
python scripts/app_https.py off
```

1. **`on` refuses before it changes anything**: no certificates for the tailnet, an app
   that does not answer on 127.0.0.1, no free port, or Funnel on the app's port.
2. **Other projects have ports in `tailscale serve` too.** The script takes 8443, or the
   next one that is free, and `off` removes only the app's own path on it. Never
   `tailscale serve reset`.
3. **Never Funnel.** The script does not switch it on, an address that has it is not
   offered, and the server refuses what comes in that way.

The first time, after the merge:

1. Switch HTTPS on: Tailscale admin console, DNS page, Enable HTTPS. Only the owner can.
   It puts this machine's name in the public list of certificates.
2. Restart the bot, so that it listens on 127.0.0.1.
3. `python scripts/app_https.py on`. The first certificate can take a minute.
4. Pair every device again, with a code from `/app pair`, from `scripts/app_pair.py` or from a device that is in: for
   a browser this is a new place, so the login, drafts and settings of the old address
   stay behind there. The old entry can be forgotten.

## What a session's state is

In this order, the first that fits (`World._find_state`):

1. it runs, or its start waits for a place: `running`, `queued`
2. its start is held for usage, the brake or a restart, or a restart cut it off and it goes
   on after the next start, and nobody has to do anything: `resting`
3. the owner put it off: `snoozed`
4. something in it needs the owner (`waiting.collect`): `waiting`
5. the owner closed it, or it was closed by the bot or its end card, and nothing came
   after that: `closed`
6. its newest run failed or was stopped: `failed`, `killed`
7. it has a wake or a watch, or waits for sessions it started: `resting`
8. it answered less than 48 hours ago: `your_turn`
9. it has a run on record: `completed`
10. nothing is known: `unknown`, shown as "No record"

A failure and a stop are below the close since 2026-12-30: the owner saw it and closed the
session, so a row that says "Failed" for ever helps nobody. What waits in a session the
owner closed leaves the list in `waiting.collect` (`needs-you.md`, "Closed by the owner"),
so anything that still asks there came later and 5 does not fit.

**`resting` is "Waiting" in the app: it goes on by itself and the owner has nothing to
do.** What it waits for comes from the schedules, the queue and the runs, never from what
a session wrote (finding `2026-07-02-scanning-reply-prose-to-arm-a-wake-misfired`). It
sits below 4 and 6 on purpose: a question or a failure is not hidden by a wake in the same
thread. Two waits are the owner's all the same and stand in the list as `your_turn`: one
that is more than 10 minutes past its time (`late_wait`: it did not start and is not going
to), and one the session itself said only the owner can end (`owner_wait`, `watches.md`).
A parent whose helpers still run is `resting` by itself, while their family as a whole is
working.

`waiting` is only given when there is an item for it, and an item is dropped when
it disagrees with the state of its session. So the lists and the rows cannot say
different things. A spawned child that asks its parent has no item: the parent
answers it, not the owner. `unknown` counts as done in a family and must never
be shown as completed (191 of 4,021 threads on 2026-12-23).

## Archive and pages

What is active follows `groupSessions` and `isFamilyActive` in
`app/src/lib/sessions.ts`, and everything else is the archive. Change one and
change the other: the shared answers catch it. The ages (`asks_for_owner` here,
`waitingGroup` there) count from `back_at` when that is later than `since`. A cursor is a time plus an id, not
an offset, so a session that moves while somebody scrolls is not shown twice and
hides no other.

**Rounds are a heuristic.** Which spawn wave a member belongs to is only known
for threads that recorded it (`spawn_dispatched_thread_ids`). For the rest, more
than 60 seconds between two siblings starts a new round.

**Merged branches** come from the last 50 bot merges in git, joined to a session
by the instance id in the subject. History loses the branch name after a merge.
What has no known session is left out.

## The app's build

A build remembers the tree hash of `HEAD:app` it was made from. When the port
opens or somebody asks for a code and that is not the committed `app/`, one build starts
in the background, from `git archive` and not from the working folder. If it
fails the old one stays and `/app devices` says so. A new `app/` therefore needs
a merge and a restart, nothing else. A page that is open does not load itself again: it
shows a button "New version" on home (`app/src/lib/version.ts`), because a page
that reloads by itself stops a recording or a message on its way. What was typed is kept.

The installed apps are not part of that build. They show the pages the bot serves, so a
new `app/` reaches them the same way.

## Checking it by hand

```bash
python scripts/app_build.py --from-head --out /tmp/app-check
python scripts/test_app_server.py --serve 8092 --grow --app-dir /tmp/app-check
```

Serves the invented bot on 127.0.0.1, which a browser takes for a secure page, so the
microphone works there. The words of a clip are invented too: no sound leaves the machine.
Pings go to a push service of its own on this machine: it prints a made-up `Subscription:`
to hand to the page and a line `Pushed:` with the text of each ping. Never call the
browser's real `subscribe()` in a test, that contacts Google.
`signal-box` has three sessions with a page, and their links are printed (`app/fixtures/pages/`).
It prints a pairing link. `--grow` lets one
thread get new events, and gives two others a new answer in turn, every 30 seconds: with
notifications on, that one is `Pushed:` within about two minutes. To see it on a screen,
hand its text to the worker with `ServiceWorker.deliverPushMessage` in the DevTools
protocol. Stop it with Ctrl+C or `kill -TERM`. Messages and taps work
there too: the invented session takes them and never answers. A text with "a likely
key" in it is held. The projects `magpie` and `driftwood` have a Live page, with a file
that is broken and one of a kind this version does not know. The threads `act_*`, whose
links are printed, have something to merge, discard or stop, or show why not. An action
takes a few seconds there and changes nothing on disk. In `lighthouse` are the sessions
that wait (`wait_*`), one per reason. `harbor` can be restarted from its
page, after one that failed. `foundry`, `bellows` and `mould-shop` have what waits
without a session: a key, a deploy to approve, one to start, an update, a question of
another machine. `almanac` has two threads from before the log.

Measured on a copy of the live data (2026-12-23, 4,021 threads, 34 projects, a
history of 25 MB): home took 0.9 s the first time and 0.2 s after that, 9 KB
packed. A project took 0.4 s at most, a thread about 0.1 s. Copying the state
took 21 to 53 ms on the event loop, and the loop never waited longer than 63 ms.

## Known limits

- While Discord is away: no new session, no branch session, no new project, and no older
  messages the bot has no copy of. The app says since when (`discord_away_since`).
- **A page a session made is only as closed as the browser.** In one older than Chromium 152, and in
  Firefox and Safari, a page with scripts could say something in the name of a host it has looked
  up. There it has no scripts and no elements that do that by themselves, so as far as is known
  nothing is left, and nothing of the phone was ever in its reach. Somebody who says they have
  a newer browser than they do gets that hole back. Tried on Chromium 143, 156 and 159 and Firefox
  162 on a computer. **Not tried on a phone, in Android's own WebView or in Safari.**
- Pages don't open on the plain address, and never in a tab of their own.
- **The browser's Back goes through the steps of a page first**, one for each link inside it that was
  tapped. A page that fills the history on purpose can use up all of them. Close
  always works, and so does Back in the Android app, which closes what is open.
- **A page that never stops can take the app with it**, in a browser that runs both in one process.
  Chrome on a computer and the desktop app keep them apart, and there Close works at once. With
  that taken away the app froze too. Whether a phone keeps them apart was not measured. If it
  doesn't, closing the app and opening it again is the way out, and the page stays away.
- Escape closes a page only while the app has the keyboard: inside the page it goes to the
  page, and a page can keep the Tab key to itself. A tap on
  Close, Back or F6 gets out.
- When a page does not load because the connection went, the frame shows the browser's own
  words for that. The app can't tell that from a page.
- The plain address has no microphone and no pings, and no address works offline. The https one
  says so with a page of its own, once the app was opened there before.
- Without Tailscale on the phone a ping comes in and the app does not open. Only the phone can keep
  it on. The devices screen points to Android's "Always-on VPN": Tailscale describes it for Android
  TV only, and for phones there were only guides of others, so it says "if your phone has it".
- A ping shows on the owner's phone (they said so on 2026-12-30). Whether the app is in its
  share menu only that phone can say, and sending what was shared waits for that answer. On
  another phone a policy may let a ping in and hide it.
- A ping comes 10 to 20 seconds after an answer, and up to a minute later right after a restart.
- A notification of something that was answered on another device stays until the next ping
  or until the app opens. Only reading it on another device does not take it away at all,
  because the bot cannot tell reading from a tab that was left open.
- As long as Discord's own notifications are on, both tell the owner.
- A bot that dies between sending a ping and writing that down sends it once more.
- Forgetting a device ends its pings on the bot's side at once. The phone gives up its
  address when the app is opened there again.
- **A message without a connection goes only while the app is open.** Closed, it waits for the
  next time, and after an hour it asks. When the device lost a picture, file or recording
  of it, it asks too, because nothing goes without all its parts.
- More than 20 waiting messages do not go out in one go: the bot refuses the rest for that minute,
  and a refused one needs a tap.
- Without any paired device and without Discord only somebody at the bot's machine gets in
  (`scripts/app_pair.py`), and only while the bot runs: codes live in its memory.
- Whoever has the owner's unlocked phone can add a device. The other devices hear of it at
  once, and with only that one paired it is Discord that tells.
- What was said before 2026-12-22, when the event log began, comes from the bot's copy as
  far as it was copied, and else from Discord (`older-copy.md`, "Known gaps"). Its pictures
  are there as long as Discord is. A long answer that was posted as a preview
  shows only the preview. One text that takes more than 100 messages in Discord is cut
  between two pages, and its first pieces then look like notes.
- A stopped run shows the result before it once its instance is pruned, because
  history has no line for a stopped run.
- A run that a crash cut off has no end in the log. The app takes what runs from
  the live state alone and shows the rest as interrupted, or as done when an
  answer came after it.
- A device may send 20 messages, taps, actions, settings and new sessions a minute.
- When an earlier end card still holds the branch and a newer card took its place, a
  merge from the app goes through but leaves the buttons on that earlier card in
  Discord. Tapping them there only says that it is merged already.
- A chain that is paused keeps its branch out of the app, because merging past it skips
  what it was still going to check. The app offers to continue the chain or to close.
- Not in the app: slash commands. What else is only in Discord, and which build
  takes it, is the list in `scripts/test_app_parity.py`.
- Only in Discord: fetching a login from the other machine (`multi-account.md` says why), and forgetting
  the last device.
- Signing in to a Claude account works only while the bot runs on Linux, and only for a folder that was signed
  in before. A first login is at the PC.
- The card of an update and the one of a parked run stay as they are in Discord after a tap
  in the app, because the bot does not know their message. A tap there says it is too late.
- When a held first message is never answered, its empty thread stays, with the settings
  it was given. The app shows the message there as not sent, and sending it again is an
  ordinary message in that thread. What came from a Live page is not added again then.
- Only a model the bot has a name for can be chosen. Any other one goes through `/model`
  in Discord, and the app then shows it as it is.
- The welcome card in Discord is not drawn again when the app changes a setting. It
  shows the old one until something else redraws it.
- Drafts and unsent messages are kept on the phone, in the browser's storage. A
  held message stays there too until it is settled or removed, and `/app forget`
  does not reach it. It cuts the phone off, it does not wipe it.
- A hold that nobody answers ends after 10 minutes, and a restart ends it too. The app
  asks what became of it (`GET /api/v1/sends/{id}`) every few seconds on the page that
  shows the message, on home and on the project, and at once when it is opened again or an
  answer to it was refused. It then says "not sent" with the reason and keeps the words,
  the clips and Try again. While no such page is open, nothing tells the owner.
- A session named in a message from before the event log stays a number, because those
  messages are not looked through for ids. The same goes for one named only in a card's title.
- A file the owner sent along cannot be opened from the conversation, only its name is there.
- The installed apps cannot save a file. Reading and copying a text work there.
- A PDF, a Word file or a zip a session sends is not looked into, so a key in it is not hidden
  (the same as in Discord).
- A picture from before the bot kept copies has no width and height, so the page can move
  once when it comes in. One that is gone from Discord too shows as "No picture".
- The bot does not look into a picture, so a key on a screenshot is not held (the same as in
  Discord).
- A `/ref` that waits in a thread goes along with the next message, also when that
  one comes from the app. Its event then lacks the `ref` note.
- Voice needs the https address and a page that stays on the screen: a phone that locks
  or a call ends the clip, and what was said until then is kept.
- Clips that were not sent are in the browser of that one device.
- The app sends no slash commands. Text that starts with a slash is treated like the same
  text typed in Discord.
- The ids of a copy are kept for 90 days, 2,000 at most. After that a copy reads as
  the bot's own message.
