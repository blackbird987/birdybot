+++
id = "2026-12-09-a-deferred-reboot-starved-behind-a-busy-fleet-it"
title = "A deferred reboot starved behind a busy fleet; it now drains after 15 minutes"
date = "2026-12-09"
status = "superseded"
question = "Why did a session-requested reboot on 2026-12-09 wait more than 90 minutes, and what makes it land?"
verdict = "It only fired at a moment with nothing running, which a busy fleet never reaches. After REBOOT_DEFER_GRACE_SECS (900) it now drains: new work is held for the restart, running work is never killed."
superseded_by = ["2026-12-30-a-waiting-restart-ends-after-45-minutes-and"]
+++
On 2026-12-09 a session asked for a reboot to switch the bot to claude-bot.service (afe4ab8). bot.log shows it deferred 37 times between 17:57:21 and 19:31:27, still pending at 19:38. A session-requested reboot that finds other tasks running writes reboot_request.deferred.json and is re-submitted at the next session end, queuing only if that end left nothing running. With ten or more sessions in parallel, each end found another still running (four at 19:08). Every re-defer reposted the same notice.

Deferral exists because a queued reboot's drain force-kills what still runs after REBOOT_DRAIN_TIMEOUT_SECS, which in v0.92.29 (bf2ecab) killed a session mid-build. So the fix bounds the wait without the kill. The request carries first_deferred_at through every re-defer. Once it is REBOOT_DEFER_GRACE_SECS (900) old, noticed by a session end or a timer armed at the first deferral, it queues as a soft drain: the existing drain machinery holds new work (replay queue, chains resume at boot, due schedules stay due) and the reboot fires when the last task ends. Nothing is killed. Task records are only cleared after no session process has run for REBOOT_SOFT_DRAIN_ORPHAN_SECS (1800, since a chain step without a CLI process, such as a test run, can take minutes). /reboot or the Reboot button upgrade it to the ordinary timer. A request arriving while one is queued joins it. Each request announces its wait once. Harness: scripts/test_reboot_defer_grace.py.

What this does not establish: how long a soft drain holds new work in practice. That is the longest running session at the grace mark plus a chain's current step, bounded only by MAX_PROCESS_LIFETIME_SECS. It has not yet run on the live bot. A deferred record is still latest-wins, so an earlier requester's resume prompt is lost when a second request defers on top of it.
