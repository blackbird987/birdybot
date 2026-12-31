+++
id = "2026-12-28-older-conversations-are-read-from-discord-and"
title = "Older conversations are read from Discord and not copied into the event log"
date = "2026-12-28"
status = "superseded"
question = "Should the messages from before the event log be imported into it, so the own app has them?"
kind = "decision"
verdict = "No. The log has one growing id and is append-only, so imported messages would get the newest ids and stand after everything else. The app asks for older pages when a session is opened, the bot reads them in Discord, and nothing of them is kept. A copy belongs to the step in which Discord is left."
superseded_by = ["2026-12-31-the-older-conversations-are-copied-once-into-a"]
+++
The event log was added on 2026-12-22. Every session from before that was empty in
the own app, or began in the middle, with a way to Discord as the only answer.

The order of a thread in the app is the order of `events.id`. A purge, the paging,
the "newest" button and what counts as seen all rest on that id only growing.
An import would need a second order, or a rewrite of the log, and the bot never
rewrites it (`docs/design/event-log.md`).

So `GET /threads/{id}/older` gives pages of plain messages with the id of the
oldest as cursor, only from before the first event of that thread. Who wrote one
goes by author id and by the stored ids of what the app sent. Text is redacted
first and cut after. Reading does not wake an archived thread. In the app they
have no event number, so none of them is ever new.

What gets lost against the log: steps, costs and buttons are not in there. A long
answer that was posted as a preview shows only that preview, because the rest was
in a button.

What this does not establish: that Discord keeps these messages. Once the bot
leaves it, or a forum is deleted, they are gone unless they were copied first, into
a store of their own. It was tried on invented messages in the harness
(`scripts/test_older_messages.py`), not on how fast a real thread of thousands of
messages reads.
