+++
id = "2026-12-30-a-waiting-restart-ends-after-45-minutes-and"
title = "A waiting restart ends after 45 minutes and holds nothing a person starts"
date = "2026-12-30"
status = "stands"
question = "How long may a restart that waits for running work hold everything else, and what may it stop?"
verdict = "At most 45 minutes from the start of holding (REBOOT_HOLD_MAX_SECS), then what runs is stopped and goes on after the start; up to 2 hours while a background job or half a release would be lost. What a person starts goes ahead meanwhile."
supersedes = ["2026-12-09-a-deferred-reboot-starved-behind-a-busy-fleet-it"]
+++
The finding of 2026-12-09 (REBOOT_DEFER_GRACE_SECS, a soft drain that kills nothing) left open how long such a drain holds new work. On 2026-12-30 it was from 01:03 to 04:01, for one long build. Six other chains stood still between two steps and a typed message waited 23 minutes. Its reason to kill nothing was that a killed run was lost. Since v0.102.68 a cut-off run goes on by itself, and all eight that the freeze of 2026-12-29 cut off did.

So the wait now has a fixed end that nothing moves, and only what a stop would lose buys more time: a background job dies with its session and nothing starts it again, and half a release or merge needs a person. What a person starts goes ahead while the reboot waits, because it can no longer hold it up. A run cut off by the bot's own restart does not use up "at most once in a row" (Instance.crash_cut). Details and every reader of the drain: docs/design/drain-queue.md. Harnesses: scripts/test_reboot_defer_grace.py, scripts/test_cut_off.py, scripts/test_cut_off_chains.py, with a stand-in CLI and seconds for the minutes.

What this does not establish: how it goes on the live bot, where it has not run yet, and whether 45 minutes is the right length. A session that is stopped at the limit repeats the step it was in, and what that costs in tokens has not been measured.
