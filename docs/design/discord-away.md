# When Discord is away

The bot, its sessions and the own app go on while Discord can't be reached: at the
start, halfway, and back again. Discord stays a full copy, made up later. Built on
2027-01-01 as the last build of `leave-discord.md`.

Harnesses: `scripts/test_discord_away.py` (the real bot as its own process, on a
scripted Discord with a real gateway, `scripts/_scripted_discord.py`) and
`scripts/test_owner_words.py`.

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
