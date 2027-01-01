# When Discord is away

The bot, its sessions and the own app go on while Discord can't be reached: at the
start, halfway, and back again. Discord stays a full copy, made up later. Built on
2027-01-01 as the last build of `leave-discord.md`.

- `bot/discord/reach.py`: whether Discord can be reached, and the gate in front of every call.
- `bot/discord/connection.py`: the one loop that logs in and tries again.
- `bot/discord/by_itself.py` with `bot/claude/road.py`: when work that nobody just asked for may start.
- `bot/discord/late_copies.py`: what Discord still has to get, and making it there.
- `bot/engine/owner_words.py`: what the owner said, for the judge, the plan check and the recap.

Harnesses: `scripts/test_discord_away.py` (the real bot as its own process, on a scripted
Discord with a real gateway, `scripts/_scripted_discord.py`), `scripts/test_reach.py`,
`scripts/test_app_away.py` (each action of the app) and `scripts/test_owner_words.py`.
What discord.py itself does in an outage was measured:
`study/findings/2027-01-01-what-discord-py-does-when-discord-is-away.md`.

## Rules that must hold

1. **Nothing waits for Discord that can do without it.** While it is away a call fails at
   once with `DiscordAway`, so no run, no stop and no answer in the app is held up.
2. **Away is measured, never guessed**: a call failed for an outside cause, and the probe
   after it failed too. One hiccup is a message that failed.
3. **The event log is the only list of what is owed.** An event with `late` is owed until a
   `copied` event names it. Nothing else is ever made up: not what Discord refused, and
   nothing from before this version.
   A question that is over is the other way round: the app hears it from a
   `buttons_removed` of its own (`choices.strip_offer`) when no message could say so, with
   the choices' own prefix, because a question that Discord does not have has no id.
4. **A turn is started once.** No late copy, replay or second try of a send starts one.
5. **Before a copy is made up after an answer that got lost, Discord is read.** Our nonce
   covers only the second try of a copy, never the live send.
6. **Whatever runs when Discord comes back can run again in the middle of work.** It comes
   back many times in one process. Cleaning up worktrees, the command sync, "Bot ready" and
   the reboot note happen once per process.
7. **The map of sessions is read from the state file once, before anything starts**, and a
   project is dropped only when Discord itself says its forum is gone, with the server
   available.
8. **What the app refuses it says in plain words, and nothing of it is done later by itself.**

## Coming up

State, log, filter, what was cut off, the restart queue and the sandbox's recovery come
first. Then the bot object with its map, the scheduler, the app's server, and Discord in
the background. Measured on the scripted Discord: the app answers 0.6 to 0.7 s after the
start with Discord gone. Before this build it took 31 s, or 56 s when Discord answered 500.

`connection.py` logs in on the same object every time. Outside causes (a server fault, the
line, no answer) are tried again after 5 seconds, growing to 3 minutes, for ever. discord.py's own pause
before it reconnects is held to the same 3 minutes (it can grow to 17). A wrong token, a
missing intent or a closing code it can't go on from ends as before.

`reach.py` stands in front of `HTTPClient.request`. A call that is running when Discord
goes is let go, also in the middle of discord.py's own pauses. A rate limit is not "away"
and is never cut short. No answer in 15 seconds (60 with files) asks the probe. The probe
goes after 2, 5, 10, 30 and then every 60 seconds. Answers to a button and pictures from
the CDN do not come through here.

`DiscordAway` is a `discord.DiscordServerError` with status 503, so every existing handler
does what it does at a 503. Code that sends a second time after a failure must let it
through, or it posts twice.

The systemd watchdog does not count an outage as down, and a start that already works
without Discord can't time out any more (`sd-watchdog.md`). The launcher needed no change:
an outage never counted against a version, nor for it (`way-back.md`).

## Who waits for what

"By itself" means: until Discord is there, or for 2 minutes without it and then only when
the road to Claude is open. That is one light request without a key to its API, any answer
counts, asked again right before each start. In doubt it waits, and nothing is dropped.

| What | Waits | Why |
|---|---|---|
| Restart queue and usage queue | by itself | the session and the app need no Discord |
| Retry after a usage limit | by itself | asked before its plan is cleared, it waited for nothing before |
| Wakes and watches of a session | by itself | as above |
| Chains a restart cut off | by itself | as above |
| The prompt after a reboot | by itself | as above |
| Verify after a deploy | by itself | as above |
| `/schedule` runs | for nothing | they need no thread and never waited |
| Merge and sweep loop | for Discord | it closes and names threads, and nothing is lost by waiting |
| Memory and account alerts | for Discord | the app has them as notices already |
| Machine link, dashboard, command sync | for Discord | they are Discord |
| "Queued" cards, cards of cut-off runs, restart notes | for Discord, in the background | they only tell |

## What the app can do meanwhile

Everything except what needs a new place in Discord or something only Discord has: a new
session, a branch session, adding a project, and older messages the copy doesn't have.
Those are refused with since when, and the words stay in the app. A `/spawn` fails and is
told as such, and a wave never waits for a child that was never made.

Each Discord half of an action (waking a thread, taking buttons away, the line that says who
did it, names and tags) may fail without stopping the real half. The app's "ready" means
that the map is there and the cut-off chains are known, not that Discord is.

After 60 seconds the app says since when Discord is away, in one quiet line. No ping, not
in the Inbox, and it goes by itself.

**Closing** is a mark at once. The close in Discord stays on the list until it really
worked. One that Discord refuses 5 times while it is there is left at the mark.

**A possible secret** is held with the app's question alone. Its marker is written down
without a message id, so a restart can still tell it: the notice "A held message is gone".
The question itself is never made up in Discord later, only what came of it.

## The copy that comes later

`late` on an event means that its send failed with `DiscordAway`. `owed` has the pieces as
they would have gone out. That goes for messages, results, cards, files, pages and what was typed
in the app. In the app they count as delivered, with a small "Discord gets this later".

An app message while away: the door, the send's record without ids on disk, the event, and
then the turn, with no await between. That event is written through to the disk before the
turn, because it stands nowhere else: 3.8 ms in the middle and 5.8 ms at the 95th
percentile on this PC, 1 second at most. The same road is taken when the line breaks during
the post.

`late_copies.py` is one task for the whole bot. One thread after the other, one copy at a
time, a second between them.

- **Looking first**: before the first copy in a thread and after every copy whose answer got
  lost, it reads what the bot posted there. A message with the same content, title, description and
  fields, whose id the log does not know, counts as the copy. Each for one event, in order.
- **The same look as live**, silent, no mentions, no buttons, files only by name. The first
  one in a thread says since when, if it is older than 2 minutes.
- **In order**: a live answer in a thread that still owes waits for its copies, 20 seconds at
  most for the whole answer, and is then owed itself. An app message goes behind them at once
  and its turn does not wait.
- **Settled** is a `copied` event with the message ids, or with `given_up` and why: older
  than 7 days, the thread gone or locked, taken back, or 5 tries that Discord had a fault
  with while it was there. It has no thread of its own, because v0.102.82 takes any kind it
  does not know for news and would reopen a closed session.
- A copy that wakes an archived thread of a session the owner closed archives it again.
- A message that waits: taken back, nothing is posted. Changed, the new words are.
- The ids found or made go where live ones go: the send's record, the waiting message, the
  run.

**Never made up**: progress cards, "Queued" and on-hold lines, heartbeats, edits, deletes,
names, tags and buttons. Names and tags come right at the next turn. The card of an update
comes without its buttons, and the app has the offer with them.

## Going back a version

Tried both ways with v0.102.82: it starts on the state and the log of this version, shows
what was said while Discord was away, keeps closed sessions closed and says that a held
message is gone. It makes no copies. When this version runs again it makes up what was
still owed, and then those stand below what the old one posted.

## Known limits

- What is typed in Discord while the bot is not connected is only seen when Discord gives it
  again with a resumed connection. It is never run later by itself.
- So the log proves nothing for a thread that spans a restart. Its owner's words come from
  Discord, and while that is away the judge holds and the chain waits for the owner.
- When the bot itself closes a session at the end of a chain while Discord is away, that is
  not made up later: the session stays in the list until somebody closes it.
- Edits made while away show in Discord at the next redraw.
- A copy made up later can stand below something posted live in the meantime, when its thread
  took more than 20 seconds or an older version ran in between.
- A message identical to one Discord got just before, in the same minutes and with an answer
  that got lost, could be taken for its copy. Then Discord misses one and the app has both.
- A power cut can take the last events out of the log's queue, a moment's worth. Those
  answers are then missing in Discord, and in the app until the session is read again. What the
  owner typed in the app is safe before its turn starts.
- Tried on the scripted Discord only. The real one, and a real outage, were not.

## What the owner said

`bot/engine/owner_words.py` is the one reader for the judge, the plan check and the
recap. It reads the event log when that can prove it has every word of the owner in the
thread, and else Discord. Never a mix.

What the log can't have is what was typed in Discord while nobody listened: the bot or
its log was off, or the gateway session was lost and could not be resumed. That leaves
no trace, and the judge holds only on an empty list, so a missing "don't merge this yet"
would go unseen. So the proof is about the time the bot listened. Proven is all of:

- The thread was made after the newest `listening` event, with a minute between them for
  the two clocks. The event is written at every new gateway session, when `on_message`
  really takes messages, and not at a resume: Discord then gives what was missed again.
- The gateway is connected, and answers a heartbeat at this moment. A line that broke a
  second ago still looks open.
- What was queued for the log has been written (5 seconds at most, else not proven).
- No `gap` since, and nothing of the owner purged in the thread.
- Every message a person typed there has its event. `on_message` notes each one before
  anything can return, and `log_said` takes it off. What gets none (the door held or
  refused it, no words in it, not allowed) keeps the thread unproven.

One rule for a clean restart, a kill, a power cut, a run without the log and a lost
session. The price: after a restart every older thread is read from Discord, and while
that is away its judge holds.

Not proven and Discord away: the judge gets None and holds. The plan check and the recap
get what the log has, with one sentence in their input that some may be missing. A thread
from before the log began gives None. Any fault gives None and no more than that.

The words are those of `adapter.owner_messages`, line by line
(`test_owner_words.py`). Where they differ, on purpose:

- A message edited or deleted in Discord stays as the session got it. Discord's own list
  has the new text, which no session has seen.
- Spoken words have no `[Voice message]` in front of them, and a voice note from Discord
  has its words (Discord only has the name of the sound file).
- A message that waited and was changed from the app: the new words only. When it was
  typed in Discord, that still shows the old ones above them.

The copy of the old conversations is never read for this (`older-copy.md`, rule 8).

`forums.build_prime_briefing` reads Discord as before. When that can't be asked it reads
the log, with the same limits, fences and filter, and says "may be incomplete" when the
log is not proven. Words of a guest or of the other machine are left out there, because
they would stand without the mark that says whose they are.
