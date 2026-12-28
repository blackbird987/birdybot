+++
id = "2026-12-28-do-more-finished-builds-show-a-picture-once-the"
title = "Do more finished builds show a picture once the final check makes one"
date = "2026-12-28"
status = "open"
question = "Does asking the final check for a picture put one on more than 8 in 10 finished builds, in projects with something to see?"
verdict = "Not known yet. The bar below was written before the change ran."
+++
Of the 61 builds that ended on a merged end card from 2026-12-23 to 2026-12-28, 32 showed a picture: bot 4 of 14, funny-rock-polisher 4 of 10, deadcut 6 of 10, halo1-godot 5 of 8, gunship 3 of 6, Ev-nova-remake 3 of 5, the-deep 3 of 3, frp-site 3 of 3, unrot 1 of 2. Left out, nothing to see there: smartmoney, aiagent, strategy-lab, cotton-guy, smarthome. The final check (VERIFY_PROMPT) never asked for a picture, and the end card only took one that happened to exist. Now the check makes one, with a line on what to look at (docs/design/session-recap.md, "Where the picture comes from"). Builds without a final check are not the gap: all 67 end cards in these projects from 2026-12-22 to 2026-12-28 had one before them.

The bar, written before the change ran: more than 8 in 10, over about 40 more finished builds in the same projects, from the bot's first restart with this change. Count the same way, read-only, in data/events.db: rows of kind card whose body says "merged into", the project is the first part of data.footer, a picture is data.image. The bot's log says for every card where its picture came from ("End card: picture for ..."). "No picture: ..." on a change with nothing to see is not a miss.

What this does not establish. Only three small practice chains ran (2026-12-28, an invented project: a still picture, a 6 second clip, a reason for none), so not that it helps on real builds. A picture can still be blurred, show the wrong state or be of no use, and only looking tells. The baseline is six days with few builds for most projects. Many changes to the bot itself have nothing to see, so its share can stay low.
