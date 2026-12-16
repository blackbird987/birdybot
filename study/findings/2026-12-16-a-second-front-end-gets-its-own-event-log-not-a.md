+++
id = "2026-12-16-a-second-front-end-gets-its-own-event-log-not-a"
title = "A second front end gets its own event log, not a mirror of Discord"
date = "2026-12-16"
status = "stands"
question = "Can an own app stay in sync by mirroring what the bot sends to Discord?"
kind = "decision"
verdict = "No: the engine sends through the shared Messenger (about 331 calls), but pre-formatted for Discord, and the Discord layer's own surfaces (Ark, Control Rooms, usage-gate card, peer cards, tags, titles) mostly skip it, at about 229 direct calls against 21. The inbound pipeline and thread ids live in the Discord layer, and the judge, plan check and end card read owner intent from Discord history. The app reads a bot-owned per-thread event log instead; see docs/design/own-app.md."
+++
The owner wants an app of their own in place of Discord (2026-12-11). The cheapest
design would copy whatever the bot sends to Discord into the app. That only works
if everything the owner sees and does passes one seam.

It does not. Greps run 2026-12-11 and again 2026-12-16, unchanged: the engine makes
about 331 Messenger send/edit calls across 30 files, but splits results into
2000-character Discord pieces before sending. In `bot/discord`, outside the
adapter, about 229 lines call `.send(` or `.edit(` on Discord objects directly,
against 21 Messenger calls, and the pattern misses 75 more interaction replies
(counted 2026-12-16). Those direct calls draw the Ark, Control Rooms, the
usage-gate card, peer cards, alerts, titles and tags.
Inbound (`on_message`, secret door, attachments, `interactions._ACTIONS`) lives
in `bot/discord`, threads are keyed by Discord thread id, and `owner_messages`
skips bot and webhook authors, so text typed in the app and echoed by a webhook
would be invisible to the judge, the plan check and the end card.

The Telegram history is the precedent. The bot began on Telegram; v0.2.0 added
Discord on 2026-03-13, and of the 137 commits until the strip on 2026-03-17
(5e0e76a), 60 touched `bot/discord` and 4 touched `bot/telegram`. No reason was
recorded; the history shows work following the front end the owner used. The
scope, phases and guards are in `docs/design/own-app.md`.

This does not establish that the event log design works: no prototype was built.
The counts are greps of call sites, not messages sent, and say nothing about how
hard each surface is to move.
