+++
id = "2026-12-28-do-more-finished-builds-show-a-picture-once-the"
title = "Do more finished builds show a picture once the final check makes one"
date = "2026-12-28"
status = "open"
question = "Does asking the final check for a picture put one on more than 8 in 10 finished builds, in projects with something to see?"
verdict = "Not known yet. The bar below was written before the change ran."
+++
Of the 61 builds that ended on a merged end card from 2026-12-23 to 2026-12-28, 32 showed a picture: bot 4 of 14, funny-rock-polisher 4 of 10, deadcut 6 of 10, halo1-godot 5 of 8, gunship 3 of 6, Ev-nova-remake 3 of 5, the-deep 3 of 3, frp-site 3 of 3, unrot 1 of 2. Left out, because they have nothing to see: smartmoney, aiagent, strategy-lab, cotton-guy and smarthome. The final check (VERIFY_PROMPT) never asked for a picture, and the end card only took one that happened to exist. Now the check makes one, with a line on what to look at, and the card shows it first (docs/design/session-recap.md, "Where the picture comes from").

The bar, written before the change ran: more than 8 in 10, over about 40 more finished builds in the same projects. Count the same way, read-only, in data/events.db: rows of kind card whose body says "merged into", the project is the first part of data.footer, a picture is data.image. Start at the bot's first restart with this change. For every card the bot's log says where its picture came from ("End card: picture for ..."). Read the reasons on the cards that say "No picture: ..." as well: a change with nothing to see is not a miss.

What this does not establish. Nothing has run yet, so not that it helps. A picture on the card can still be blurred, show the wrong state or be of no use to the owner, and only looking at it tells. The baseline is six days with few builds for most projects. Many changes to the bot itself have nothing to see, so its share can stay low for a good reason.
