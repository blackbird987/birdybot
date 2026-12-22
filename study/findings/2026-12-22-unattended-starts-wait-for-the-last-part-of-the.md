+++
id = "2026-12-22-unattended-starts-wait-for-the-last-part-of-the"
title = "Unattended starts wait for the last part of the week"
date = "2026-12-22"
status = "stands"
question = "Should any starts be held back near an account's weekly limit?"
kind = "decision"
verdict = "Yes, decided 2026-12-22, for unattended starts only: from 90% of the week they wait until usage drops or 12 hours before the reset. Typed messages, taps and running chains are never held, and starts are still not paced on the weekly limit."
tags = ["usage"]
source = { file = "docs/design/weekly-brake.md", section = "Why this is not the cap removed on 2026-10-27" }
supersedes = ["2026-10-27-session-starts-are-not-paced-on-the-weekly-limit"]
+++
The owner agreed to keep the last 10% of the week for their own messages. Near the limit, schedules, wakes, spawned sessions, automatic retries and checks after a deploy wait. The start points and what brings each one back are in the design note.

It replaces the record that left the weekly limit alone, and keeps its main point: starts are not paced on the week, and no cap on running sessions came back. That cap slowed every session, typed ones included, whenever the week was used faster than it passed. This rule looks only at the absolute level and only at work nobody waits for. The old reason, five-hour capacity that does not carry over, fell away on 2026-10-30 when this account lost that window. The brake lifts 12 hours before the weekly reset so the rest of the week's capacity is used.

A missing, failed or older than ten minutes reading holds nothing.

What this does not establish. Nothing here was measured on a real week: the code was run only in a harness with a fake clock and made-up usage figures. It does not show that 10% is enough for the owner, that 12 hours is enough to use what was held, or how much of a normal week is unattended work. Sessions already running when the line is reached go on, so the reserve is not a guarantee.
