+++
id = "2026-12-31-the-older-conversations-are-copied-once-into-a"
title = "The older conversations are copied once into a file of their own"
date = "2026-12-31"
status = "stands"
question = "Where do the messages from before the event log go, so the own app keeps them when Discord is left?"
kind = "decision"
verdict = "Into data/older.db, copied once by a script that only reads, and still not into the event log, for the reasons of the record this one follows. The app asks the copy first and Discord for what is not in it."
supersedes = ["2026-12-28-older-conversations-are-read-from-discord-and"]
+++
The record before this one kept old messages out of the event log and said that a copy
belongs to the step in which Discord is left. The owner asked for that step on
2026-12-30. What it found about the log still holds: one growing id is the order of a
thread, and the log is never rewritten. So the copy is a second file, with Discord's own
ids as its order (`docs/design/older-copy.md`).

- **What is kept is Discord's message made smaller, not what the app shows of it.** The
  rules for that change (they did in this build), and once Discord is gone nobody can
  read a message a second time. They run when it is read.
- **It is a script and not a task in the bot.** It runs once now and once before Discord
  goes, and every restart of the bot would cut it.
- **The filter has to be made ready outside the bot.** It knows the keys in the projects'
  `.env` files only when it is told which projects there are, and a vault that can't be
  read is skipped without an error.
- **A string of a card can't be filtered on its own.** Whether a long number is a key or a
  transaction is said by the words in front of it, which stand in another field.

What this does not establish: how the real run goes. The build made no request to
Discord. Everything was tried against an invented one, on invented messages. The count and the
comparison of the live run belong in `docs/design/leave-discord.md`, Build 8. Nor is it
known what Discord does with thousands of reads in a row by a bot that works meanwhile.
